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
from dateutil import parser as date_parser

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
    # A previously-created Gmail-only token can remain valid while lacking
    # Calendar scopes. Google will then reject calendar calls with 403 errors.
    if creds and not creds.has_scopes(SCOPES):
        raise RuntimeError(
            "Your saved Google token does not include Calendar permissions. "
            f"Delete {TOKEN_FILE.name}, then run `python google_integration.py` "
            "again and approve the updated Gmail + Calendar permissions."
        )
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
    """Resolve an ISO date (or an unambiguous date string) in Orbit's timezone."""
    tz = ZoneInfo(TIMEZONE)
    try:
        d = date.fromisoformat(str(value).strip())
    except ValueError:
        d = date_parser.parse(str(value), dayfirst=True, fuzzy=True).date()
    start = datetime.combine(d, time.min, tzinfo=tz)
    return start, start + timedelta(days=1)


def _parse_start(value: str) -> datetime:
    """Accept ISO timestamps and common date/time strings; assume Orbit timezone."""
    if not value or not str(value).strip():
        raise ValueError("Calendar event start time is empty.")
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = date_parser.parse(str(value).strip(), dayfirst=True, fuzzy=True)
        except (ValueError, OverflowError) as exc:
            raise ValueError(
                "Could not understand the event start. Use YYYY-MM-DD HH:MM, "
                "for example 2026-12-22 15:30."
            ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(TIMEZONE))
    return parsed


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
    opening = datetime.combine(start.date(), time(9), tzinfo=tz)
    closing = datetime.combine(start.date(), time(18), tzinfo=tz)
    blocks = []
    for block in busy:
        bstart = datetime.fromisoformat(block["start"].replace("Z", "+00:00")).astimezone(tz)
        bend = datetime.fromisoformat(block["end"].replace("Z", "+00:00")).astimezone(tz)
        bstart, bend = max(bstart, opening), min(bend, closing)
        if bend > bstart:
            blocks.append((bstart, bend))
    blocks.sort(key=lambda item: item[0])
    merged = []
    for bstart, bend in blocks:
        if merged and bstart <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], bend))
        else:
            merged.append((bstart, bend))
    slots, cursor = [], opening
    for bstart, bend in merged:
        if bstart - cursor >= timedelta(minutes=15):
            slots.append({"start": cursor.isoformat(), "end": bstart.isoformat(),
                          "label": f"{cursor:%H:%M}-{bstart:%H:%M}"})
        cursor = max(cursor, bend)
    if closing - cursor >= timedelta(minutes=15):
        slots.append({"start": cursor.isoformat(), "end": closing.isoformat(),
                      "label": f"{cursor:%H:%M}-{closing:%H:%M}"})
    return {"free_slots": slots, "timezone": TIMEZONE, "working_hours": "09:00-18:00"}


def _calendar_create(args):
    _, calendar = services()
    start = _parse_start(args["start"])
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
