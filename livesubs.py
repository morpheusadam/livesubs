"""Live English + Persian subtitles for whatever is playing on this PC (films, YouTube, games, IPTV).

- Listens to the speakers (WASAPI loopback); no change to any player or game.
- Cuts audio at natural pauses (voice activity detection) so lines appear right after they are spoken.
- Whisper (offline) transcribes English; Persian translation runs in parallel and fills in a moment later.
- Always-on-top subtitle bar. Every line is saved to transcripts/YYYY-MM-DD.txt.

Toggle (hide + pause / show + resume): Ctrl+Alt+S anywhere, or run livesubs.py again (a second copy only toggles the running one).
On the bar: drag = move, mouse wheel = font size, right-click = quit.
"""
import os, sys, time, queue, threading, datetime, re, ctypes
from ctypes import wintypes
import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
MODEL_NAME = os.environ.get('LIVESUBS_MODEL', 'small.en')
PROXY = os.environ.get('LIVESUBS_PROXY', '')       # optional, e.g. http://127.0.0.1:8080
TRANSCRIPTS = os.path.join(BASE, 'transcripts')
os.makedirs(TRANSCRIPTS, exist_ok=True)

# VAD tuning
FRAME_SEC = 0.03          # analysis frame
END_SILENCE_SEC = 0.30    # pause that ends a phrase
MAX_SEG_SEC = 5.0         # force a cut on long speech
MIN_SPEECH_SEC = 0.4      # ignore blips
PRE_ROLL_SEC = 0.20       # keep a little audio before speech starts

# CUDA runtime DLLs installed by pip (nvidia-cublas-cu12 / nvidia-cudnn-cu12) -> let Whisper use the GPU
_nv = os.path.join(BASE, 'venv', 'Lib', 'site-packages', 'nvidia')
if os.path.isdir(_nv):
    for _sub in os.listdir(_nv):
        _bin = os.path.join(_nv, _sub, 'bin')
        if os.path.isdir(_bin):
            os.add_dll_directory(_bin)
            os.environ['PATH'] = _bin + os.pathsep + os.environ.get('PATH', '')

ui_queue = queue.Queue()
state = {'active': True}
_k32 = ctypes.windll.kernel32
_u32 = ctypes.windll.user32


def log(msg):
    with open(os.path.join(BASE, 'livesubs.log'), 'a', encoding='utf-8') as f:
        f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


# ---------------- single instance + external toggle ----------------
_mutex = _k32.CreateMutexW(None, False, 'Local\\LiveSubsSingleton')
if _k32.GetLastError() == 183:          # ERROR_ALREADY_EXISTS -> just toggle the running copy
    ev = _k32.OpenEventW(0x0002, False, 'Local\\LiveSubsToggle')
    if ev:
        _k32.SetEvent(ev)
    sys.exit(0)
_toggle_event = _k32.CreateEventW(None, False, False, 'Local\\LiveSubsToggle')


def toggle():
    state['active'] = not state['active']
    ui_queue.put(('toggle', state['active']))
    log('toggled ' + ('on' if state['active'] else 'off'))


def event_thread():
    while True:
        if _k32.WaitForSingleObject(_toggle_event, 0xFFFFFFFF) == 0:
            toggle()


def hotkey_thread():
    MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, VK_S = 0x1, 0x2, 0x4000, 0x53
    if not _u32.RegisterHotKey(None, 1, MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, VK_S):
        log('hotkey Ctrl+Alt+S not available')
        return
    msg = wintypes.MSG()
    while _u32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == 0x0312:   # WM_HOTKEY
            toggle()


# ---------------- translation (Gemini first, free Google endpoint as fallback) ----------------
import requests
_session = requests.Session()
if PROXY:
    _session.proxies = {'http': PROXY, 'https': PROXY}
_session.mount('https://', requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=4))


GEMINI_KEY_FILE = os.path.join(BASE, 'gemini.key')   # or set env GEMINI_API_KEY
# each model has its own free quota; fastest first
GEMINI_MODELS = ['gemini-3.5-flash-lite', 'gemini-flash-lite-latest', 'gemini-2.5-flash', 'gemini-3.1-flash-lite']
_history = []                     # last English lines, for context
_gemini = {'key': None, 'model': None, 'dead': False}
_keys = []                        # several free keys = several free quotas; rotate on rate limit
if os.path.exists(GEMINI_KEY_FILE):
    _keys = [k.strip() for k in open(GEMINI_KEY_FILE, encoding='utf-8').read().split() if k.strip()]
_keys += [k for k in re.split(r'[\s,]+', os.environ.get('GEMINI_API_KEY', '').strip()) if k and k not in _keys]
_key_cool = {}                    # key -> time until usable again
_gemini['key'] = _keys[0] if _keys else None


def _next_key():
    now = time.time()
    for k in _keys:
        if _key_cool.get(k, 0) <= now:
            return k
    return None

GEMINI_PROMPT = (
    "You are a professional film and game subtitle translator (English to Persian). "
    "Translate ONLY the last line into natural, fluent, conversational Persian, the way a skilled "
    "Iranian subtitler would write it: short, idiomatic, not word-for-word, matching tone and emotion. "
    "Use the earlier lines only as context. Keep character and place names in their usual Persian "
    "transliteration (or English if there is none). Output only the Persian subtitle, no quotes, no notes.\n\n"
)


_dead_models = set()
_no_thinking = set()              # models that reject thinkingConfig


def translate_gemini(text):
    """Try every model x key pair (each model has its own free quota) until one answers."""
    if not _keys:
        return None
    ctx = '\n'.join(f'- {h}' for h in _history[-4:])
    prompt = GEMINI_PROMPT + (f'Earlier lines:\n{ctx}\n\n' if ctx else '') + f'Last line:\n{text}'
    now = time.time()
    order = ([_gemini['model']] if _gemini['model'] else []) + [m for m in GEMINI_MODELS if m != _gemini['model']]
    for m in order:
        if m in _dead_models:
            continue
        for key in _keys:
            if _key_cool.get((key, m), 0) > now:
                continue
            kid = f'key#{_keys.index(key) + 1}'
            gen = {'temperature': 0.3, 'maxOutputTokens': 200}
            if m not in _no_thinking:
                gen['thinkingConfig'] = {'thinkingBudget': 0}
            try:
                url = f'https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent'
                hdr = {'x-goog-api-key': key}             # header, so the key never lands in URLs or logs
                r = _session.post(url, headers=hdr, json={'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': gen}, timeout=5)
                if r.status_code == 400 and 'thinking' in r.text.lower():
                    _no_thinking.add(m); gen.pop('thinkingConfig', None)
                    r = _session.post(url, headers=hdr, json={'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': gen}, timeout=5)
                if r.status_code == 404:
                    _dead_models.add(m); log(f'gemini {m} not available'); break
                if r.status_code == 429:                  # this key+model used up its free quota
                    _key_cool[(key, m)] = now + 90; log(f'gemini {m} {kid} rate-limited'); continue
                if r.status_code in (401, 403):
                    for mm in GEMINI_MODELS: _key_cool[(key, mm)] = now + 86400
                    log(f'gemini {kid} rejected ({r.status_code})'); continue
                if r.status_code >= 500:                  # busy: move to next model
                    log(f'gemini {m} busy ({r.status_code})'); break
                r.raise_for_status()
                out = r.json()['candidates'][0]['content']['parts'][0]['text'].strip().strip('"«»')
                if out:
                    if _gemini['model'] != m:
                        _gemini['model'] = m; log(f'gemini model: {m}')
                    return out
            except Exception as e:
                log(f'gemini error ({m}, {kid}): {type(e).__name__}')
                break                                     # timeout etc.: try next model
    return None


def translate_fa(text):
    fa = translate_gemini(text)
    _history.append(text); del _history[:-6]
    if fa:
        return fa
    for attempt in range(2):
        try:
            r = _session.get('https://translate.googleapis.com/translate_a/single',
                             params={'client': 'gtx', 'sl': 'en', 'tl': 'fa', 'dt': 't', 'q': text}, timeout=6)
            r.raise_for_status()
            return ''.join(part[0] for part in r.json()[0] if part and part[0])
        except Exception as e:
            log(f'translate error: {e}')
    return ''


def translate_thread(tq):
    while True:
        lid, text = tq.get()
        fa = translate_fa(text)
        ui_queue.put(('fa', lid, fa))
        with open(os.path.join(TRANSCRIPTS, f'{datetime.date.today()}.txt'), 'a', encoding='utf-8') as f:
            f.write(f"[{datetime.datetime.now():%H:%M:%S}] {text}\n    {fa}\n")


# ---------------- audio capture with voice activity detection ----------------
def audio_thread(segq):
    import pyaudiowpatch as pa
    p = pa.PyAudio()
    try:
        wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
        spk = p.get_device_info_by_index(wasapi['defaultOutputDevice'])
        dev = spk
        if not spk.get('isLoopbackDevice'):
            for lb in p.get_loopback_device_info_generator():
                if spk['name'] in lb['name']:
                    dev = lb
                    break
        rate = int(dev['defaultSampleRate'])
        ch = max(1, int(dev['maxInputChannels']))
        frame = int(rate * FRAME_SEC)
        log(f"capturing: {dev['name']} @ {rate} Hz x{ch}")
        ui_queue.put(('status', f"گوش می‌دهم به: {dev['name']}"))
        stream = p.open(format=pa.paFloat32, channels=ch, rate=rate, input=True,
                        input_device_index=dev['index'], frames_per_buffer=frame)
        noise = 0.003
        pre = []                     # pre-roll frames
        seg = []; speaking = False; silence = 0.0; seg_len = 0.0; voiced = 0.0
        while True:
            a = np.frombuffer(stream.read(frame, exception_on_overflow=False), dtype=np.float32)
            if ch > 1:
                a = a.reshape(-1, ch).mean(axis=1)
            if not state['active']:
                seg, pre, speaking = [], [], False
                continue
            rms = float(np.sqrt(np.mean(a * a)) + 1e-9)
            is_voice = rms > max(0.008, noise * 3.0)
            if not speaking:
                noise = 0.97 * noise + 0.03 * rms if not is_voice else noise
                pre.append(a); pre = pre[-int(PRE_ROLL_SEC / FRAME_SEC):]
                if is_voice:
                    speaking, seg, silence, seg_len, voiced = True, list(pre), 0.0, len(pre) * FRAME_SEC, 0.0
            if speaking:
                seg.append(a); seg_len += FRAME_SEC
                if is_voice:
                    silence = 0.0; voiced += FRAME_SEC
                else:
                    silence += FRAME_SEC
                if silence >= END_SILENCE_SEC or seg_len >= MAX_SEG_SEC:
                    if voiced >= MIN_SPEECH_SEC:
                        audio = np.concatenate(seg)
                        n16 = int(len(audio) * 16000 / rate)
                        a16 = np.interp(np.linspace(0, len(audio) - 1, n16), np.arange(len(audio)), audio).astype(np.float32)
                        if segq.qsize() >= 3:          # stay live: drop the oldest
                            try: segq.get_nowait()
                            except queue.Empty: pass
                        segq.put(a16)
                    # long speech without a pause: keep the tail as context for the next piece
                    speaking = seg_len >= MAX_SEG_SEC and silence < END_SILENCE_SEC
                    seg = seg[-int(PRE_ROLL_SEC / FRAME_SEC):] if speaking else []
                    seg_len = len(seg) * FRAME_SEC; silence = 0.0; voiced = 0.0
                    pre = []
    except Exception as e:
        log(f'audio error: {e}')
        ui_queue.put(('status', f'خطای صدا: {e}'))


# ---------------- transcription worker ----------------
def stt_thread(segq, tq):
    from faster_whisper import WhisperModel
    ui_queue.put(('status', 'در حال بارگذاری Whisper…'))
    model = None
    for device, ctype in (('cuda', 'float16'), ('cpu', 'int8')):
        try:
            model = WhisperModel(MODEL_NAME, device=device, compute_type=ctype,
                                 download_root=os.path.join(BASE, 'models'),
                                 cpu_threads=8 if device == 'cpu' else 0)
            list(model.transcribe(np.zeros(16000, dtype=np.float32), language='en')[0])
            log(f'model {MODEL_NAME} on {device}')
            break
        except Exception as e:
            log(f'model load on {device} failed: {e}')
            model = None
    if model is None:
        ui_queue.put(('status', 'Whisper بارگذاری نشد'))
        return
    ui_queue.put(('status', 'آماده‌ام  |  Ctrl+Alt+S روشن/خاموش'))
    prev, lid = '', 0
    junk = {'you', 'thank you.', 'thanks for watching!', 'thank you for watching.', '.', 'bye.'}
    while True:
        audio = segq.get()
        if not state['active']:
            continue
        try:
            t = time.time()
            segs, _ = model.transcribe(audio, language='en', beam_size=1, vad_filter=False,
                                       condition_on_previous_text=False, without_timestamps=True,
                                       initial_prompt=prev[-160:] or None)
            text = re.sub(r'\s+', ' ', ' '.join(s.text.strip() for s in segs)).strip()
        except Exception as e:
            log(f'transcribe error: {e}')
            continue
        if not text or text.lower() in junk:
            continue
        prev = text; lid += 1
        ui_queue.put(('en', lid, text))
        tq.put((lid, text))


# ---------------- subtitle bar (tkinter) ----------------
def run_ui():
    import tkinter as tk
    import tkinter.font as tkfont
    try:
        _u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    root = tk.Tk()
    root.title('Live Subtitles')
    root.overrideredirect(True)
    root.attributes('-topmost', True)
    root.attributes('-alpha', 0.85)
    root.configure(bg='black')
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    w, h = int(sw * 0.5), 96
    root.geometry(f'{w}x{h}+{(sw - w) // 2}+{sh - h - 60}')
    size = {'en': 15, 'fa': 15}
    fams = set(tkfont.families())
    fa_font = next((f for f in ('Vazirmatn', 'Vazir', 'B Nazanin', 'Segoe UI') if f in fams), 'Tahoma')
    en_lbl = tk.Label(root, text='', fg='white', bg='black', font=('Segoe UI', size['en'], 'bold'),
                      wraplength=w - 30, justify='center')
    fa_lbl = tk.Label(root, text='', fg='#FFD54F', bg='black', font=(fa_font, size['fa'], 'bold'),
                      wraplength=w - 30, justify='center')
    st_lbl = tk.Label(root, text='', fg='#888888', bg='black', font=(fa_font, 8))
    en_lbl.pack(fill='x', pady=(4, 0)); fa_lbl.pack(fill='x', pady=(0, 0)); st_lbl.pack(side='bottom', fill='x')

    drag = {}
    def start(e): drag.update(x=e.x, y=e.y)
    def move(e): root.geometry(f'+{root.winfo_x() + e.x - drag["x"]}+{root.winfo_y() + e.y - drag["y"]}')
    def wheel(e):
        d = 1 if e.delta > 0 else -1
        for k in size: size[k] = max(10, min(48, size[k] + d))
        en_lbl.config(font=('Segoe UI', size['en'], 'bold')); fa_lbl.config(font=(fa_font, size['fa'], 'bold'))
    for wdg in (root, en_lbl, fa_lbl, st_lbl):
        wdg.bind('<Button-1>', start); wdg.bind('<B1-Motion>', move)
        wdg.bind('<MouseWheel>', wheel); wdg.bind('<Button-3>', lambda e: os._exit(0))

    cur = {'lid': 0, 'last': time.time()}
    def poll():
        try:
            while True:
                item = ui_queue.get_nowait()
                kind = item[0]
                if kind == 'status':
                    st_lbl.config(text=item[1])
                elif kind == 'toggle':
                    if item[1]:                    # show briefly to confirm, then auto-hide on silence
                        root.deiconify(); root.attributes('-topmost', True)
                        en_lbl.config(text='زیرنویس روشن شد'); fa_lbl.config(text=''); cur['last'] = time.time() - 4
                    else:
                        root.withdraw()
                elif kind == 'en':
                    cur['lid'] = item[1]; cur['last'] = time.time()
                    if state['active'] and root.state() == 'withdrawn':
                        root.deiconify(); root.attributes('-topmost', True)
                    en_lbl.config(text=item[2]); fa_lbl.config(text='…')
                    st_lbl.config(text='Ctrl+Alt+S روشن/خاموش  |  راست‌کلیک بستن  |  چرخ موس اندازه')
                elif kind == 'fa' and item[1] == cur['lid']:
                    fa_lbl.config(text=item[2])
        except queue.Empty:
            pass
        if time.time() - cur['last'] > 6 and root.state() != 'withdrawn':   # silence: hide the box
            en_lbl.config(text=''); fa_lbl.config(text=''); root.withdraw()
        root.after(80, poll)
    poll()
    root.mainloop()


if __name__ == '__main__':
    segq, tq = queue.Queue(), queue.Queue()
    for target, args in ((event_thread, ()), (hotkey_thread, ()), (audio_thread, (segq,)),
                         (stt_thread, (segq, tq)), (translate_thread, (tq,)), (translate_thread, (tq,))):
        threading.Thread(target=target, args=args, daemon=True).start()
    run_ui()
