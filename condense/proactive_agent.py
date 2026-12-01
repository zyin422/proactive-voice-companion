import re
from datetime import datetime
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

    def process(self, transcript: str) -> ProactiveResult:
        raw = transcript.strip()
        lower = raw.lower()
        actions = []
        clash = None

        # 0. Always persist raw utterance into daily chronological stream
        log_path = self.storage.append_daily_log(raw)
        actions.append(f"journaled:{log_path.name}")

        # 1. Detect Desk Briefing Query
        briefing_patterns = [
            r"what('s|\s+is)\s+on\s+my\s+plate",
            r"\bbrief\s+me\b",
            r"what\s+do\s+i\s+have",
            r"\b(my\s+tasks|todo\s+list|what\s+should\s+i\s+do|what's\s+next)\b"
        ]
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
        is_lecture = (word_count >= 25 or any(kw in lower for kw in lecture_keywords)) and not (is_briefing or is_commitment or is_task)

        if is_briefing:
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
            spoken = "Note archived."
            summary = f"General memo recorded: {raw}"

        audio_bytes = self.voice.synthesize(spoken) if spoken else b""

        return ProactiveResult(
            transcript=raw,
            intent=intent,
            summary=summary,
            spoken_response=spoken,
            audio_bytes=audio_bytes,
            actions_taken=actions,
            clash_detected=clash
        )
