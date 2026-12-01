"""
ElevenLabs Scribe speech-to-text and Sound Effects helpers (stdlib only).
"""
import json
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Optional

API = "https://api.elevenlabs.io/v1"


def _api_key() -> str:
    key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    return "" if (not key or key.startswith("your_") or key.startswith("mock_")) else key


def scribe_available() -> bool:
    return bool(_api_key())


def transcribe(audio_path: Path, model_id: Optional[str] = None) -> str:
    """Transcribes an audio file with ElevenLabs Scribe. Returns "" on failure."""
    key = _api_key()
    if not key:
        return ""
    model_id = model_id or os.getenv("ELEVENLABS_STT_MODEL", "scribe_v2")
    boundary = f"----pitwall{uuid.uuid4().hex}"
    audio = Path(audio_path).read_bytes()
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"model_id\"\r\n\r\n{model_id}\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"tag_audio_events\"\r\n\r\nfalse\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{Path(audio_path).name}\"\r\n"
         f"Content-Type: application/octet-stream\r\n\r\n").encode() + audio + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    req = urllib.request.Request(
        f"{API}/speech-to-text",
        data=b"".join(parts),
        method="POST",
        headers={"xi-api-key": key, "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return (json.loads(resp.read().decode("utf-8")).get("text") or "").strip()
    except urllib.error.HTTPError as e:
        print(f"[STT:ERROR] Scribe HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:300]}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[STT:ERROR] Scribe request failed: {e}", flush=True)
    return ""


def sound_effect(prompt: str, out_path: Path, duration_seconds: float = 1.2) -> Optional[Path]:
    """Generates a sound effect with ElevenLabs and caches it at out_path."""
    if out_path.exists():
        return out_path
    key = _api_key()
    if not key:
        return None
    req = urllib.request.Request(
        f"{API}/sound-generation",
        data=json.dumps({"text": prompt, "duration_seconds": duration_seconds}).encode("utf-8"),
        method="POST",
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(resp.read())
            return out_path
    except Exception as e:  # noqa: BLE001
        print(f"[SFX:ERROR] Sound generation failed: {e}", flush=True)
        return None
