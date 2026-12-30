# Voice Studio

Clone a voice from a short recording, write a script, and turn it into a captioned reel or video.
It runs on your own computer and opens in your browser.

## What it does

- **Voices:** record or upload 10 to 30 seconds of speech (at least 6). You must confirm it is your voice or that you have the speaker's permission.
- **Script:** each sentence is its own line. Retake, speed up or move one line without redoing the rest. Different lines can use different voices.
- **Media:** trim and order videos and pictures, set clip sound, add music that drops while a voice speaks.
- **Captions:** a few words at a time or whole lines, with size, height, colour and box.
- **Export:** 9:16, 4:5, 1:1 or 16:9 MP4, plus the voice track (WAV) and captions (SRT) for CapCut, Premiere or DaVinci Resolve.

## Install

You need [ffmpeg](https://ffmpeg.org/download.html) with libass, and Python 3.11.

```bash
cd voice-studio
python3.11 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-local.txt
python -m app.main
```

Open http://127.0.0.1:8000. The first line you generate downloads the voice model:
about 3.2 GB for English, and about 3 GB more the first time you use another language. Stay online for that first line in each.

On a 4-core CPU with no GPU, a 6-second English line took about 50 seconds to generate in testing.

## Voice engines

| | Chatterbox (this computer) | ElevenLabs |
|---|---|---|
| Install | `requirements-local.txt` | `requirements.txt` is enough |
| Cost | Free, MIT licence | Paid; check their current plans for cloning |
| Where your voice goes | Stays on your computer | Sample and script are sent to ElevenLabs |
| Setup | An NVIDIA GPU or Apple silicon is much faster than a CPU | Set `ELEVENLABS_API_KEY` before starting |

Chatterbox adds an inaudible watermark to its audio. English uses its English model; the other 22 languages use its multilingual model.

## Good to know

- Projects, voices and exports are stored in `voice-studio/data/`, which git ignores. Set `VOICE_STUDIO_DATA` to move it.
- There is no login. The server only listens on your own computer; do not expose it to the internet as it is.
- Caption timing inside a line is estimated from word length, because the engines do not report word timings.
- HDR phone footage is not tone-mapped, so its colours can look washed out. Record in SDR if that matters.
- Platforms have their own rules on labelling AI audio. The corner label is on by default.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The tests render real videos with ffmpeg, using a test tone in place of a cloned voice.
