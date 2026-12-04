import os
import hashlib
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv
from elevenlabs import ElevenLabs, VoiceSettings

_CONDENSE_DIR = Path(__file__).resolve().parent
load_dotenv(_CONDENSE_DIR.parent / ".env")
load_dotenv(_CONDENSE_DIR / ".env")


class ElevenLabsVoice:
    """
    ElevenLabs Text-to-Speech client using the official elevenlabs SDK.
    Designed for low-latency companion responses with disk caching.
    Supports eleven_flash_v2_5 (ultra-low latency) and eleven_v4.
    """
    def __init__(
        self,
        api_key: Optional[str] = None,
        voice_id: Optional[str] = None,
        model_id: str = "eleven_flash_v2_5",
        cache_dir: Optional[Path] = None,
        client: Optional[ElevenLabs] = None
    ):
        self.api_key = api_key if api_key is not None else os.getenv("ELEVENLABS_API_KEY", "")
        self.voice_id = voice_id or os.getenv("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")
        self.model_id = model_id
        self.cache_dir = cache_dir or (_CONDENSE_DIR / "data" / "cache" / "audio")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._client = client

    def _is_configured(self) -> bool:
        return bool(self.api_key) and not self.api_key.startswith("mock_") and len(self.api_key) >= 10

    def _get_client(self) -> ElevenLabs:
        if self._client is None:
            self._client = ElevenLabs(api_key=self.api_key)
        return self._client

    def _cache_key(self, text: str) -> Path:
        normalized = text.strip().lower()
        hash_val = hashlib.md5(f"{self.voice_id}:{self.model_id}:{normalized}".encode("utf-8")).hexdigest()
        return self.cache_dir / f"{hash_val}.mp3"

    def synthesize(self, text: str) -> bytes:
        """
        Convert text to MP3 audio bytes. Returns cached audio if available.
        Falls back to a clean synthetic stub if ELEVENLABS_API_KEY is unset.
        """
        cleaned_text = text.strip()
        if not cleaned_text:
            return b""

        cache_file = self._cache_key(cleaned_text)
        if cache_file.exists():
            print(f"[VOICE:CACHE] Hit for \"{cleaned_text[:30]}...\" ({cache_file.name})")
            return cache_file.read_bytes()

        if self._client is None and not self._is_configured():
            print(f"[VOICE:MOCK] API key not configured. Generating synthetic stub for: \"{cleaned_text}\"")
            dummy_mp3 = b"\xff\xfb\x90d\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00" * 30
            return dummy_mp3

        try:
            client = self._get_client()
            print(f"[VOICE:ELEVENLABS] Synthesizing speech via {self.model_id} for: \"{cleaned_text[:40]}...\"")
            audio_stream = client.text_to_speech.convert(
                text=cleaned_text,
                voice_id=self.voice_id,
                model_id=self.model_id,
                voice_settings=VoiceSettings(
                    stability=0.55,
                    similarity_boost=0.75,
                ),
            )
            audio_bytes = b"".join(audio_stream)
            if audio_bytes:
                cache_file.write_bytes(audio_bytes)
                print(f"[VOICE:SAVED] Persisted {len(audio_bytes)} bytes to cache.")
            return audio_bytes
        except Exception as e:
            print(f"[VOICE:ERROR] ElevenLabs request failed: {e}")
            return b""
