"""Speech to text: turn a voice note into words.

Each provider needs a free API key in an environment variable. They are tried in the
order below. If one is out of its free limit (or down), the next one is used.
A provider without a key is skipped, so one key is enough to start.
"""
import os
import requests

TIMEOUT = 25  # seconds per provider


def groq(audio, key):
    r = requests.post(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("voice.ogg", audio, "audio/ogg")},
        data={"model": "whisper-large-v3", "language": "en", "temperature": "0"},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()["text"]


def elevenlabs(audio, key):
    r = requests.post(
        "https://api.elevenlabs.io/v1/speech-to-text",
        headers={"xi-api-key": key},
        files={"file": ("voice.ogg", audio, "audio/ogg")},
        data={"model_id": "scribe_v1", "language_code": "en", "tag_audio_events": "false"},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()["text"]


def deepgram(audio, key):
    r = requests.post(
        "https://api.deepgram.com/v1/listen",
        params={"model": "nova-3", "language": "en", "smart_format": "true"},
        headers={"Authorization": f"Token {key}", "Content-Type": "audio/ogg"},
        data=audio,
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()["results"]["channels"][0]["alternatives"][0]["transcript"]


# Order = which one to try first. Change the order here if another works better for you.
PROVIDERS = [
    ("Groq", "GROQ_API_KEY", groq),
    ("ElevenLabs", "ELEVENLABS_API_KEY", elevenlabs),
    ("Deepgram", "DEEPGRAM_API_KEY", deepgram),
]


class NoProvider(Exception):
    """No keys are set, or every provider failed."""


def transcribe(audio):
    """Return (text, provider_name). text is "" if nobody spoke."""
    for name, env, fn in PROVIDERS:
        key = (os.getenv(env) or "").strip()
        if not key:
            continue
        try:
            return " ".join(fn(audio, key).split()), name
        except Exception as e:
            # Only the type and status: full error texts could contain private details.
            status = getattr(getattr(e, "response", None), "status_code", "")
            print(f"Speech to text: {name} failed:", type(e).__name__, status)
    raise NoProvider()
