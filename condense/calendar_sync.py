import os
import datetime
from typing import Optional
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/calendar"]

class CalendarSync:
    def __init__(self, credentials_path: str = "credentials.json", token_path: str = "token.json", non_interactive: bool = False):
        self.credentials_path = credentials_path
        self.token_path = token_path
        self.non_interactive = non_interactive
        self.service = self._authenticate()

    def _authenticate(self):
        creds = None
        if os.path.exists(self.token_path):
            creds = Credentials.from_authorized_user_file(self.token_path, SCOPES)

        if not creds or not creds.valid:
            refreshed = False
            if creds and creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                    refreshed = True
                except Exception:
                    if self.non_interactive:
                        raise
            if not refreshed:
                if self.non_interactive:
                    raise RuntimeError("Calendar OAuth token missing or expired in non-interactive mode.")
                if not os.path.exists(self.credentials_path):
                    raise FileNotFoundError(
                        f"Missing '{self.credentials_path}'. Download OAuth credentials from Google Cloud Console."
                    )
                flow = InstalledAppFlow.from_client_secrets_file(self.credentials_path, SCOPES)
                creds = flow.run_local_server(port=0)

            with open(self.token_path, "w") as token:
                token.write(creds.to_json())

        return build("calendar", "v3", credentials=creds)

    def check_conflicts(self, start_iso: str, end_iso: str):
        """Returns any existing calendar events overlapping [start_iso, end_iso]."""
        events_result = self.service.events().list(
            calendarId="primary",
            timeMin=start_iso,
            timeMax=end_iso,
            singleEvents=True,
            orderBy="startTime"
        ).execute()
        return events_result.get("items", [])

    def create_event(self, summary: str, start_iso: str, end_iso: str, description: Optional[str] = None):
        """Creates an event on the user's primary calendar."""
        event_body = {
            "summary": summary,
            "description": description or "",
            "start": {"dateTime": start_iso},
            "end": {"dateTime": end_iso},
        }
        return self.service.events().insert(calendarId="primary", body=event_body).execute()

if __name__ == "__main__":
    print("[*] Initializing Google Calendar OAuth flow...")
    cal = CalendarSync()
    print("[OK] Authentication successful! 'token.json' has been created.")
    
    # Quick probe: List next 3 events to confirm read/write connectivity
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    events_result = cal.service.events().list(
        calendarId="primary",
        timeMin=now,
        maxResults=3,
        singleEvents=True,
        orderBy="startTime"
    ).execute()
    events = events_result.get("items", [])
    print(f"[OK] Successfully connected to your primary calendar. Found {len(events)} upcoming events.")
    for ev in events:
        start = ev["start"].get("dateTime", ev["start"].get("date"))
        print(f"  - {start}: {ev.get('summary', 'Untitled')}")

