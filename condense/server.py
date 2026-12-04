import os
import shutil
import subprocess
import datetime
import re
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional
from fastapi import FastAPI, UploadFile, File, Header, HTTPException, BackgroundTasks, WebSocket, WebSocketDisconnect, status
from fastapi.responses import HTMLResponse, FileResponse
from pydantic import BaseModel
from dotenv import load_dotenv

try:
    from text_storage import TextStorage
    from calendar_sync import CalendarSync
    from elevenlabs_voice import ElevenLabsVoice
    from elevenlabs_stt import ElevenLabsSTT
    from proactive_agent import ProactiveAgent, ProactiveResult
except ImportError:
    from .text_storage import TextStorage
    from .calendar_sync import CalendarSync
    from .elevenlabs_voice import ElevenLabsVoice
    from .elevenlabs_stt import ElevenLabsSTT
    from .proactive_agent import ProactiveAgent, ProactiveResult

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env")
load_dotenv(BASE_DIR / ".env")
STORAGE_DIR = BASE_DIR / "data" / "raw_audio"
STORAGE_DIR.mkdir(parents=True, exist_ok=True)
NOTES_DIR = BASE_DIR / "data" / "notes"
NOTES_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR = BASE_DIR / "data" / "cache" / "audio"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

AUTH_TOKEN = os.getenv("INGEST_AUTH_TOKEN", "super_secret_pico_token_123")
TOKEN_PATH = BASE_DIR / "token.json"
CREDENTIALS_PATH = BASE_DIR / "credentials.json"

storage = TextStorage(base_dir=str(NOTES_DIR))
stt_engine = ElevenLabsSTT()
voice_engine = ElevenLabsVoice(cache_dir=CACHE_DIR)
agent = ProactiveAgent(storage=storage, voice=voice_engine)

main_loop: Optional[asyncio.AbstractEventLoop] = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop
    main_loop = asyncio.get_running_loop()
    yield

app = FastAPI(title="Capture-Condense Server", version="1.3.0", lifespan=lifespan)

class ConnectionManager:
    """Manages active WebSocket connections for live companion devices."""
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        tasks = storage.get_active_tasks(limit=10)
        commitments = storage.get_recent_commitments(limit=10)
        transcripts = storage.get_recent_logs(limit=20)
        await websocket.send_json({
            "type": "init",
            "tasks": tasks,
            "commitments": commitments,
            "transcripts": transcripts
        })

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                self.disconnect(connection)

manager = ConnectionManager()

def broadcast_sync(message: dict):
    """Thread-safe WebSocket broadcast from background worker threads."""
    if main_loop and main_loop.is_running():
        asyncio.run_coroutine_threadsafe(manager.broadcast(message), main_loop)

def ensure_16k_wav(input_path: Path) -> Path:
    """Normalizes browser-recorded audio (WebM/Ogg/WAV) to 16kHz 16-bit mono PCM WAV for whisper.cpp."""
    if input_path.suffix.lower() == ".wav":
        # Quick check: Pico uploads are already 16kHz mono PCM WAV, skip ffmpeg if fast check passes
        return input_path
    out_path = input_path.with_suffix(".norm.wav")
    cmd = [
        "ffmpeg", "-y", "-i", str(input_path),
        "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
        str(out_path)
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode == 0 and out_path.exists():
        return out_path
    return input_path

def run_whisper_stt(wav_path: str) -> str:
    whisper_bin = BASE_DIR / "whisper.cpp" / "build" / "bin" / "whisper-cli"
    model_path = BASE_DIR / "whisper.cpp" / "models" / "ggml-base.en.bin"

    cmd = [
        str(whisper_bin),
        "-m", str(model_path),
        "-f", str(wav_path),
        "-nt",
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return res.stdout.strip()

def transcribe_audio(audio_path: Path) -> str:
    """Transcribe audio with ElevenLabs Scribe v3 first, falling back to local whisper.cpp."""
    if stt_engine.is_configured():
        transcript = stt_engine.transcribe(audio_path)
        if transcript:
            return transcript

    wav_path = ensure_16k_wav(audio_path)
    return run_whisper_stt(str(wav_path))

def _save_audio_bytes(audio_bytes: bytes, tag: str) -> Optional[str]:
    if not audio_bytes:
        return None
    audio_name = f"resp_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{tag}.mp3"
    (CACHE_DIR / audio_name).write_bytes(audio_bytes)
    return f"/v1/audio/response/{audio_name}"

def _publish_result(result: ProactiveResult) -> Optional[str]:
    audio_url = _save_audio_bytes(result.audio_bytes, result.intent)

    payload = result.to_dict()
    payload["type"] = "proactive_result"
    payload["audio_url"] = audio_url
    payload["tasks"] = storage.get_active_tasks(limit=10)
    payload["commitments"] = storage.get_recent_commitments(limit=10)
    broadcast_sync(payload)
    return audio_url

def _sync_calendar_if_needed(transcript: str, intent: str) -> None:
    """Check Google Calendar conflicts and publish spoken alert or create event."""
    if intent not in ("task", "commitment") or not TOKEN_PATH.exists():
        return
    try:
        cal = CalendarSync(credentials_path=str(CREDENTIALS_PATH), token_path=str(TOKEN_PATH), non_interactive=True)
        start_iso, end_iso = ProactiveAgent.compute_event_window(transcript)
        conflicts = cal.check_conflicts(start_iso=start_iso, end_iso=end_iso)
        if conflicts:
            first_conflict = conflicts[0].get("summary", "Scheduled event")
            alert = agent.notify_schedule_conflict(transcript[:60], first_conflict)
            _publish_result(alert)
            print(f"[PIPELINE] Calendar conflict detected: {first_conflict}", flush=True)
            return

        event_res = cal.create_event(
            summary=transcript[:60],
            start_iso=start_iso,
            end_iso=end_iso,
            description=f"Wearable capture: {transcript}"
        )
        print(f"[PIPELINE] Created Google Calendar event: {event_res.get('htmlLink')}", flush=True)
    except Exception as e:
        print(f"[PIPELINE] Calendar sync skipped: {e}", flush=True)

def process_audio_pipeline(raw_path: Path):
    print(f"\n[PIPELINE] Processing incoming audio: {raw_path.name}...", flush=True)
    broadcast_sync({"type": "processing", "filename": raw_path.name})

    transcript = transcribe_audio(raw_path)
    print(f"[PIPELINE] Transcript: \"{transcript}\"", flush=True)

    # Discard empty transcripts and pure Scribe sound tags like [laughs], [keyboard clicking]
    stripped_no_tags = re.sub(r"\[[^\]]+\]", "", transcript).strip() if transcript else ""
    if not stripped_no_tags or transcript.strip() in ("[MUSIC PLAYING]", "[static]", "[BLANK_AUDIO]", ""):
        print("[PIPELINE] Discarding empty or ambient audio.", flush=True)
        broadcast_sync({"type": "idle"})
        return

    result = agent.process(transcript, speak=False)
    print(f"[PIPELINE:AGENT] Intent: {result.intent} (silent ingest)", flush=True)
    _publish_result(result)

class TextIngestRequest(BaseModel):
    text: str

@app.websocket("/ws/companion")
async def websocket_companion(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)

@app.get("/companion", response_class=HTMLResponse)
def get_companion():
    html_file = STATIC_DIR / "index.html"
    if html_file.exists():
        return html_file.read_text(encoding="utf-8")
    return "<h1>Companion UI Not Found</h1>"

@app.get("/v1/transcripts")
def list_recent_transcripts(limit: int = 20):
    return {"transcripts": storage.get_recent_logs(limit=limit)}

@app.post("/v1/transcripts/clear")
def clear_transcripts():
    storage.clear_all_logs()
    agent.last_summary = None
    payload = {"type": "cleared", "transcripts": []}
    broadcast_sync(payload)
    return {"status": "cleared"}

@app.post("/v1/transcripts/summarize")
def summarize_transcripts():
    res = agent.summarize_recent_transcripts(limit=25)
    audio_url = _save_audio_bytes(res.pop("audio_bytes", b""), "summary")
    res["audio_url"] = audio_url
    res["type"] = "summary_result"
    broadcast_sync(res)
    return res

@app.post("/v1/transcripts/schedule")
def post_summary_to_calendar():
    cal = None
    if TOKEN_PATH.exists():
        try:
            cal = CalendarSync(credentials_path=str(CREDENTIALS_PATH), token_path=str(TOKEN_PATH), non_interactive=True)
        except Exception as exc:
            print(f"[CALENDAR:ERROR] {exc}", flush=True)
    res = agent.post_summary_to_calendar(cal_sync=cal)
    audio_url = _save_audio_bytes(res.pop("audio_bytes", b""), "calendar")
    res["audio_url"] = audio_url
    res["type"] = "calendar_result"
    broadcast_sync(res)
    return res

@app.get("/v1/audio/response/{filename}")
def get_response_audio(filename: str):
    audio_path = CACHE_DIR / filename
    if not audio_path.exists():
        raise HTTPException(status_code=404, detail="Audio file not found")
    return FileResponse(path=str(audio_path), media_type="audio/mpeg")

def _build_response_payload(result: ProactiveResult) -> dict:
    audio_url = _publish_result(result)
    resp = result.to_dict()
    resp["audio_url"] = audio_url
    return resp

@app.post("/v1/briefing/arrival")
def trigger_arrival_briefing():
    return _build_response_payload(agent.generate_arrival_briefing())

@app.post("/v1/briefing/eod")
def trigger_eod_briefing():
    return _build_response_payload(agent.generate_end_of_day_briefing())

@app.post("/v1/briefing/quiz")
def trigger_lecture_quiz():
    return _build_response_payload(agent.generate_lecture_quiz())

@app.post("/v1/text/ingest")
def ingest_text(req: TextIngestRequest):
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Empty text")
    result = agent.process(req.text)
    resp = _build_response_payload(result)
    _sync_calendar_if_needed(req.text, result.intent)
    return resp

@app.post("/v1/audio/upload")
async def upload_audio(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    x_device_token: str = Header(None)
):
    if x_device_token != AUTH_TOKEN:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid device credentials."
        )

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = Path(file.filename or "audio.wav").name
    dest_path = STORAGE_DIR / f"chunk_{ts}_{safe_name}"

    with open(dest_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    background_tasks.add_task(process_audio_pipeline, dest_path)

    return {
        "status": "received",
        "filename": dest_path.name,
        "bytes_written": dest_path.stat().st_size
    }

@app.get("/")
def root_status():
    return {
        "service": "Wearable Voice Companion Server",
        "status": "online",
        "companion_ui": "GET /companion",
        "websocket": "WS /ws/companion",
        "upload_endpoint": "POST /v1/audio/upload",
        "briefing_endpoint": "POST /v1/briefing/arrival",
        "eod_briefing_endpoint": "POST /v1/briefing/eod",
        "lecture_quiz_endpoint": "POST /v1/briefing/quiz",
        "health_check": "GET /health",
        "calendar_authenticated": TOKEN_PATH.exists()
    }

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "storage_dir": str(STORAGE_DIR),
        "stt_engine": stt_engine.model_id if stt_engine.is_configured() else "whisper_cpp_fallback",
        "voice_engine": voice_engine.model_id,
        "elevenlabs_configured": stt_engine.is_configured(),
        "calendar_authenticated": TOKEN_PATH.exists(),
        "active_ws_clients": len(manager.active_connections)
    }

if __name__ == "__main__":
    import uvicorn
    print("[*] Starting Wearable Voice Companion Server on 0.0.0.0:8000...", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=8000)
