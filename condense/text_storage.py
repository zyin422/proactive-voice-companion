from pathlib import Path
from datetime import datetime
from typing import List, Optional

class TextStorage:
    """
    Transparent, zero-dependency text storage for transcribed audio and extracted notes.
    Stores clean, human-readable text files directly on disk.
    """
    def __init__(self, base_dir: str = "./data/notes"):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        (self.base_dir / "lectures").mkdir(exist_ok=True)
        (self.base_dir / "daily_logs").mkdir(exist_ok=True)

    def append_daily_log(self, text: str, timestamp: Optional[datetime] = None) -> Path:
        """Appends timestamped speech/memo to today's rolling daily log."""
        ts = timestamp or datetime.now()
        date_str = ts.strftime("%Y-%m-%d")
        time_str = ts.strftime("%H:%M:%S")
        log_file = self.base_dir / "daily_logs" / f"{date_str}_daily_log.txt"

        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{time_str}] {text.strip()}\n\n")
        return log_file

    def save_lecture_notes(
        self,
        subject: str,
        summary: str,
        key_points: List[str],
        timestamp: Optional[datetime] = None
    ) -> Path:
        """Saves a structured, cleanly formatted text document for a class lecture."""
        ts = timestamp or datetime.now()
        date_str = ts.strftime("%Y-%m-%d")
        safe_subject = "".join(c for c in subject if c.isalnum() or c in (" ", "_", "-")).strip().replace(" ", "_")
        filename = self.base_dir / "lectures" / f"{date_str}_{safe_subject}.txt"

        with open(filename, "w", encoding="utf-8") as f:
            f.write("=" * 60 + "\n")
            f.write(f"COURSE / TOPIC: {subject}\n")
            f.write(f"RECORDED AT:    {ts.strftime('%Y-%m-%d %H:%M')}\n")
            f.write("=" * 60 + "\n\n")
            f.write("--- SUMMARY ---\n")
            f.write(f"{summary.strip()}\n\n")
            f.write("--- KEY CONCEPTS & FORMULAS ---\n")
            for pt in key_points:
                f.write(f"  * {pt}\n")
            f.write("\n" + "=" * 60 + "\n")
        return filename

    def append_action_item(self, task: str, due_date: Optional[str] = None) -> Path:
        """Appends a to-do item to a central tasks.txt file."""
        task_file = self.base_dir / "tasks.txt"
        ts_now = datetime.now().strftime("%Y-%m-%d %H:%M")
        due_str = f" [Due: {due_date}]" if due_date else ""

        with open(task_file, "a", encoding="utf-8") as f:
            f.write(f"- [ ] {task}{due_str}  (logged: {ts_now})\n")
        return task_file

    def append_commitment(self, statement: str, deadline: Optional[str] = None) -> Path:
        """Appends an outward commitment or promise to commitments.txt."""
        com_file = self.base_dir / "commitments.txt"
        ts_now = datetime.now().strftime("%Y-%m-%d %H:%M")
        due_str = f" [By: {deadline}]" if deadline else ""

        with open(com_file, "a", encoding="utf-8") as f:
            f.write(f"- [COMMITTED] {statement}{due_str}  (logged: {ts_now})\n")
        return com_file

    def get_active_tasks(self, limit: int = 5) -> List[str]:
        """Returns the most recent unchecked tasks from tasks.txt."""
        task_file = self.base_dir / "tasks.txt"
        if not task_file.exists():
            return []
        tasks = []
        with open(task_file, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("- [ ]"):
                    tasks.append(line.strip()[5:].strip())
        return tasks[-limit:]

    def get_recent_commitments(self, limit: int = 5) -> List[str]:
        """Returns recent captured commitments."""
        com_file = self.base_dir / "commitments.txt"
        if not com_file.exists():
            return []
        commitments = []
        with open(com_file, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    commitments.append(line.strip())
        return commitments[-limit:]

    def get_recent_lectures(self, limit: int = 5) -> List[dict]:
        """Returns parsed metadata and key points from the most recent lecture notes."""
        lecture_dir = self.base_dir / "lectures"
        if not lecture_dir.exists():
            return []
        files = sorted(lecture_dir.glob("*.txt"))[-limit:]
        lectures = []
        for path in files:
            content = path.read_text(encoding="utf-8")
            subject = path.stem
            key_points = []
            for line in content.splitlines():
                stripped = line.strip()
                if stripped.startswith("COURSE / TOPIC:"):
                    subject = stripped.split(":", 1)[1].strip()
                elif stripped.startswith("* "):
                    key_points.append(stripped[2:].strip())
            lectures.append({
                "filename": path.name,
                "subject": subject,
                "key_points": key_points,
                "content": content,
            })
        return lectures

    def get_recent_logs(self, limit: int = 20) -> List[dict]:
        """Returns the most recent timestamped transcript entries from daily logs."""
        log_dir = self.base_dir / "daily_logs"
        if not log_dir.exists():
            return []
        entries = []
        for path in sorted(log_dir.glob("*_daily_log.txt")):
            date_part = path.stem.replace("_daily_log", "")
            for line in path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith("[") and "]" in stripped:
                    ts_part, text_part = stripped[1:].split("]", 1)
                    entries.append({
                        "timestamp": f"{date_part} {ts_part.strip()}",
                        "transcript": text_part.strip(),
                    })
                else:
                    entries.append({
                        "timestamp": date_part,
                        "transcript": stripped,
                    })
        return entries[-limit:]

    def clear_all_logs(self) -> None:
        """Deletes all stored daily logs, lectures, tasks, and commitments."""
        for sub in ("daily_logs", "lectures"):
            d = self.base_dir / sub
            if d.exists():
                for p in d.glob("*.txt"):
                    p.unlink(missing_ok=True)
        for fname in ("tasks.txt", "commitments.txt"):
            (self.base_dir / fname).unlink(missing_ok=True)
