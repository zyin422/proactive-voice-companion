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
    from proactive_agent import ProactiveAgent, ProactiveResult
    from day_actions import PitWall, load_sample_day, read_day_transcript
    from elevenlabs_stt import transcribe as scribe_transcribe, scribe_available, sound_effect
except ImportError:
    from .text_storage import TextStorage
    from .calendar_sync import CalendarSync
    from .elevenlabs_voice import ElevenLabsVoice
    from .proactive_agent import ProactiveAgent, ProactiveResult
    from .day_actions import PitWall, load_sample_day, read_day_transcript
    from .elevenlabs_stt import transcribe as scribe_transcribe, scribe_available, sound_effect

load_dotenv(Path(__file__).resolve().parent / ".env")

BASE_DIR = Path(__file__).resolve().parent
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
voice_engine = ElevenLabsVoice(cache_dir=CACHE_DIR)
agent = ProactiveAgent(storage=storage, voice=voice_engine)

def _calendar_factory():
    """Returns a Google Calendar client when token.json exists, else None (Pit Wall falls back to .ics)."""
    if not TOKEN_PATH.exists():
        return None
    return CalendarSync(credentials_path=str(CREDENTIALS_PATH), token_path=str(TOKEN_PATH), non_interactive=True)

pit_wall = PitWall(storage=storage, data_dir=BASE_DIR / "data", calendar_factory=_calendar_factory)
SAMPLE_DAY_PATH = BASE_DIR / "demo" / "sample_day.txt"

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
        await websocket.send_json({
            "type": "init",
            "tasks": tasks,
            "commitments": commitments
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

def run_stt(audio_path: Path) -> str:
    """ElevenLabs Scribe when an API key is set; local whisper.cpp otherwise."""
    if scribe_available():
        text = scribe_transcribe(audio_path)
        if text:
            return text
    return run_whisper_stt(str(ensure_16k_wav(audio_path)))

def run_whisper_stt(wav_path: str) -> str:
    whisper_bin = BASE_DIR / "whisper.cpp" / "build" / "bin" / "whisper-cli"
    model_path = BASE_DIR / "whisper.cpp" / "models" / "ggml-base.en.bin"

    cmd = [
        str(whisper_bin),
        "-m", str(model_path),
        "-f", str(wav_path),
        "-nt",
    ]
    if not whisper_bin.exists():
        print("[PIPELINE] No ELEVENLABS_API_KEY and no local whisper.cpp build: cannot transcribe.", flush=True)
        return ""
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return res.stdout.strip()

def _publish_result(result: ProactiveResult) -> Optional[str]:
    audio_url = None
    if result.audio_bytes:
        audio_name = f"resp_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{result.intent}.mp3"
        audio_dest = CACHE_DIR / audio_name
        audio_dest.write_bytes(result.audio_bytes)
        audio_url = f"/v1/audio/response/{audio_name}"

    payload = result.to_dict()
    payload["type"] = "proactive_result"
    payload["audio_url"] = audio_url
    payload["tasks"] = storage.get_active_tasks(limit=10)
    payload["commitments"] = storage.get_recent_commitments(limit=10)
    broadcast_sync(payload)
    return audio_url

def process_audio_pipeline(raw_path: Path):
    print(f"\n[PIPELINE] Processing incoming audio: {raw_path.name}...", flush=True)
    broadcast_sync({"type": "processing", "filename": raw_path.name})

    transcript = run_stt(raw_path)
    print(f"[PIPELINE] Transcript: \"{transcript}\"", flush=True)

    if not transcript or transcript.strip() in ("[MUSIC PLAYING]", "[static]", "[BLANK_AUDIO]", ""):
        print("[PIPELINE] Discarding empty or ambient audio.", flush=True)
        return

    result = agent.process(transcript)
    print(f"[PIPELINE:AGENT] Intent: {result.intent} | Response: \"{result.spoken_response}\"", flush=True)
    _publish_result(result)

    # Optional non-interactive Google Calendar sync
    lower = transcript.lower()
    if result.intent in ("task", "commitment") and TOKEN_PATH.exists():
        try:
            cal = CalendarSync(credentials_path=str(CREDENTIALS_PATH), token_path=str(TOKEN_PATH), non_interactive=True)
            now = datetime.datetime.now(datetime.timezone.utc)
            target_date = now + datetime.timedelta(days=1) if "tomorrow" in lower else now
            time_match = re.search(r'(\d{1,2})\s*(a\.?m\.?|p\.?m\.?)', lower)
            if time_match:
                hr = int(time_match.group(1))
                is_pm = "p" in time_match.group(2)
                if is_pm and hr < 12: hr += 12
                if not is_pm and hr == 12: hr = 0
                utc_hr = (hr + 6) % 24
                target_time = target_date.replace(hour=utc_hr, minute=0, second=0, microsecond=0)
            else:
                target_time = now + datetime.timedelta(hours=2)

            start_iso = target_time.isoformat()
            end_iso = (target_time + datetime.timedelta(hours=1)).isoformat()
            event_res = cal.create_event(
                summary=transcript[:60],
                start_iso=start_iso,
                end_iso=end_iso,
                description=f"Wearable capture: {transcript}"
            )
            print(f"[PIPELINE] Created Google Calendar event: {event_res.get('htmlLink')}", flush=True)
        except Exception as e:
            print(f"[PIPELINE] Calendar sync skipped: {e}", flush=True)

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

@app.get("/v1/audio/response/{filename}")
def get_response_audio(filename: str):
    audio_path = CACHE_DIR / filename
    if not audio_path.exists():
        raise HTTPException(status_code=404, detail="Audio file not found")
    return FileResponse(path=str(audio_path), media_type="audio/mpeg")

@app.post("/v1/briefing/arrival")
def trigger_arrival_briefing():
    result = agent.generate_arrival_briefing()
    audio_url = _publish_result(result)
    resp = result.to_dict()
    resp["audio_url"] = audio_url
    return resp

@app.post("/v1/text/ingest")
def ingest_text(req: TextIngestRequest):
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Empty text")
    result = agent.process(req.text)
    audio_url = _publish_result(result)
    resp = result.to_dict()
    resp["audio_url"] = audio_url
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

# --------------------------------------------------------------------------- Pit Wall debrief

@app.get("/debrief", response_class=HTMLResponse)
def get_debrief():
    return (STATIC_DIR / "debrief.html").read_text(encoding="utf-8")

@app.get("/v1/debrief/context")
def debrief_context():
    """Everything the debrief page passes to the ElevenLabs agent as dynamic variables."""
    now = datetime.datetime.now().astimezone()
    open_items = storage.get_active_tasks(limit=10)
    return {
        "agent_id": os.getenv("ELEVENLABS_AGENT_ID", ""),
        "dynamic_variables": {
            "driver_name": os.getenv("DRIVER_NAME", "Driver"),
            "today": now.strftime("%A, %B %-d, %Y"),
            "timezone": os.getenv("DRIVER_TIMEZONE", now.tzname() or "local"),
            "now_iso": now.isoformat(timespec="seconds"),
            "day_transcript": read_day_transcript(storage) or "(no telemetry captured today)",
            "open_items": "; ".join(open_items) if open_items else "none",
            "contacts": pit_wall.contacts_summary(),
        },
    }

@app.post("/v1/day/load_sample")
def load_sample():
    lines = load_sample_day(storage, SAMPLE_DAY_PATH)
    broadcast_sync({"type": "day_loaded", "count": len(lines)})
    return {"loaded": len(lines), "transcript": read_day_transcript(storage)}

@app.get("/v1/day/transcript")
def day_transcript():
    return {"transcript": read_day_transcript(storage)}

@app.post("/v1/actions/{name}")
def run_action(name: str, params: dict):
    result = pit_wall.run(name, params)
    print(f"[PITWALL] {name}({params}) -> {result.message}", flush=True)
    payload = {"type": "action_update", "name": name, "action_id": params.get("action_id"), "params": params, "result": result.to_dict()}
    broadcast_sync(payload)
    return result.to_dict()

@app.post("/v1/debrief/trigger")
def trigger_debrief(x_device_token: str = Header(None)):
    """Lets the wearable's button start the debrief on any open /debrief page."""
    if x_device_token != AUTH_TOKEN:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid device credentials.")
    broadcast_sync({"type": "start_debrief"})
    return {"status": "triggered"}

@app.get("/v1/files/ics/{filename}")
def get_ics(filename: str):
    path = pit_wall.ics_dir / Path(filename).name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Invite not found")
    return FileResponse(path=str(path), media_type="text/calendar", filename=path.name)

@app.get("/v1/sfx/radio")
def radio_sfx():
    """F1 team-radio click, generated once with ElevenLabs Sound Effects and cached."""
    path = sound_effect(
        "Formula 1 team radio transmission start: short squelch click and brief static burst",
        BASE_DIR / "data" / "cache" / "sfx_radio.mp3",
    )
    if not path:
        raise HTTPException(status_code=404, detail="Sound effects need ELEVENLABS_API_KEY")
    return FileResponse(path=str(path), media_type="audio/mpeg")

@app.get("/")
def root_status():
    return {
        "service": "Wearable Voice Companion Server",
        "status": "online",
        "companion_ui": "GET /companion",
        "debrief_ui": "GET /debrief",
        "websocket": "WS /ws/companion",
        "upload_endpoint": "POST /v1/audio/upload",
        "briefing_endpoint": "POST /v1/briefing/arrival",
        "health_check": "GET /health",
        "calendar_authenticated": TOKEN_PATH.exists()
    }

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "storage_dir": str(STORAGE_DIR),
        "voice_engine": "eleven_flash_v2_5",
        "calendar_authenticated": TOKEN_PATH.exists(),
        "active_ws_clients": len(manager.active_connections)
    }

if __name__ == "__main__":
    import uvicorn
    print("[*] Starting Wearable Voice Companion Server on 0.0.0.0:8000...", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=8000)
