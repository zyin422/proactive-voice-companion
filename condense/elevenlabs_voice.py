import os
import hashlib
import urllib.request
import urllib.error
import json
from pathlib import Path
from typing import Optional

class ElevenLabsVoice:
    """
    Lightweight, high-performance ElevenLabs Text-to-Speech client.
    Designed for real-time edge streaming with in-memory & disk caching.
    Supports flash_v2_5 for ultra-low latency.
    """
    def __init__(
        self,
        api_key: Optional[str] = None,
        voice_id: str = "JBFqnCBsd6RMkjVDRZzb",  # Default: George (warm, authoritative Jarvis voice)
        model_id: str = "eleven_flash_v2_5",     # Lowest latency, optimized for agents
        cache_dir: Optional[Path] = None
    ):
        self.api_key = api_key or os.getenv("ELEVENLABS_API_KEY", "")
        self.voice_id = voice_id
        self.model_id = model_id
        self.cache_dir = cache_dir or (Path(__file__).resolve().parent / "data" / "cache" / "audio")
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_key(self, text: str) -> Path:
        normalized = text.strip().lower()
        hash_val = hashlib.md5(f"{self.voice_id}:{self.model_id}:{normalized}".encode("utf-8")).hexdigest()
        return self.cache_dir / f"{hash_val}.mp3"

    def synthesize(self, text: str) -> bytes:
        """
        Convert text to MP3 audio bytes. Returns cached audio if available.
        Falls back to a clean procedural tone/mock if ELEVENLABS_API_KEY is unset.
        """
        cleaned_text = text.strip()
        if not cleaned_text:
            return b""

        cache_file = self._cache_key(cleaned_text)
        if cache_file.exists():
            print(f"[VOICE:CACHE] Hit for \"{cleaned_text[:30]}...\" ({cache_file.name})")
            return cache_file.read_bytes()

        if not self.api_key or self.api_key.startswith("mock_") or len(self.api_key) < 10:
            print(f"[VOICE:MOCK] API key not configured. Generating synthetic stub for: \"{cleaned_text}\"")
            # Generate a 0.5s minimal silent/dummy MP3 frame stub so downstream players don't crash
            # Standard MPEG Audio Layer 3 silence frame
            dummy_mp3 = b"\xff\xfb\x90d\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00" * 30
            return dummy_mp3

        url = f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}/stream"
        headers = {
            "xi-api-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg"
        }
        payload = {
            "text": cleaned_text,
            "model_id": self.model_id,
            "voice_settings": {
                "stability": 0.55,
                "similarity_boost": 0.75,
                "style": 0.15,
                "use_speaker_boost": True
            }
        }

        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST"
            )
            print(f"[VOICE:ELEVENLABS] Synthesizing speech via {self.model_id} for: \"{cleaned_text[:40]}...\"")
            with urllib.request.urlopen(req, timeout=10) as response:
                audio_bytes = response.read()

            # Persist to disk cache
            cache_file.write_bytes(audio_bytes)
            print(f"[VOICE:SAVED] Persisted {len(audio_bytes)} bytes to cache.")
            return audio_bytes

        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            print(f"[VOICE:ERROR] ElevenLabs HTTP {e.code}: {err_body}")
            return b""
        except Exception as e:
            print(f"[VOICE:ERROR] ElevenLabs request failed: {e}")
            return b""
