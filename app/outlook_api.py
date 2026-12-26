"""What we ask Microsoft for (Microsoft Graph), using the admin's own token."""
from datetime import timezone
from urllib.parse import quote

import httpx

from . import connections
from .mail_filter import start_of

GRAPH = "https://graph.microsoft.com/v1.0"
TIMEZONE = "India Standard Time"


def _graph(conn, method, path, raw=False, **kw):
    headers = {"Authorization": f"Bearer {connections.graph_token(conn['user_id'])}", **kw.pop("headers", {})}
    r = httpx.request(method, GRAPH + path, headers=headers, timeout=30, **kw)
    if r.status_code >= 400:
        try:
            err = r.json()["error"]
            msg = f"{err.get('code')}: {err.get('message')}"
        except Exception:
            msg = f"HTTP {r.status_code}"
        raise RuntimeError(f"Outlook refused the request ({msg})")
    return r.content if raw else r.json() if r.content else {}


def send_email(conn, to, subject, body, attachments):
    _graph(conn, "POST", "/me/sendMail", json={"message": {
        "subject": subject, "body": {"contentType": "Text", "content": body},
        "toRecipients": [{"emailAddress": {"address": a}} for a in to],
        "attachments": [{"@odata.type": "#microsoft.graph.fileAttachment", "name": a["name"],
                         "contentType": a["content_type"], "contentBytes": a["base64"]} for a in attachments],
    }})


def reply(conn, message_id, to, subject, body):
    """Outlook itself adds the recipient (Reply-To, else the sender) and "RE:", and keeps it in the conversation."""
    _graph(conn, "POST", f"/me/messages/{quote(message_id, safe='')}/reply", json={
        "message": {"body": {"contentType": "Text", "content": body}}})


def create_event(conn, subject, start, end, attendees, body, video_link):
    event = {"subject": subject, "body": {"contentType": "text", "content": body},
             "start": {"dateTime": start, "timeZone": TIMEZONE}, "end": {"dateTime": end, "timeZone": TIMEZONE},
             "attendees": [{"emailAddress": {"address": a}, "type": "required"} for a in attendees]}
    if video_link and not conn["personal"]:  # Teams for work needs a company account
        event |= {"isOnlineMeeting": True, "onlineMeetingProvider": "teamsForBusiness"}
    made = _graph(conn, "POST", "/me/events", json=event)
    return (made.get("onlineMeeting") or {}).get("joinUrl")


def inbox(conn, days, unread_only):
    since = start_of(days).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = _graph(conn, "GET", "/me/mailFolders/inbox/messages", params={
        "$filter": f"receivedDateTime ge {since}" + (" and isRead eq false" if unread_only else ""),
        "$orderby": "receivedDateTime desc", "$top": "50",
        "$select": "id,hasAttachments,subject,from,receivedDateTime,isRead,importance,flag,inferenceClassification,internetMessageHeaders,body,replyTo,webLink",
    }, headers={"Prefer": 'outlook.body-content-type="text"'})
    return data["value"], "@odata.nextLink" in data


def unread(conn, days, known):
    return inbox(conn, days, True)


def attachments(conn, m):
    if not m.get("hasAttachments"):
        return []
    data = _graph(conn, "GET", f"/me/messages/{quote(m['id'], safe='')}/attachments", params={"$select": "id,name,size,isInline"})
    return [{"key": a["id"], "name": a.get("name") or "file", "size": a.get("size") or 0} for a in data["value"]
            if not a.get("isInline") and a.get("@odata.type", "").endswith("fileAttachment")]


def download(conn, message_id, key):
    return _graph(conn, "GET", f"/me/messages/{quote(message_id, safe='')}/attachments/{quote(key, safe='')}/$value", raw=True)


def people(conn, name):
    page = {"$top": "200"}
    received = _graph(conn, "GET", "/me/mailFolders/inbox/messages",
                      params={**page, "$select": "from", "$orderby": "receivedDateTime desc"})["value"]
    sent = _graph(conn, "GET", "/me/mailFolders/sentitems/messages",
                  params={**page, "$select": "toRecipients", "$orderby": "sentDateTime desc"})["value"]
    found = [r for m in sent for r in m.get("toRecipients") or []] + [m["from"] for m in received if m.get("from")]
    return [(p["emailAddress"].get("name") or "", p["emailAddress"].get("address") or "") for p in found]


def events(conn, start, end):
    # Without an offset Graph would read these as UTC.
    params = {"startDateTime": start + "+05:30", "endDateTime": end + "+05:30",
              "$select": "subject,start,end", "$orderby": "start/dateTime", "$top": "50"}
    data = _graph(conn, "GET", "/me/calendarView", params=params, headers={"Prefer": f'outlook.timezone="{TIMEZONE}"'})
    return [{"subject": e["subject"], "start": e["start"]["dateTime"], "end": e["end"]["dateTime"]} for e in data["value"]]
