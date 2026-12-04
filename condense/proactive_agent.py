import re
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field

try:
    from text_storage import TextStorage
    from elevenlabs_voice import ElevenLabsVoice
except ImportError:
    from .text_storage import TextStorage
    from .elevenlabs_voice import ElevenLabsVoice

@dataclass
class ProactiveResult:
    transcript: str
    intent: str
    summary: str
    spoken_response: str
    audio_bytes: bytes = b""
    actions_taken: List[str] = field(default_factory=list)
    clash_detected: Optional[str] = None
    timestamp: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "transcript": self.transcript,
            "intent": self.intent,
            "summary": self.summary,
            "spoken_response": self.spoken_response,
            "has_audio": len(self.audio_bytes) > 0,
            "audio_size_bytes": len(self.audio_bytes),
            "actions_taken": self.actions_taken,
            "clash_detected": self.clash_detected,
            "timestamp": self.timestamp
        }

class ProactiveAgent:
    """
    Boundary-Aware Proactive Companion Brain.
    - Silent during flow (lectures, long technical discussions).
    - Speaks via ElevenLabs at natural boundaries (commitments, clashes, desk briefings, driving co-pilot).
    """
    def __init__(self, storage: TextStorage, voice: Optional[ElevenLabsVoice] = None):
        self.storage = storage
        self.voice = voice or ElevenLabsVoice()
        self.last_summary: Optional[Dict[str, Any]] = None

    @staticmethod
    def _clean_event_title(text: str) -> str:
        """Extracts a concise, readable calendar title from a spoken utterance."""
        title = re.sub(r"\[[^\]]+\]", "", text).strip()
        title = re.sub(
            r"^(uh|um|okay|ok|all right|alright|so|and also|also|hey|can you|please|you know)[,\s]+",
            "",
            title,
            flags=re.IGNORECASE,
        )
        title = re.sub(
            r"^(i'll|i will|i'm going to|i am going to|i have a|i have|remind me to|remember to|need to)\s+",
            "",
            title,
            flags=re.IGNORECASE,
        )
        title = re.sub(
            r"\b(tomorrow|today|tonight)?\s*(from\s+)?\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?\s*(?:to|-)\s*\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)\b",
            "",
            title,
            flags=re.IGNORECASE,
        )
        title = re.sub(
            r"\b(tomorrow|today|tonight)?\s*(at\s+)?\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)\b",
            "",
            title,
            flags=re.IGNORECASE,
        )
        title = re.sub(r"\b(tomorrow|today|tonight|can you add that as well)\b", "", title, flags=re.IGNORECASE)
        title = re.sub(r"\s+", " ", title).strip(" .,-:?")
        if not title:
            return "Scheduled Event"
        return title[0].upper() + title[1:59]

    @staticmethod
    def _parse_clock(hour: int, minute: int, meridiem: Optional[str], fallback_meridiem: Optional[str] = None) -> tuple[int, int]:
        mer = (meridiem or fallback_meridiem or "").lower().replace(".", "")
        if mer == "pm" and hour < 12:
            hour += 12
        elif mer == "am" and hour == 12:
            hour = 0
        return hour % 24, minute

    @classmethod
    def compute_event_window(cls, text: str) -> tuple[str, str]:
        """Derives local ISO start/end timestamps from natural-language times and ranges."""
        lower = text.lower()
        now = datetime.now().astimezone()
        target_date = now + timedelta(days=1) if "tomorrow" in lower else now

        range_match = re.search(
            r'(?:from\s+)?(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\s*(?:to|-)\s*(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)',
            lower,
        )
        if range_match:
            sh, sm, smer, eh, em, emer = range_match.groups()
            s_hr, s_min = cls._parse_clock(int(sh), int(sm or 0), smer, emer)
            e_hr, e_min = cls._parse_clock(int(eh), int(em or 0), emer, smer)
            start_dt = target_date.replace(hour=s_hr, minute=s_min, second=0, microsecond=0)
            end_dt = target_date.replace(hour=e_hr, minute=e_min, second=0, microsecond=0)
            if end_dt <= start_dt:
                end_dt = start_dt + timedelta(hours=1)
            return start_dt.isoformat(), end_dt.isoformat()

        single_match = re.search(r'(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)', lower)
        if single_match:
            sh, sm, smer = single_match.groups()
            s_hr, s_min = cls._parse_clock(int(sh), int(sm or 0), smer)
            start_dt = target_date.replace(hour=s_hr, minute=s_min, second=0, microsecond=0)
            return start_dt.isoformat(), (start_dt + timedelta(hours=1)).isoformat()

        start_dt = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        return start_dt.isoformat(), (start_dt + timedelta(hours=1)).isoformat()

    def _extract_time_slot(self, lower: str) -> Optional[str]:
        """Extracts normalized day + time slot (e.g. 'tomorrow 2 pm') for clash checks."""
        day = "tomorrow" if "tomorrow" in lower else ("tonight" if "tonight" in lower else ("today" if "today" in lower else ""))
        time_match = re.search(r'(\d{1,2}(?::\d{2})?)\s*(a\.?m\.?|p\.?m\.?)', lower)
        if not time_match:
            return None
        t_num = time_match.group(1)
        meridiem = "pm" if "p" in time_match.group(2) else "am"
        return f"{day} {t_num} {meridiem}".strip()

    def _find_local_clash(self, time_slot: Optional[str]) -> Optional[str]:
        """Checks existing commitments and tasks for overlapping time slots."""
        if not time_slot:
            return None
        existing = self.storage.get_recent_commitments(limit=20) + self.storage.get_active_tasks(limit=20)
        slot_norm = time_slot.lower().replace(".", "")
        for item in existing:
            item_norm = item.lower().replace(".", "")
            if slot_norm in item_norm:
                clean = re.sub(r'\(logged:.*?\)', '', item).replace("- [COMMITTED]", "").strip()
                return clean[:60]
        return None

    def generate_arrival_briefing(self) -> ProactiveResult:
        """Synthesizes an executive spoken arrival briefing before the user reaches their desk."""
        tasks = self.storage.get_active_tasks(limit=5)
        commitments = self.storage.get_recent_commitments(limit=5)

        if not tasks and not commitments:
            spoken = "Desk briefing ready. Your queue is clear with zero pending tasks or commitments."
            summary = "Arrival briefing: queue clean."
        else:
            parts = []
            if commitments:
                latest_com = re.sub(r'\(logged:.*?\)', '', commitments[-1]).replace("- [COMMITTED]", "").strip()
                parts.append(f"{len(commitments)} active commitments, latest: {latest_com[:45]}")
            if tasks:
                latest_task = re.sub(r'\(logged:.*?\)', '', tasks[-1]).strip()
                parts.append(f"{len(tasks)} desk tasks, top priority: {latest_task[:45]}")
            spoken = "Desk briefing ready. You have " + ", and ".join(parts) + "."
            summary = f"Arrival briefing: {len(commitments)} commitments, {len(tasks)} tasks."

        audio_bytes = self.voice.synthesize(spoken)
        return ProactiveResult(
            transcript="[ARRIVAL BRIEFING TRIGGERED]",
            intent="briefing_query",
            summary=summary,
            spoken_response=spoken,
            audio_bytes=audio_bytes,
            actions_taken=["briefing_generated"]
        )

    def generate_lecture_quiz(self) -> ProactiveResult:
        """Generates a spoken lecture recall prompt from the latest saved lecture note."""
        lectures = self.storage.get_recent_lectures(limit=1)
        if not lectures:
            spoken = "No lecture notes saved yet. Wear the companion in class first and I will quiz you afterward."
            summary = "Lecture quiz requested: no lecture notes found."
            actions = ["quiz_empty"]
        else:
            latest = lectures[-1]
            subject = latest["subject"].replace("_", " ")
            points = latest["key_points"]
            focus_pt = points[0][:90] if points else "the main takeaway"
            spoken = (
                f"Quick recall quiz on {subject}. "
                f"In your own words, explain the core idea behind: {focus_pt}?"
            )
            summary = f"Lecture quiz generated for {latest['filename']} ({len(points)} key points)."
            actions = [f"quiz_generated:{latest['filename']}"]

        audio_bytes = self.voice.synthesize(spoken)
        return ProactiveResult(
            transcript="[LECTURE QUIZ TRIGGERED]",
            intent="lecture_quiz",
            summary=summary,
            spoken_response=spoken,
            audio_bytes=audio_bytes,
            actions_taken=actions,
        )

    def generate_end_of_day_briefing(self) -> ProactiveResult:
        """Synthesizes an end-of-day spoken wrapup covering lectures, commitments, and tasks."""
        lectures = self.storage.get_recent_lectures(limit=5)
        commitments = self.storage.get_recent_commitments(limit=5)
        tasks = self.storage.get_active_tasks(limit=5)

        if not lectures and not commitments and not tasks:
            spoken = "End-of-day brief: nothing pending. Zero open tasks, commitments, or lectures logged today."
            summary = "End-of-day brief: clear."
        else:
            segments = []
            if lectures:
                subjects = ", ".join(lec["subject"].replace("_", " ") for lec in lectures[-2:])
                segments.append(f"{len(lectures)} lecture note sets captured, including {subjects}")
            if commitments:
                latest_com = re.sub(r'\(logged:.*?\)', '', commitments[-1]).replace("- [COMMITTED]", "").strip()
                segments.append(f"{len(commitments)} commitments, latest: {latest_com[:45]}")
            if tasks:
                latest_task = re.sub(r'\(logged:.*?\)', '', tasks[-1]).strip()
                segments.append(f"{len(tasks)} tasks queued, top item: {latest_task[:45]}")
            spoken = "End-of-day brief. Today you logged " + "; ".join(segments) + "."
            summary = f"EOD brief: {len(lectures)} lectures, {len(commitments)} commitments, {len(tasks)} tasks."

        audio_bytes = self.voice.synthesize(spoken)
        return ProactiveResult(
            transcript="[END OF DAY BRIEFING TRIGGERED]",
            intent="eod_briefing",
            summary=summary,
            spoken_response=spoken,
            audio_bytes=audio_bytes,
            actions_taken=["eod_briefing_generated"],
        )

    def notify_schedule_conflict(self, summary_title: str, conflict_summary: str) -> ProactiveResult:
        """Builds a spoken scheduling conflict notification when Google Calendar flags an overlap."""
        spoken = f"Calendar alert: {summary_title[:35]} overlaps with {conflict_summary[:40]}."
        audio_bytes = self.voice.synthesize(spoken)
        return ProactiveResult(
            transcript=summary_title,
            intent="schedule_conflict",
            summary=f"Google Calendar conflict detected: {conflict_summary}",
            spoken_response=spoken,
            audio_bytes=audio_bytes,
            actions_taken=["gcal_conflict_alerted"],
            clash_detected=conflict_summary,
        )

    def summarize_recent_transcripts(self, limit: int = 25) -> Dict[str, Any]:
        """Condenses recent raw transcripts into readable key points and scheduling items."""
        entries = self.storage.get_recent_logs(limit=limit)
        cleaned_chunks: List[str] = []
        for entry in entries:
            txt = re.sub(r"\[[^\]]+\]", "", entry.get("transcript", "")).strip()
            txt = re.sub(r"\s+", " ", txt)
            if txt and len(txt) > 2:
                cleaned_chunks.append(txt)

        if not cleaned_chunks:
            result = {
                "summary": "No speech transcripts captured yet.",
                "key_points": [],
                "schedule_items": [],
                "count": 0,
                "spoken_response": "",
                "audio_bytes": b"",
            }
            self.last_summary = result
            return result

        # Merge split fragments when one chunk ends mid-range/mid-clause and the next continues it
        merged: List[str] = []
        for chunk in cleaned_chunks:
            if merged and (
                re.search(r"(from\s+\d{1,2}(?::\d{2})?\.?$|at\s*$|,\s*$|um\.?$|uh\.?$)", merged[-1], re.IGNORECASE)
                or re.match(r"^(to\s+\d{1,2}|a\.?m\.?|p\.?m\.?|tomorrow)", chunk, re.IGNORECASE)
            ):
                merged[-1] = merged[-1].rstrip(".") + " " + chunk
            else:
                merged.append(chunk)

        schedule_re = re.compile(
            r"\b(i'll|i will|remind me|remember to|need to|have a meeting|meeting|schedule|appointment)\b"
            r"|\b(tomorrow|today|tonight)\s+(at|from)\s+\d{1,2}"
            r"|\b\d{1,2}(?::\d{2})?\s*(a\.?m\.?|p\.?m\.?)\b",
            re.IGNORECASE,
        )

        seen = set()
        key_points: List[str] = []
        schedule_items: List[Dict[str, str]] = []

        for text in merged:
            norm = text.lower()
            if norm in seen:
                continue
            seen.add(norm)
            if schedule_re.search(text):
                start_iso, end_iso = self.compute_event_window(text)
                title = self._clean_event_title(text)
                schedule_items.append({
                    "title": title,
                    "raw": text,
                    "start": start_iso,
                    "end": end_iso,
                })
            else:
                key_points.append(text)

        sections = []
        if schedule_items:
            lines = ["Schedule Items:"]
            for item in schedule_items:
                s_disp = datetime.fromisoformat(item["start"]).strftime("%a %b %d, %I:%M %p")
                e_disp = datetime.fromisoformat(item["end"]).strftime("%I:%M %p")
                lines.append(f"  • {item['title']} ({s_disp} – {e_disp})")
            sections.append("\n".join(lines))

        if key_points:
            lines = ["Notes & Discussion:"]
            for kp in key_points[-5:]:
                lines.append(f"  • {kp}")
            sections.append("\n".join(lines))

        summary_text = "\n\n".join(sections) if sections else "No actionable speech captured."
        spoken = f"Summarized {len(cleaned_chunks)} transcripts. Ready with {len(schedule_items)} schedule items."
        result = {
            "summary": summary_text,
            "key_points": key_points,
            "schedule_items": schedule_items,
            "count": len(cleaned_chunks),
            "spoken_response": spoken,
            "audio_bytes": self.voice.synthesize(spoken),
        }
        self.last_summary = result
        return result

    def post_summary_to_calendar(self, cal_sync: Any = None) -> Dict[str, Any]:
        """Posts parsed scheduling items from the summary to Google Calendar."""
        if self.last_summary is None:
            self.summarize_recent_transcripts()

        items = list((self.last_summary or {}).get("schedule_items", []))
        if not items:
            spoken = "No scheduling items found to post."
            return {
                "created_events": [],
                "conflicts": [],
                "spoken_response": spoken,
                "audio_bytes": b"",
            }

        if cal_sync is None:
            spoken = f"Google Calendar is not authenticated. {len(items)} items kept locally."
            return {
                "created_events": [],
                "conflicts": [],
                "spoken_response": spoken,
                "audio_bytes": b"",
            }

        created_events = []
        conflicts = []
        for item in items:
            if isinstance(item, str):
                title = self._clean_event_title(item)
                start_iso, end_iso = self.compute_event_window(item)
                raw = item
            else:
                title = item["title"]
                start_iso = item["start"]
                end_iso = item["end"]
                raw = item["raw"]

            existing = cal_sync.check_conflicts(start_iso=start_iso, end_iso=end_iso)
            if existing:
                conflict_name = existing[0].get("summary", "Existing event")
                conflicts.append({"item": title, "conflict": conflict_name, "start": start_iso})
                continue

            ev = cal_sync.create_event(
                summary=title,
                start_iso=start_iso,
                end_iso=end_iso,
                description=f"Captured via Pico: {raw}",
            )
            created_events.append({
                "summary": title,
                "start": start_iso,
                "end": end_iso,
                "htmlLink": ev.get("htmlLink", ""),
            })

        if created_events and conflicts:
            spoken = f"Posted {len(created_events)} events to calendar, skipped {len(conflicts)} conflict."
        elif created_events:
            spoken = f"Posted {len(created_events)} event{'s' if len(created_events) > 1 else ''} to Google Calendar."
        elif conflicts:
            spoken = f"Skipped {conflicts[0]['item']}: overlaps with {conflicts[0]['conflict']}."
        else:
            spoken = "No calendar updates made."

        return {
            "created_events": created_events,
            "conflicts": conflicts,
            "spoken_response": spoken,
            "audio_bytes": self.voice.synthesize(spoken),
        }

    def process(self, transcript: str, speak: bool = True) -> ProactiveResult:
        raw = transcript.strip()
        lower = raw.lower()
        actions = []
        clash = None

        # 0. Always persist raw utterance into daily chronological stream
        log_path = self.storage.append_daily_log(raw)
        actions.append(f"journaled:{log_path.name}")

        # 1. Detect Lecture Quiz / End-of-Day / Desk Briefing Queries
        quiz_patterns = [r"\bquiz\s+me\b", r"\blecture\s+quiz\b", r"\btest\s+my\s+recall\b"]
        eod_patterns = [r"\bend\s+of\s+day\b", r"\bdaily\s+brief\b", r"\bwrap\s+up\b"]
        briefing_patterns = [
            r"what('s|\s+is)\s+on\s+my\s+plate",
            r"\bbrief\s+me\b",
            r"what\s+do\s+i\s+have",
            r"\b(my\s+tasks|todo\s+list|what\s+should\s+i\s+do|what's\s+next)\b"
        ]
        is_quiz = any(re.search(pat, lower) for pat in quiz_patterns)
        is_eod = any(re.search(pat, lower) for pat in eod_patterns)
        is_briefing = any(re.search(pat, lower) for pat in briefing_patterns)

        # 2. Detect Commitment Catching ("I'll send...", "I will email...", "I promise to...")
        commitment_patterns = [
            r"\b(i'll|i will|i promise to|i am going to|i'm going to)\s+(send|email|finish|submit|check|review|call|meet|deliver|push)\b",
            r"\b(i will make sure|i'll have it ready)\b"
        ]
        is_commitment = any(re.search(pat, lower) for pat in commitment_patterns)

        # 3. Detect Racing / Driving Co-Pilot ("pit stop", "lap", "traffic", "driving", "highway")
        racing_keywords = ["pit stop", "lap time", "traffic", "driving", "highway", "interstate", "route", "commute", "car", "racing"]
        is_racing = any(kw in lower for kw in racing_keywords)

        # 4. Detect Explicit Action Item / Todo
        task_keywords = ["remember to", "need to", "don't forget to", "remind me to", "todo", "action item", "buy", "homework"]
        is_task = any(kw in lower for kw in task_keywords)

        # 5. Detect Lecture / Deep Technical Flow (silent capture, zero interruption)
        lecture_keywords = ["lecture", "theorem", "algorithm", "distributed", "consensus", "gradient", "architecture", "professor"]
        word_count = len(raw.split())
        is_lecture = (word_count >= 25 or any(kw in lower for kw in lecture_keywords)) and not (is_quiz or is_eod or is_briefing or is_commitment or is_task)

        if is_quiz:
            res = self.generate_lecture_quiz()
            res.transcript = raw
            res.actions_taken = actions + res.actions_taken
            return res

        elif is_eod:
            res = self.generate_end_of_day_briefing()
            res.transcript = raw
            res.actions_taken = actions + res.actions_taken
            return res

        elif is_briefing:
            res = self.generate_arrival_briefing()
            res.transcript = raw
            res.actions_taken = actions + res.actions_taken
            return res

        elif is_commitment:
            intent = "commitment"
            time_slot = self._extract_time_slot(lower)
            clash = self._find_local_clash(time_slot)
            self.storage.append_commitment(raw, deadline=time_slot)
            actions.append("commitment_logged")
            if clash:
                actions.append("clash_flagged")
                spoken = f"Schedule clash at {time_slot}: conflicts with {clash[:35]}. Logged anyway."
                summary = f"Commitment logged with clash ({time_slot}): {raw}"
            else:
                match = re.search(r"(?:i'll|i will)\s+(.+?)(?:\.|$|,)", lower)
                phrase = match.group(1).strip() if match else raw
                spoken = f"Commitment noted: {phrase[:45]}."
                summary = f"Commitment detected: {raw}"

        elif is_racing:
            intent = "racing_copilot"
            self.storage.append_action_item(f"[COPILOT] {raw}")
            actions.append("copilot_logged")
            spoken = f"Co-pilot logged."
            summary = f"In-transit / Driving co-pilot entry: {raw}"

        elif is_task:
            intent = "task"
            time_slot = self._extract_time_slot(lower)
            clash = self._find_local_clash(time_slot)
            self.storage.append_action_item(raw, due_date=time_slot)
            actions.append("task_logged")
            if clash:
                actions.append("clash_flagged")
                spoken = f"Task added, but {time_slot} clashes with {clash[:30]}."
                summary = f"Task captured with clash ({time_slot}): {raw}"
            else:
                clean_str = re.sub(r"^(remind me to|remember to|need to|don't forget to)\s+", "", raw, flags=re.IGNORECASE)
                spoken = f"Added to desk checklist: {clean_str[:40]}."
                summary = f"Task captured: {raw}"

        elif is_lecture:
            intent = "lecture"
            # Condense key sentences silently without interrupting flow
            sentences = [s.strip() for s in re.split(r'[.!?]+', raw) if s.strip()]
            subject = "Lecture_Capture"
            for kw in lecture_keywords:
                if kw in lower:
                    subject = f"Lecture_{kw.capitalize()}"
                    break
            lec_path = self.storage.save_lecture_notes(
                subject=subject,
                summary=raw,
                key_points=sentences[:5]
            )
            actions.append(f"lecture_saved:{lec_path.name}")
            # Silent during lecture flow: no ElevenLabs interruption
            return ProactiveResult(
                transcript=raw,
                intent=intent,
                summary=f"Silently condensed lecture segment into {lec_path.name}",
                spoken_response="",
                audio_bytes=b"",
                actions_taken=actions
            )

        else:
            intent = "note"
            spoken = ""
            summary = f"General memo recorded: {raw}"

        audio_bytes = self.voice.synthesize(spoken) if (speak and spoken) else b""

        return ProactiveResult(
            transcript=raw,
            intent=intent,
            summary=summary,
            spoken_response=spoken if speak else "",
            audio_bytes=audio_bytes,
            actions_taken=actions,
            clash_detected=clash
        )
