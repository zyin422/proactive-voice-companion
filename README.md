# Proactive Voice Companion

Always-on, speech-gated wearable audio companion (**Raspberry Pi Pico 2 W** + **FastAPI backend** + **ElevenLabs voice**) built around two core workflows:

1. **Lecture Recall (Summarization / Notes / Quiz):** Stay silent during live lectures/discussions, condense key concepts into structured notes, and proactively quiz or debrief the wearer at natural boundaries.
2. **Scheduling & Clash Detection:** Catch spoken commitments and tasks from natural conversation without wake words, check Google Calendar for overlaps, and alert or negotiate updates by voice.

---

## Repository Structure

```text
.
├── AGENTS.md                         # Architecture & handoff guide for coding agents
├── LICENSE                           # MIT
├── capture/                          # Pico 2 W firmware (INMP441 I2S + VAD + HTTP WAV upload)
│   ├── CMakeLists.txt
│   ├── pico_sdk_import.cmake
│   ├── include/
│   │   ├── lwipopts.h
│   │   ├── wifi_config.h.example     # Copy to wifi_config.h (gitignored)
│   │   └── wifi_uploader.h
│   └── src/
│       ├── i2s_mic.pio
│       ├── main.c
│       └── wifi_uploader.c
└── condense/                         # Python backend, agent logic, storage, and Web UI
    ├── .env.example                  # Copy to .env (gitignored)
    ├── requirements.txt
    ├── server.py                     # FastAPI + WebSocket companion server
    ├── proactive_agent.py            # Boundary-aware routing, clash checks, briefings
    ├── elevenlabs_voice.py           # ElevenLabs Flash v2.5 TTS client + disk cache
    ├── text_storage.py               # Flat-file logs, tasks, commitments, lecture notes
    ├── calendar_sync.py              # Google Calendar OAuth2 conflict & event sync
    ├── static/index.html             # Live companion UI + browser mic fallback
    └── tests/test_modular.py         # Unit test suite
```

---

## Quickstart

### 1. Backend (`condense/`)
```bash
cd condense
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # Add ELEVENLABS_API_KEY
python3 -m unittest discover -s tests -v
uvicorn server:app --host 0.0.0.0 --port 8000
```
Open `http://localhost:8000/companion` for the WebSocket companion UI and browser-mic fallback.

### 2. Pit Wall: end-of-day race debrief (`condense/`)
The always-on mic logs your day as "telemetry". At the end of the day an ElevenLabs voice agent plays your race engineer: it reads the day's transcript, proposes concrete actions on a pit board (email, Discord, calendar, tasks, next F1 race via OpenF1), runs each one only after you say "copy", asks how the day went, and saves a race report journal entry.
```bash
cd condense
# In .env: ELEVENLABS_API_KEY (required); optional DRIVER_NAME, DISCORD_WEBHOOK_URL, SMTP_* for real email
python3 setup_agent.py          # creates the agent + client tools, writes ELEVENLABS_AGENT_ID to .env
uvicorn server:app --port 8000
```
Open `http://localhost:8000/debrief`, click **Load sample day** (`demo/sample_day.txt`), then **OPEN RADIO**. Email recipients come from `data/contacts.json` (`{"sam": "sam@yourdomain.com"}`), and any action without credentials runs in a clearly labeled simulation mode. Uploaded audio is transcribed with ElevenLabs Scribe when `ELEVENLABS_API_KEY` is set (local whisper.cpp otherwise). The wearable button can start the debrief with `POST /v1/debrief/trigger`.

ElevenLabs features: Agents (client tools, dynamic variables), TTS, Scribe STT, Sound Effects.

### 3. Wearable Firmware (`capture/`)
Requires `PICO_SDK_PATH` (or `PICO_SDK_FETCH_FROM_GIT=1`) and `arm-none-eabi-gcc`:
```bash
cp capture/include/wifi_config.h.example capture/include/wifi_config.h
mkdir -p capture/build && cd capture/build
cmake -DPICO_BOARD=pico2_w ..
make -j4
```
Flash `capture.uf2` onto the Pico 2 W in BOOTSEL mode.
