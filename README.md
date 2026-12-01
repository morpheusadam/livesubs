# LiveSubs: live subtitles and Persian translation for any audio on Windows

LiveSubs listens to whatever your PC is playing (films, YouTube, games, streams) and shows live English subtitles with a Persian (Farsi) translation under each line. It records the speaker output with WASAPI loopback, cuts speech at natural pauses, transcribes with Whisper on your own machine, and translates with Gemini. No change to the player or the game is needed.

![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%2F11-blue)
![Python 3](https://img.shields.io/badge/language-Python%203-3776AB)

## Features

- Live subtitles for any audio that plays through your speakers, using WASAPI loopback.
- Voice activity detection cuts audio at pauses so lines appear soon after they are spoken.
- Offline speech to text with [faster-whisper](https://github.com/SYSTRAN/faster-whisper); uses the GPU (CUDA) when available, otherwise CPU.
- Persian translation with Gemini (several keys and models are rotated on rate limits), with a free Google translate endpoint as fallback.
- Always-on-top bar: drag to move, mouse wheel for font size, right-click to quit.
- Global hotkey `Ctrl+Alt+S` hides and pauses, or shows and resumes. Running the script again also toggles the running copy.
- Every line is saved to `transcripts\YYYY-MM-DD.txt`.

## Requirements

- Windows 10 or 11, Python 3.10+ with tkinter
- English audio (the Whisper model is `small.en` by default)
- Optional: NVIDIA GPU with CUDA for faster transcription
- Optional but recommended: a free Gemini API key from [Google AI Studio](https://aistudio.google.com/)

## Installation

```powershell
git clone https://github.com/morpheusadam/livesubs.git
cd livesubs
python -m venv venv
venv\Scripts\pip install numpy requests faster-whisper PyAudioWPatch
# optional, for GPU on NVIDIA:
venv\Scripts\pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
```

The Whisper model is downloaded to `models\` on first start.

## Usage

```powershell
$env:GEMINI_API_KEY = "your-key"
venv\Scripts\python livesubs.py
```

Play something with speech. The subtitle bar shows up when speech is detected and hides after 6 seconds of silence.

## Configuration

| Setting | Meaning |
|---|---|
| `GEMINI_API_KEY` env var | One key, or several separated by space or comma |
| `gemini.key` file next to the script | Same, one key per line; ignored by git |
| `LIVESUBS_MODEL` env var | Whisper model, default `small.en` (`base.en`, `medium.en` and others work) |
| `LIVESUBS_PROXY` env var | Optional HTTP proxy for the translation requests |

VAD settings (`END_SILENCE_SEC`, `MAX_SEG_SEC`, and others) are constants at the top of `livesubs.py`.

## How it works

Four kinds of threads run: audio capture with energy-based voice activity detection, a Whisper worker, two translation workers, and the tkinter UI. The English line is shown at once and the Persian line fills in when the translation arrives. Gemini gets the last few lines as context. With no key, or on failure, the free Google translate endpoint is used.

## FAQ / Troubleshooting

**No subtitles appear.** Check the status line on the bar and `livesubs.log`. Make sure audio plays through the default output device.

**Whisper loads on CPU and is slow.** Install the CUDA packages above in the same venv, or choose a smaller model with `LIVESUBS_MODEL=base.en`.

**Persian line stays "...".** Translation is failing; check your key, the quota or the network, or set `LIVESUBS_PROXY`.

**Other languages.** The speech model is English only (`language='en'`). Change the model and language in `stt_thread` to try others.

## فارسی

لایوساب‌ها صدای در حال پخش کامپیوتر را (فیلم، یوتیوب، بازی) می‌شنود، با Whisper روی خود سیستم شما به متن انگلیسی تبدیل می‌کند و ترجمه‌ی فارسی را با Gemini زیر آن نشان می‌دهد. برای روشن و خاموش کردن از `Ctrl+Alt+S` استفاده کنید. همه‌ی خط‌ها در پوشه‌ی `transcripts` ذخیره می‌شوند.

## Contributing

Issues and pull requests are welcome.

## License

MIT, see [LICENSE](LICENSE).

## Credits

[faster-whisper](https://github.com/SYSTRAN/faster-whisper), [PyAudioWPatch](https://github.com/s0d3s/PyAudioWPatch), Google Gemini.
