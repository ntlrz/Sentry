import os
import json
import requests
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv

load_dotenv()

ZOHO_CLIENT_ID = os.getenv("ZOHO_CLIENT_ID")
ZOHO_CLIENT_SECRET = os.getenv("ZOHO_CLIENT_SECRET")
ZOHO_REFRESH_TOKEN = os.getenv("ZOHO_REFRESH_TOKEN")
ZOHO_CALENDAR_UID = os.getenv("ZOHO_CALENDAR_UID")
ZOHO_TOKEN_SAFETY_MARGIN_SECONDS = 120  # refresh a couple minutes early rather than cutting it at the exact edge

_zoho_access_token = None
_zoho_token_expires_at = None

def get_zoho_access_token():
    global _zoho_access_token, _zoho_token_expires_at
    now = datetime.now(timezone.utc)
    if _zoho_access_token is not None and _zoho_token_expires_at is not None and now < _zoho_token_expires_at:
        return _zoho_access_token

    resp = requests.post(
        "https://accounts.zoho.com/oauth/v2/token",
        data={
            "refresh_token": ZOHO_REFRESH_TOKEN,
            "client_id": ZOHO_CLIENT_ID,
            "client_secret": ZOHO_CLIENT_SECRET,
            "grant_type": "refresh_token",
        },
    )
    data = resp.json()
    if "access_token" not in data:
        print("Zoho token exchange failed — raw response:", json.dumps(data, indent=2))

    _zoho_access_token = data["access_token"]
    _zoho_token_expires_at = now + timedelta(seconds=data["expires_in"] - ZOHO_TOKEN_SAFETY_MARGIN_SECONDS)
    return _zoho_access_token

def get_upcoming_zoho_events():
    token = get_zoho_access_token()
    now = datetime.utcnow()
    later = now + timedelta(days=30)
    range_param = json.dumps({
        "start": now.strftime("%Y%m%dT%H%M%S") + "Z",
        "end": later.strftime("%Y%m%dT%H%M%S") + "Z",
    })
    resp = requests.get(
        f"https://calendar.zoho.com/api/v1/calendars/{ZOHO_CALENDAR_UID}/events",
        headers={"Authorization": f"Zoho-oauthtoken {token}"},
        params={"range": range_param},
    )
    data = resp.json()
    if "events" not in data:
        print("Unexpected Zoho response shape — no 'events' key:", json.dumps(data, indent=2))
    raw_events = data.get("events", [])
    return [e for e in raw_events if "title" in e]

def normalize_event(raw_event):
    dt = raw_event["dateandtime"]
    start = datetime.strptime(dt["start"], "%Y%m%dT%H%M%S%z")
    end = datetime.strptime(dt["end"], "%Y%m%dT%H%M%S%z")
    return {
        "uid": raw_event["uid"],
        "title": raw_event["title"],
        "start": start,
        "end": end,
        "last_modified_time": raw_event["lastmodifiedtime"],
    }
