# AGENTS.md — Agent Handoff & Architecture Contract

This repository is a clean, stripped-down starting point for a **proactive, always-on wearable voice companion** built on Pico 2 W hardware, a FastAPI backend (`condense/`), and ElevenLabs voice APIs.

## Target Use Cases

1. **Lecture Recall (Summarization / Notes / Quiz)**
   - **During capture:** Remain silent (`spoken_response == ""`, or `skip_turn` in ElevenLabs Conversational AI) while capturing multi-sentence technical speech, saving condensed notes to `condense/data/notes/lectures/`.
   - **After capture / at boundaries:** Proactively surface a spoken recap and run an interactive voice quiz over the saved lecture notes so the user can test recall hands-free (e.g., while walking or driving).
2. **Scheduling**
   - Catch implicit commitments (*"I'll send the slides tomorrow at 2 PM"*) and explicit tasks (*"Remind me to..."*) from speech-gated audio without a wake word.
   - Check local commitments/tasks and Google Calendar (`calendar_sync.py`) for time conflicts, speak concise clash alerts, and create/update events.

---

## What Already Exists & Works

Run the unit tests from the repository root:
```bash
python3 -m unittest discover -s condense/tests -v
```

| Module | Current Role | Notes for Next Agent |
| :--- | :--- | :--- |
| `capture/src/main.c` | PIO I2S sampling (`16 kHz`, INMP441), energy VAD, 5s Wi-Fi WAV upload | Requires `wifi_config.h` copied from `wifi_config.h.example`. |
| `capture/src/wifi_uploader.c` | lwIP TCP multipart WAV upload to `POST /v1/audio/upload` | Sends `X-Device-Token` header matching `INGEST_AUTH_TOKEN`. |
| `condense/server.py` | FastAPI ingestion (`POST /v1/audio/upload`), text ingest (`POST /v1/text/ingest`), arrival briefing (`POST /v1/briefing/arrival`), WebSocket broadcast (`WS /ws/companion`) | Currently calls local `whisper.cpp` in `run_whisper_stt()`. Replace or supplement with **ElevenLabs Scribe STT** when running cloud-only. |
| `condense/proactive_agent.py` | Regex/keyword intent classifier (`briefing_query`, `commitment`, `task`, `lecture`, `racing_copilot`, `note`), local clash detection, arrival briefings | Currently rule-based; ready to be upgraded to LLM / ElevenLabs Conversational AI tool calls. |
| `condense/elevenlabs_voice.py` | HTTP streaming TTS (`eleven_flash_v2_5`) with MD5 disk cache and mock fallback when `ELEVENLABS_API_KEY` is unset | Upgrade path: add **ElevenLabs Scribe STT** and/or **ElevenLabs Agents Platform WebSocket** (`skip_turn`, barge-in `agent_interruption`, webhook tools). |
| `condense/text_storage.py` | Flat-file persistence (`daily_logs/`, `lectures/`, `tasks.txt`, `commitments.txt`) | Safe to extend with quiz state / spaced-recall tracking. |
| `condense/calendar_sync.py` | Google Calendar v3 OAuth2 client (`check_conflicts`, `create_event`) | Requires user-supplied `credentials.json` / `token.json` (gitignored). `server.py` already handles missing tokens gracefully. |
| `condense/static/index.html` | Single-file WebSocket UI with live task/commitment feed, arrival briefing trigger, and browser microphone recording | Ideal testbed when Pico 2 W hardware isn't attached. |

---

## Recommended Next Steps for the Receiving Agent

1. **Replace local `whisper.cpp` dependency with ElevenLabs STT (Scribe):** Update `run_whisper_stt()` in `condense/server.py` (or add an `elevenlabs_stt.py` module) so `condense/` works cleanly on any machine with just `ELEVENLABS_API_KEY`.
2. **Add Lecture Quiz & Summarization Engine:** Extend `proactive_agent.py` and `text_storage.py` to generate structured summaries + interactive quiz questions from `lectures/*.txt`, exposed via API/WebSocket and ElevenLabs Conversational AI.
3. **Wire Full Scheduling Flow:** Use `CalendarSync.check_conflicts()` in `proactive_agent.py` / `server.py` before creating events, and allow voice confirmation to resolve clashes.
4. **Upgrade to ElevenLabs Agents Platform (Optional / Full-Duplex):** Expose `text_storage.py` and `calendar_sync.py` actions as ElevenLabs Webhook/Client Tools and use `skip_turn` for silent lecture mode.

## Repo Hygiene Rules

- Never commit `.env`, `credentials.json`, `token.json`, `wifi_config.h`, or `condense/data/`.
- Keep one-off hardware bringup/debug scripts out of the repository.
