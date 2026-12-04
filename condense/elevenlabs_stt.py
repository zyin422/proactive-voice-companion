import os
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv
from elevenlabs import ElevenLabs

_CONDENSE_DIR = Path(__file__).resolve().parent
load_dotenv(_CONDENSE_DIR.parent / ".env")
load_dotenv(_CONDENSE_DIR / ".env")


class ElevenLabsSTT:
    """
    ElevenLabs Scribe Speech-to-Text client using the official elevenlabs SDK.
    Supports batch transcription via scribe_v3 with clean fallback detection
    when ELEVENLABS_API_KEY is unset.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_id: str = "scribe_v3",
        client: Optional[ElevenLabs] = None,
    ):
        self.api_key = api_key if api_key is not None else os.getenv("ELEVENLABS_API_KEY", "")
        self.model_id = model_id
        self._client = client

    def is_configured(self) -> bool:
        return bool(self.api_key) and not self.api_key.startswith("mock_") and len(self.api_key) >= 10

    def _get_client(self) -> ElevenLabs:
        if self._client is None:
            self._client = ElevenLabs(api_key=self.api_key)
        return self._client

    def transcribe(self, audio_path: str | Path, diarize: bool = False) -> str:
        """
        Transcribe an audio file using ElevenLabs Scribe v3.
        Returns empty string if API key is unconfigured or transcription fails.
        """
        path = Path(audio_path)
        if not path.exists():
            raise FileNotFoundError(f"Audio file not found: {path}")

        if self._client is None and not self.is_configured():
            print("[STT:MOCK] ELEVENLABS_API_KEY not configured; skipping Scribe STT.")
            return ""

        try:
            client = self._get_client()
            with open(path, "rb") as audio_file:
                kwargs = {"file": audio_file, "model_id": self.model_id}
                if diarize:
                    kwargs["diarize"] = True
                result = client.speech_to_text.convert(**kwargs)
            return (getattr(result, "text", "") or "").strip()
        except Exception as e:
            print(f"[STT:ERROR] ElevenLabs Scribe request failed: {e}")
            return ""
