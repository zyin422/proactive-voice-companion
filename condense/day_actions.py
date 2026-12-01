"""
Pit Wall action executors.

Each executor is called by the ElevenLabs debrief agent (via a client tool in the
browser -> POST /v1/actions/{name}) after the wearer confirms by voice.
Every executor returns an ActionResult whose `message` is read back to the agent.

Executors run for real when their credentials are configured and fall back to a
clearly labeled simulation otherwise, so the demo never hard-fails.
"""
import datetime
import json
import os
import smtplib
import ssl
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field, asdict
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    from text_storage import TextStorage
except ImportError:
    from .text_storage import TextStorage

OPENF1_BASE = "https://api.openf1.org/v1"


@dataclass
class ActionResult:
    ok: bool
    message: str
    simulated: bool = False
    link: Optional[str] = None
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _http_json(url: str, payload: Optional[dict] = None, timeout: int = 10) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("User-Agent", "pit-wall-companion/1.0")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
        return json.loads(body) if body.strip() else None


def _ics_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


class PitWall:
    def __init__(self, storage: TextStorage, data_dir: Path, calendar_factory: Optional[Callable[[], Any]] = None):
        self.storage = storage
        self.data_dir = Path(data_dir)
        self.ics_dir = self.data_dir / "ics"
        self.ics_dir.mkdir(parents=True, exist_ok=True)
        self.journal_dir = self.data_dir / "notes" / "race_reports"
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        self.calendar_factory = calendar_factory
        self.contacts = self._load_contacts()

    # ------------------------------------------------------------------ contacts
    def _load_contacts(self) -> Dict[str, str]:
        for candidate in (self.data_dir / "contacts.json", Path(__file__).resolve().parent / "demo" / "contacts.example.json"):
            if candidate.exists():
                try:
                    raw = json.loads(candidate.read_text(encoding="utf-8"))
                    return {k.lower(): v for k, v in raw.items()}
                except json.JSONDecodeError:
                    pass
        return {}

    def contacts_summary(self) -> str:
        if not self.contacts:
            return "none on file"
        return ", ".join(f"{name.title()} <{email}>" for name, email in self.contacts.items())

    def _resolve_email(self, to: str) -> Optional[str]:
        to = (to or "").strip()
        if "@" in to:
            return to
        return self.contacts.get(to.lower()) or self.contacts.get(to.split(" ")[0].lower())

    # ------------------------------------------------------------------ actions
    def send_discord_message(self, message: str, **_: Any) -> ActionResult:
        message = (message or "").strip()
        if not message:
            return ActionResult(False, "No message text was given.")
        webhook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
        if not webhook:
            return ActionResult(True, f"Simulated: posted to team Discord: {message}", simulated=True)
        try:
            _http_json(webhook, {"content": message, "username": "Pit Wall"})
            return ActionResult(True, "Posted to the team Discord channel.")
        except Exception as e:  # noqa: BLE001
            return ActionResult(False, f"Discord post failed: {e}")

    def send_email(self, to: str, subject: str, body: str, **_: Any) -> ActionResult:
        address = self._resolve_email(to)
        if not address:
            return ActionResult(False, f"I don't have an email address for {to}. Ask the driver for it.")
        host = os.getenv("SMTP_HOST", "").strip()
        user = os.getenv("SMTP_USER", "").strip()
        password = os.getenv("SMTP_PASSWORD", "").strip()
        if not (host and user and password):
            return ActionResult(True, f"Simulated: emailed {address} with subject '{subject}'.", simulated=True,
                                data={"to": address, "subject": subject, "body": body})
        try:
            msg = EmailMessage()
            msg["From"] = os.getenv("SMTP_FROM", user)
            msg["To"] = address
            msg["Subject"] = subject
            msg.set_content(body)
            port = int(os.getenv("SMTP_PORT", "465"))
            if port == 465:
                with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=15) as s:
                    s.login(user, password)
                    s.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=15) as s:
                    s.starttls(context=ssl.create_default_context())
                    s.login(user, password)
                    s.send_message(msg)
            return ActionResult(True, f"Email sent to {address}.", data={"to": address, "subject": subject})
        except Exception as e:  # noqa: BLE001
            return ActionResult(False, f"Email failed: {e}")

    def create_calendar_event(self, title: str, start_iso: str, duration_minutes: Any = 60,
                              notes: str = "", **_: Any) -> ActionResult:
        try:
            start = datetime.datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return ActionResult(False, f"Could not read the start time '{start_iso}'. Use ISO 8601, like 2026-12-03T15:00:00-06:00.")
        if start.tzinfo is None:
            start = start.astimezone()  # assume the server's local timezone
        try:
            minutes = int(float(duration_minutes or 60))
        except (TypeError, ValueError):
            minutes = 60
        end = start + datetime.timedelta(minutes=minutes)
        when = start.astimezone().strftime("%A %b %-d at %-I:%M %p")

        # Real Google Calendar when token.json exists
        if self.calendar_factory is not None:
            try:
                cal = self.calendar_factory()
                if cal is not None:
                    clashes = cal.check_conflicts(start.isoformat(), end.isoformat())
                    event = cal.create_event(summary=title, start_iso=start.isoformat(), end_iso=end.isoformat(), description=notes)
                    clash_note = ""
                    if clashes:
                        clash_note = f" Heads up: it overlaps {clashes[0].get('summary', 'another event')}."
                    return ActionResult(True, f"Added '{title}' to Google Calendar for {when}.{clash_note}",
                                        link=event.get("htmlLink"))
            except Exception as e:  # noqa: BLE001
                print(f"[PITWALL] Google Calendar unavailable, falling back to .ics: {e}", flush=True)

        # Fallback: downloadable .ics invite
        uid = f"{uuid.uuid4()}@pitwall"
        fmt = "%Y%m%dT%H%M%SZ"
        ics = "\r\n".join([
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Pit Wall//EN", "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{datetime.datetime.now(datetime.timezone.utc).strftime(fmt)}",
            f"DTSTART:{start.astimezone(datetime.timezone.utc).strftime(fmt)}",
            f"DTEND:{end.astimezone(datetime.timezone.utc).strftime(fmt)}",
            f"SUMMARY:{_ics_escape(title)}",
            f"DESCRIPTION:{_ics_escape(notes or 'Booked by Pit Wall')}",
            "END:VEVENT", "END:VCALENDAR", "",
        ])
        name = f"{start.strftime('%Y%m%d_%H%M')}_{uid[:8]}.ics"
        (self.ics_dir / name).write_text(ics, encoding="utf-8")
        return ActionResult(True, f"Calendar invite for '{title}' on {when} is ready.", link=f"/v1/files/ics/{name}",
                            data={"title": title, "start": start.isoformat(), "end": end.isoformat()})

    def add_task(self, text: str, due: str = "", **_: Any) -> ActionResult:
        text = (text or "").strip()
        if not text:
            return ActionResult(False, "No task text was given.")
        self.storage.append_action_item(text, due_date=due or None)
        return ActionResult(True, f"Added to your list: {text}" + (f", due {due}." if due else "."))

    def lookup_next_f1_race(self, **_: Any) -> ActionResult:
        now = datetime.datetime.now(datetime.timezone.utc)
        query = urllib.parse.urlencode({"year": now.year, "session_name": "Race"})
        try:
            sessions = _http_json(f"{OPENF1_BASE}/sessions?{query}") or []
            upcoming = []
            for s in sessions:
                start = datetime.datetime.fromisoformat(s["date_start"])
                if start > now and not s.get("is_cancelled"):
                    upcoming.append((start, s))
            if not upcoming:
                return ActionResult(True, "No more races on the calendar this season.")
            start, s = min(upcoming, key=lambda x: x[0])
            meeting_name = s.get("country_name", "")
            try:
                meetings = _http_json(f"{OPENF1_BASE}/meetings?meeting_key={s['meeting_key']}") or []
                if meetings:
                    meeting_name = meetings[0].get("meeting_name", meeting_name)
            except Exception:  # noqa: BLE001
                pass
            local = start.astimezone()
            msg = (f"Next race: {meeting_name} at {s.get('circuit_short_name', s.get('location', ''))}, "
                   f"lights out {local.strftime('%A %b %-d at %-I:%M %p')} local time "
                   f"(start ISO {local.isoformat()}).")
            return ActionResult(True, msg, data={"meeting": meeting_name, "start_iso": local.isoformat(),
                                                 "circuit": s.get("circuit_short_name")})
        except Exception as e:  # noqa: BLE001
            return ActionResult(False, f"OpenF1 lookup failed: {e}")

    def save_race_report(self, headline: str = "", mood: str = "", highlights: str = "", lowlights: str = "",
                         open_items: str = "", reflection: str = "", **_: Any) -> ActionResult:
        now = datetime.datetime.now()
        report = {
            "date": now.strftime("%Y-%m-%d"),
            "saved_at": now.isoformat(timespec="seconds"),
            "headline": headline, "mood": mood, "highlights": highlights,
            "lowlights": lowlights, "open_items": open_items, "reflection": reflection,
        }
        path = self.journal_dir / f"{now.strftime('%Y-%m-%d')}_race_report.json"
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return ActionResult(True, "Race report saved to your journal.", data=report)

    # ------------------------------------------------------------------ dispatch
    def registry(self) -> Dict[str, Callable[..., ActionResult]]:
        return {
            "send_discord_message": self.send_discord_message,
            "send_email": self.send_email,
            "create_calendar_event": self.create_calendar_event,
            "add_task": self.add_task,
            "lookup_next_f1_race": self.lookup_next_f1_race,
            "save_race_report": self.save_race_report,
        }

    def run(self, name: str, params: Dict[str, Any]) -> ActionResult:
        fn = self.registry().get(name)
        if fn is None:
            return ActionResult(False, f"Unknown action '{name}'.")
        clean = {k: v for k, v in (params or {}).items() if k != "action_id"}
        try:
            return fn(**clean)
        except TypeError as e:
            return ActionResult(False, f"Bad parameters for {name}: {e}")


def load_sample_day(storage: TextStorage, sample_path: Path) -> List[str]:
    """Writes the scripted demo day into today's daily log, keeping each line's own HH:MM stamp."""
    today = datetime.date.today()
    lines: List[str] = []
    log_file = storage.base_dir / "daily_logs" / f"{today.isoformat()}_daily_log.txt"
    if log_file.exists():
        log_file.unlink()
    for raw in sample_path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        stamp, _, text = raw.partition(" ")
        try:
            t = datetime.datetime.strptime(stamp, "%H:%M").time()
            ts = datetime.datetime.combine(today, t)
        except ValueError:
            ts, text = datetime.datetime.now(), raw
        storage.append_daily_log(text, timestamp=ts)
        lines.append(text)
    return lines


def read_day_transcript(storage: TextStorage, max_chars: int = 12000) -> str:
    log_file = storage.base_dir / "daily_logs" / f"{datetime.date.today().isoformat()}_daily_log.txt"
    if not log_file.exists():
        return ""
    text = "\n".join(line for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip())
    return text[-max_chars:]
