"""Voice cloning engines. Each turns (voice, text) into a WAV file."""
import gc
import importlib.util
import os
import re
from pathlib import Path

import httpx

from . import store
from .models import Voice

# Chatterbox stops at 1,000 speech tokens (roughly 40 s), so long lines are split.
MAX_CHARS = 280

# From chatterbox-tts 0.1.7, chatterbox/mtl_tts.py SUPPORTED_LANGUAGES.
LANGUAGES = {
    "en": "English", "ar": "Arabic", "zh": "Chinese", "da": "Danish", "nl": "Dutch", "fi": "Finnish",
    "fr": "French", "de": "German", "el": "Greek", "he": "Hebrew", "hi": "Hindi", "it": "Italian",
    "ja": "Japanese", "ko": "Korean", "ms": "Malay", "no": "Norwegian", "pl": "Polish",
    "pt": "Portuguese", "ru": "Russian", "es": "Spanish", "sw": "Swahili", "sv": "Swedish", "tr": "Turkish",
}


class EngineError(RuntimeError):
    """A problem worth showing to the user as is."""


def split_text(text: str, limit: int = MAX_CHARS) -> list[str]:
    parts, current = [], ""
    for sentence in re.findall(r"[^.!?。!?\n]+[.!?。!?]*\s*|[.!?]+\s*", text):
        while len(sentence) > limit:
            if current:
                parts.append(current)
                current = ""
            cut = max(sentence.rfind(c, 0, limit) for c in " ,,") + 1 or limit
            parts.append(sentence[:cut])
            sentence = sentence[cut:]
        if len(current) + len(sentence) > limit:
            parts.append(current)
            current = ""
        current += sentence
    parts.append(current)
    return [p.strip() for p in parts if re.search(r"\w", p)]


class LocalEngine:
    """Chatterbox by Resemble AI. Free, runs offline after the first download."""

    def __init__(self):
        self._model = None
        self._kind = None

    @staticmethod
    def available() -> tuple[bool, str]:
        if importlib.util.find_spec("chatterbox") is None:
            return False, "Not installed. Run: pip install -r requirements-local.txt"
        return True, "Free, runs on this computer. The first use downloads the model."

    def _load(self, kind: str):
        if self._kind == kind:
            return self._model
        import torch

        self._model = self._kind = None  # hold only one model in memory
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            device = "cuda"
        else:
            device = "mps" if torch.backends.mps.is_available() else "cpu"
        try:
            if kind == "en":
                from chatterbox.tts import ChatterboxTTS as Model
            else:
                from chatterbox.mtl_tts import ChatterboxMultilingualTTS as Model
            self._model = Model.from_pretrained(device=device)
        except Exception as e:
            raise EngineError(f"The voice model could not be loaded: {e}") from e
        self._kind = kind
        return self._model

    def speak(self, voice: Voice, text: str, expression: float, seed: int, out: Path, progress):
        import torch
        import torchaudio

        parts = split_text(text)
        if not parts:
            raise EngineError("This line has no words to speak.")
        progress(0.02, "Loading the voice model (the first time can take a while)")
        model = self._load("en" if voice.language == "en" else "multi")
        extra = {} if voice.language == "en" else {"language_id": voice.language}
        torch.manual_seed(seed)
        model.prepare_conditionals(str(store.voice_dir(voice.id) / "sample.wav"), exaggeration=expression)
        pause = torch.zeros(1, int(model.sr * 0.18))
        wavs = []
        for i, part in enumerate(parts):
            progress(0.1 + 0.85 * i / len(parts), "Speaking")
            wavs += [model.generate(part, exaggeration=expression, **extra).cpu(), pause]
        torchaudio.save(str(out), torch.cat(wavs[:-1], dim=1), model.sr)

    def forget(self, voice: Voice):
        pass


class ElevenLabsEngine:
    """Hosted cloning. Needs ELEVENLABS_API_KEY and a plan that includes cloning."""

    URL = "https://api.elevenlabs.io/v1"

    @staticmethod
    def available() -> tuple[bool, str]:
        if not os.environ.get("ELEVENLABS_API_KEY"):
            return False, "Set the ELEVENLABS_API_KEY environment variable and restart."
        return True, "Paid service. Your voice sample and script are sent to ElevenLabs."

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = httpx.request(method, self.URL + path, timeout=120,
                              headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]}, **kw)
        except httpx.HTTPError as e:
            raise EngineError(f"Could not reach ElevenLabs: {e}") from e
        if r.status_code >= 400:
            raise EngineError(f"ElevenLabs refused the request ({r.status_code}): {r.text[:300]}")
        return r

    def speak(self, voice: Voice, text: str, expression: float, seed: int, out: Path, progress):
        if not voice.remote_id:
            progress(0.1, "Creating the voice at ElevenLabs")
            sample = (store.voice_dir(voice.id) / "sample.wav").read_bytes()
            voice.remote_id = self._call("POST", "/voices/add", data={"name": voice.name},
                                         files={"files": ("sample.wav", sample, "audio/wav")}).json()["voice_id"]
            store.save_voice(voice)
        progress(0.4, "Speaking")
        r = self._call("POST", f"/text-to-speech/{voice.remote_id}",
                       params={"output_format": "mp3_44100_128"},
                       json={"text": text, "model_id": "eleven_multilingual_v2", "seed": seed,
                             # Their "stability" runs opposite to our expression slider.
                             "voice_settings": {"stability": 1 - expression, "similarity_boost": 0.8}})
        out.write_bytes(r.content)  # ffmpeg detects the real format when it is normalised

    def forget(self, voice: Voice):
        if voice.remote_id:
            self._call("DELETE", f"/voices/{voice.remote_id}")


ENGINES = {"local": LocalEngine(), "elevenlabs": ElevenLabsEngine()}
