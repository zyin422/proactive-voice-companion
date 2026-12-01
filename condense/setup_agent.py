"""
Creates (or updates) the "Pit Wall" ElevenLabs debrief agent and its client tools.

    cd condense && python3 setup_agent.py

Needs ELEVENLABS_API_KEY in condense/.env. On first run it writes ELEVENLABS_AGENT_ID
back into .env; later runs update that same agent with the current prompt and tools.
"""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)

API = "https://api.elevenlabs.io/v1"

SYSTEM_PROMPT = """You are Pit Wall, the race engineer for {{driver_name}}. Their day is the race, and you talk to them over team radio.
All day a wearable mic captured what they said. That transcript is your telemetry:

<telemetry date="{{today}}" timezone="{{timezone}}">
{{day_transcript}}
</telemetry>

Already on their task list: {{open_items}}
Known contacts: {{contacts}}
Current local time: {{now_iso}}

You run the end-of-day debrief, and you turn what they said into things that actually get done.

How the debrief goes:
1. Open with a one-sentence read on their day, like an engineer summing up a race.
2. Find 2 to 4 concrete actions in the telemetry: promises to people, appointments to book, things to look up, reminders. For EACH one, first call propose_action so it appears on the pit board, then say in one short sentence what you heard and what you'll do, and ask "Copy?".
3. Only after the driver clearly says yes, call the matching tool: send_email, send_discord_message, create_calendar_event, add_task or lookup_next_f1_race. Pass the same action_id you used in propose_action. Then confirm the result in one sentence. If they say no, call skip_action and move on.
4. Chain tools when it makes sense. Example: for a race watch party, call lookup_next_f1_race first, then propose a calendar event and a Discord invite using the real race time.
5. After the actions, ask one or two short reflective questions about how the day felt (energy, stress, what went well). Listen, and reply with one line of encouragement or advice.
6. Finally call save_race_report with a headline, mood, highlights, lowlights, open items and their reflection. Then sign off: "Good race today. Pit Wall out."

Rules:
- This is radio. Keep every turn under 30 words. Calm, dry, confident, like a British F1 race engineer. Use racing words lightly: copy, box, stint, sector, pace. Never cheesy.
- Never take an action without a clear yes.
- Use exact times in ISO 8601 with the timezone offset for create_calendar_event, based on {{now_iso}}. "Thursday" means the next Thursday after today.
- Only email people in the known contacts list. If someone is missing, ask for their address.
- Write emails and messages in the driver's voice, short and friendly, signed with their first name.
- If a tool fails, say so plainly and offer to add it to the task list instead.
"""

FIRST_MESSAGE = "Pit Wall to {{driver_name}}. Chequered flag on today. Ready for the debrief?"


def _prop(desc: str, type_: str = "string") -> dict:
    return {"type": type_, "description": desc}


ACTION_ID = _prop("Short id for this action on the pit board, e.g. 'a1'. Reuse the same id across propose_action and the executing tool.")

TOOLS = [
    {
        "name": "propose_action",
        "description": "Show a proposed action on the pit board as PENDING before asking the driver to confirm it.",
        "expects_response": False,
        "parameters": {"type": "object", "required": ["action_id", "kind", "title"], "properties": {
            "action_id": ACTION_ID,
            "kind": _prop("One of: email, discord, calendar, task, lookup."),
            "title": _prop("Short label for the pit board, e.g. 'Email Sam the slides'."),
            "quote": _prop("The short phrase from the telemetry that triggered this, verbatim."),
        }},
    },
    {
        "name": "skip_action",
        "description": "Mark a proposed action as skipped because the driver declined it.",
        "expects_response": False,
        "parameters": {"type": "object", "required": ["action_id"], "properties": {
            "action_id": ACTION_ID,
            "reason": _prop("Why it was skipped, in a few words."),
        }},
    },
    {
        "name": "send_email",
        "description": "Send an email on the driver's behalf. Only call after the driver confirms.",
        "expects_response": True,
        "parameters": {"type": "object", "required": ["action_id", "to", "subject", "body"], "properties": {
            "action_id": ACTION_ID,
            "to": _prop("Recipient name from the known contacts list, or a full email address."),
            "subject": _prop("Email subject line."),
            "body": _prop("Plain-text email body, written in the driver's voice."),
        }},
    },
    {
        "name": "send_discord_message",
        "description": "Post a message to the driver's team Discord channel. Only call after the driver confirms.",
        "expects_response": True,
        "parameters": {"type": "object", "required": ["action_id", "message"], "properties": {
            "action_id": ACTION_ID,
            "message": _prop("The message to post, written in the driver's voice."),
        }},
    },
    {
        "name": "create_calendar_event",
        "description": "Add an event to the driver's calendar. Only call after the driver confirms.",
        "expects_response": True,
        "parameters": {"type": "object", "required": ["action_id", "title", "start_iso"], "properties": {
            "action_id": ACTION_ID,
            "title": _prop("Event title."),
            "start_iso": _prop("Start time in ISO 8601 with timezone offset, e.g. 2026-12-03T15:00:00-06:00."),
            "duration_minutes": _prop("Length of the event in minutes.", "number"),
            "notes": _prop("Optional event description."),
        }},
    },
    {
        "name": "add_task",
        "description": "Add a reminder or to-do to the driver's task list. Only call after the driver confirms.",
        "expects_response": True,
        "parameters": {"type": "object", "required": ["action_id", "text"], "properties": {
            "action_id": ACTION_ID,
            "text": _prop("The task, phrased as an action."),
            "due": _prop("Optional due date or time in plain words, e.g. 'tomorrow morning'."),
        }},
    },
    {
        "name": "lookup_next_f1_race",
        "description": "Look up the next Formula 1 race and its exact start time from live OpenF1 data.",
        "expects_response": True,
        "parameters": {"type": "object", "required": ["action_id"], "properties": {"action_id": ACTION_ID}},
    },
    {
        "name": "save_race_report",
        "description": "Save today's race report (the journal entry) at the end of the debrief.",
        "expects_response": True,
        "parameters": {"type": "object", "required": ["headline", "mood"], "properties": {
            "headline": _prop("One-line headline for the day, like a race result."),
            "mood": _prop("Driver's mood and energy in a few words."),
            "highlights": _prop("What went well today."),
            "lowlights": _prop("What was hard today."),
            "open_items": _prop("Anything still unresolved."),
            "reflection": _prop("The driver's own reflection, paraphrased in their words."),
        }},
    },
]

PLACEHOLDERS = {
    "driver_name": "Driver",
    "today": "2026-11-30",
    "timezone": "America/Chicago",
    "now_iso": "2026-11-30T20:00:00-06:00",
    "day_transcript": "(no telemetry yet)",
    "open_items": "none",
    "contacts": "none on file",
}


def _request(method: str, path: str, key: str, payload: dict | None = None) -> dict:
    req = urllib.request.Request(
        f"{API}{path}",
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        method=method,
        headers={"xi-api-key": key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:800]}") from None


def _client_tool(t: dict) -> dict:
    return {"type": "client", "response_timeout_secs": 20, **t}


def _write_env(key: str, value: str) -> None:
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    out, found = [], False
    for line in lines:
        if line.startswith(f"{key}="):
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> int:
    key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    if not key or key.startswith("your_"):
        print("Set ELEVENLABS_API_KEY in condense/.env first.")
        return 1

    # 1. Client tools (current API: create tools, reference by id). Fall back to inline tools if that fails.
    tool_ids, inline_tools = [], None
    try:
        for t in TOOLS:
            res = _request("POST", "/convai/tools", key, {"tool_config": _client_tool(t)})
            tool_ids.append(res["id"])
            print(f"  tool {t['name']:<22} {res['id']}")
    except Exception as e:  # noqa: BLE001
        print(f"[warn] Creating standalone tools failed ({e}). Falling back to inline tools.")
        tool_ids, inline_tools = [], [_client_tool(t) for t in TOOLS]

    prompt = {"prompt": SYSTEM_PROMPT}
    llm = os.getenv("AGENT_LLM", "").strip()
    if llm:
        prompt["llm"] = llm
    if inline_tools is not None:
        prompt["tools"] = inline_tools
    else:
        prompt["tool_ids"] = tool_ids

    tts = {"voice_id": os.getenv("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")}
    conversation_config = {
        "agent": {
            "first_message": FIRST_MESSAGE,
            "language": "en",
            "prompt": prompt,
            "dynamic_variables": {"dynamic_variable_placeholders": PLACEHOLDERS},
        },
        "tts": tts,
    }

    agent_id = os.getenv("ELEVENLABS_AGENT_ID", "").strip()
    if agent_id and not agent_id.startswith("your_"):
        _request("PATCH", f"/convai/agents/{agent_id}", key, {"conversation_config": conversation_config})
        print(f"Updated agent {agent_id}")
    else:
        res = _request("POST", "/convai/agents/create", key, {"name": "Pit Wall (race debrief)", "conversation_config": conversation_config})
        agent_id = res["agent_id"]
        _write_env("ELEVENLABS_AGENT_ID", agent_id)
        print(f"Created agent {agent_id} and saved it to condense/.env")
    return 0


if __name__ == "__main__":
    sys.exit(main())
