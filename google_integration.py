"""Small Google Workspace adapter for Orbit's existing capabilities.

Put a Google OAuth Desktop-app credentials JSON at credentials.json (or set
GOOGLE_CLIENT_SECRET_FILE), then run `python google_integration.py` once.
"""
from __future__ import annotations

import base64
import os
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from capabilities import handler

ROOT = Path(__file__).resolve().parent
CLIENT_FILE = Path(os.getenv("GOOGLE_CLIENT_SECRET_FILE", ROOT / "credentials.json"))
TOKEN_FILE = Path(os.getenv("GOOGLE_TOKEN_FILE", ROOT / "token.json"))
TIMEZONE = os.getenv("ORBIT_TIMEZONE", "Asia/Kolkata")
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]


def services():
    """Load cached OAuth credentials and return Gmail + Calendar clients."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES) if TOKEN_FILE.exists() else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    if not creds or not creds.valid:
        if not CLIENT_FILE.exists():
            raise RuntimeError(f"Google OAuth credentials not found: {CLIENT_FILE}")
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), SCOPES)
        creds = flow.run_local_server(port=0)
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return (build("gmail", "v1", credentials=creds, cache_discovery=False),
            build("calendar", "v3", credentials=creds, cache_discovery=False))


def _local_day(value: str):
    d = date.fromisoformat(value)
    tz = ZoneInfo(TIMEZONE)
    start = datetime.combine(d, time.min, tzinfo=tz)
    return start, start + timedelta(days=1)


def _gmail_search(args):
    gmail, _ = services()
    query = args["query"].strip()
    if query.lower() == "unread":
        query = "is:unread"
    response = gmail.users().messages().list(userId="me", q=query, maxResults=10).execute()
    messages = []
    for item in response.get("messages", []):
        msg = gmail.users().messages().get(
            userId="me", id=item["id"], format="metadata",
            metadataHeaders=["From", "To", "Subject", "Date"],
        ).execute()
        headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
        messages.append({
            "id": msg["id"], "thread_id": msg.get("threadId"),
            "from": headers.get("from", ""), "to": headers.get("to", ""),
            "subject": headers.get("subject", "(no subject)"),
            "date": headers.get("date", ""), "snippet": msg.get("snippet", ""),
        })
    return {"emails": messages}


def _gmail_send(args):
    if args.get("attachments"):
        raise ValueError("Gmail attachment sending is not enabled in this minimal integration.")
    gmail, _ = services()
    message = EmailMessage()
    message["To"] = args["to"]
    message["Subject"] = args["subject"]
    message.set_content(args["body"])
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    sent = gmail.users().messages().send(userId="me", body={"raw": raw}).execute()
    return {"sent": True, "message_id": sent["id"], "thread_id": sent.get("threadId")}


def _calendar_list(args):
    _, calendar = services()
    start, end = _local_day(args["date"])
    response = calendar.events().list(
        calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=100,
    ).execute()
    events = []
    for event in response.get("items", []):
        events.append({
            "id": event["id"], "title": event.get("summary", "(no title)"),
            "start": event.get("start", {}).get("dateTime", event.get("start", {}).get("date")),
            "end": event.get("end", {}).get("dateTime", event.get("end", {}).get("date")),
            "location": event.get("location", ""),
        })
    return {"events": events}


def _calendar_free(args):
    _, calendar = services()
    start, end = _local_day(args["date"])
    result = calendar.freebusy().query(body={
        "timeMin": start.isoformat(), "timeMax": end.isoformat(),
        "timeZone": TIMEZONE, "items": [{"id": "primary"}],
    }).execute()
    busy = result.get("calendars", {}).get("primary", {}).get("busy", [])
    tz = ZoneInfo(TIMEZONE)
    cursor = datetime.combine(start.date(), time(9), tzinfo=tz)
    close = datetime.combine(start.date(), time(18), tzinfo=tz)
    slots = []
    for block in busy:
        bstart = datetime.fromisoformat(block["start"].replace("Z", "+00:00")).astimezone(tz)
        bend = datetime.fromisoformat(block["end"].replace("Z", "+00:00")).astimezone(tz)
        if bstart > cursor:
            slots.append(f"{cursor:%H:%M}-{min(bstart, close):%H:%M}")
        cursor = max(cursor, bend)
    if cursor < close:
        slots.append(f"{cursor:%H:%M}-{close:%H:%M}")
    return {"free_slots": [s for s in slots if not s.endswith("-09:00") and not s.startswith("18:00-")]}


def _calendar_create(args):
    _, calendar = services()
    raw_start = args["start"].replace("Z", "+00:00")
    start = datetime.fromisoformat(raw_start)
    if start.tzinfo is None:
        start = start.replace(tzinfo=ZoneInfo(TIMEZONE))
    end = start + timedelta(minutes=int(args.get("duration_min", 60)))
    body = {
        "summary": args["title"],
        "start": {"dateTime": start.isoformat(), "timeZone": TIMEZONE},
        "end": {"dateTime": end.isoformat(), "timeZone": TIMEZONE},
    }
    if args.get("location"):
        body["location"] = args["location"]
    event = calendar.events().insert(calendarId="primary", body=body).execute()
    return {"event_id": event["id"], "html_link": event.get("htmlLink")}


def _calendar_delete(args):
    _, calendar = services()
    calendar.events().delete(calendarId="primary", eventId=args["event_id"]).execute()
    return {"deleted": True}


# Register live handlers only when a credentials file is present. Until then,
# the existing simulation behavior remains unchanged.
if CLIENT_FILE.exists():
    handler("email.search")(_gmail_search)
    handler("email.send")(_gmail_send)
    handler("calendar.list")(_calendar_list)
    handler("calendar.find_free")(_calendar_free)
    handler("calendar.create_event")(_calendar_create)
    handler("calendar.delete_event")(_calendar_delete)


if __name__ == "__main__":
    if not CLIENT_FILE.exists():
        raise SystemExit(
            f"Place Google OAuth Desktop-app credentials at {CLIENT_FILE} "
            "or set GOOGLE_CLIENT_SECRET_FILE first."
        )
    services()
    print(f"Google OAuth ready. Token saved to {TOKEN_FILE}.")
