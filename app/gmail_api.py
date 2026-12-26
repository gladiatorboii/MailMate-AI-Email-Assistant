"""What we ask Google for (Gmail and Google Calendar), using the admin's own token.
Emails are returned in the same shape as Outlook's, so the filter and the tools are shared."""
import base64
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import getaddresses
from urllib.parse import quote

import httpx

from . import connections, contacts
from .mail_filter import start_of

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
TIMEZONE = "Asia/Kolkata"


def _google(token, method, url, **kw):
    r = httpx.request(method, url, headers={"Authorization": f"Bearer {token}"}, timeout=30, **kw)
    if r.status_code >= 400:
        try:
            msg = r.json()["error"]["message"]
        except Exception:
            msg = f"HTTP {r.status_code}"
        raise RuntimeError(f"Google refused the request ({msg})")
    return r.json() if r.content else {}


def _token(conn):
    return connections.google_token(conn["user_id"])


def send_email(conn, to, subject, body, attachments):
    _send(conn, to, subject, body, attachments)


def reply(conn, message_id, to, subject, body):
    """Sends inside the same conversation: Gmail needs its thread id, other mail programs the two headers."""
    first = _google(_token(conn), "GET", f"{GMAIL}/messages/{message_id}",
                    params={"format": "metadata", "metadataHeaders": ["Message-ID", "References"]})
    h = _headers(first["payload"])
    ref = " ".join(h.get("message-id", "").split())
    past = " ".join(h.get("references", "").split())
    _send(conn, to, subject, body, [], {"In-Reply-To": ref, "References": f"{past} {ref}".strip()} if ref else {}, first["threadId"])


def _send(conn, to, subject, body, attachments, headers=None, thread=None):
    m = EmailMessage(policy=SMTP)
    m["From"], m["To"], m["Subject"] = conn["account"], ", ".join(to), " ".join(subject.split())
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body)
    for a in attachments:
        main, sub = a["content_type"].split("/", 1)
        m.add_attachment(base64.b64decode(a["base64"]), maintype=main, subtype=sub, filename=a["name"])
    _google(_token(conn), "POST", f"{GMAIL}/messages/send", json={
        "raw": base64.urlsafe_b64encode(m.as_bytes()).decode(), **({"threadId": thread} if thread else {})})


def create_event(conn, subject, start, end, attendees, body, video_link):
    event = {"summary": subject, "description": body, "attendees": [{"email": a} for a in attendees],
             "start": {"dateTime": start, "timeZone": TIMEZONE}, "end": {"dateTime": end, "timeZone": TIMEZONE}}
    if video_link:
        event["conferenceData"] = {"createRequest": {"requestId": uuid.uuid4().hex,
                                                     "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
    # sendUpdates=all: without it Google may not email the invite to everyone.
    made = _google(_token(conn), "POST", CALENDAR, json=event, params={"sendUpdates": "all", "conferenceDataVersion": "1"})
    return made.get("hangoutLink")


def _search(token, query, limit, **params):
    page = _google(token, "GET", f"{GMAIL}/messages", params={"q": query, "maxResults": str(limit)})
    with ThreadPoolExecutor(8) as pool:  # Gmail lists only ids, so each email is a separate request
        found = list(pool.map(lambda m: _google(token, "GET", f"{GMAIL}/messages/{m['id']}", params=params), page.get("messages", [])))
    return found, "nextPageToken" in page


def _headers(part):
    return {h["name"].lower(): h["value"] for h in part.get("headers", [])}


def _readable(value):
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _decode(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _files(part):
    """Real attachments. Pictures placed inside the text are marked inline and left out."""
    if part.get("filename") and "inline" not in _headers(part).get("content-disposition", "").lower():
        yield part
    for p in part.get("parts", []):
        yield from _files(p)


def _text(part):
    """The email's own text: plain if there is one, otherwise HTML. Attachments are left out."""
    if part.get("filename"):
        return None
    kind = part.get("mimeType", "")
    if kind in ("text/plain", "text/html") and part.get("body", {}).get("data"):
        raw = _decode(part["body"]["data"])
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
        return {"contentType": "html" if kind == "text/html" else "text", "content": text}
    found = [t for t in map(_text, part.get("parts", [])) if t]
    return next((t for t in found if t["contentType"] == "text" and t["content"].strip()), found[0] if found else None)


def _as_outlook(m):
    h, labels = _headers(m["payload"]), m.get("labelIds", [])
    name, address = (getaddresses([h.get("from", "")]) or [("", "")])[0]
    urgent = h.get("importance", "").lower() == "high" or h.get("x-priority", "").strip().startswith("1")
    return {"id": m["id"], "files": [{"key": p["partId"], "name": _readable(p["filename"]), "size": p.get("body", {}).get("size", 0)}
                                     for p in _files(m["payload"])],
            "subject": _readable(h.get("subject", "")), "from": {"emailAddress": {"name": _readable(name), "address": address}},
            "replyTo": [{"emailAddress": {"name": n, "address": a}} for n, a in getaddresses([h.get("reply-to", "")]) if a],
            "receivedDateTime": datetime.fromtimestamp(int(m["internalDate"]) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "isRead": "UNREAD" not in labels, "importance": "high" if urgent else "normal",
            "flag": {"flagStatus": "flagged" if "STARRED" in labels else "notFlagged"},
            "promotion": "CATEGORY_PROMOTIONS" in labels,
            "internetMessageHeaders": m["payload"].get("headers", []),
            "body": _text(m["payload"]) or {"contentType": "html", "content": m.get("snippet", "")}}


def inbox(conn, days, unread_only):
    query = f"in:inbox after:{int(start_of(days).timestamp())}" + (" is:unread" if unread_only else "")
    found, more = _search(_token(conn), query, 50, format="full")
    return sorted(map(_as_outlook, found), key=lambda m: m["receivedDateTime"], reverse=True), more


def unread(conn, days, known):
    """Like inbox, but only downloads emails we do not have yet, so checking every minute stays cheap."""
    token = _token(conn)
    page = _google(token, "GET", f"{GMAIL}/messages", params={
        "q": f"in:inbox is:unread after:{int(start_of(days).timestamp())}", "maxResults": "50"})
    ids = [m["id"] for m in page.get("messages", [])]
    with ThreadPoolExecutor(8) as pool:
        new = pool.map(lambda i: _as_outlook(_google(token, "GET", f"{GMAIL}/messages/{i}", params={"format": "full"})),
                       [i for i in ids if i not in known])
        have = {**known, **{m["id"]: m for m in new}}
    found = [have[i] for i in ids]
    for m in found:
        m["webLink"] = f"https://mail.google.com/mail/u/?authuser={quote(conn['account'])}#all/{m['id']}"
    return found, "nextPageToken" in page


def attachments(conn, m):
    return m["files"]


def download(conn, message_id, key):
    # Gmail's attachment ids change on every request, so the part is looked up again.
    token = _token(conn)
    m = _google(token, "GET", f"{GMAIL}/messages/{message_id}", params={"format": "full"})
    part = next((p for p in _files(m["payload"]) if p["partId"] == key), None)
    if not part:
        raise RuntimeError("This attachment was not found in the email any more.")
    body = part["body"]
    if "attachmentId" in body:
        body = _google(token, "GET", f"{GMAIL}/messages/{message_id}/attachments/{body['attachmentId']}")
    return _decode(body["data"])


def people(conn, name):
    token, words = _token(conn), " ".join(re.findall(r"\w+", name))
    if not words:
        return []

    def look(query):
        found, _ = _search(token, query, 50, format="metadata", metadataHeaders=["From", "To", "Cc"])
        heads = [_headers(m["payload"]) for m in found]
        return [(_readable(n), a) for h in heads for k in ("from", "to", "cc") if h.get(k) for n, a in getaddresses([h[k]])]

    exact = look(f"-in:spam -in:trash {{from:({words}) to:({words})}}")
    # Gmail search needs the right spelling. For a close spelling, compare with recent mail instead.
    return exact if contacts.match(name, exact) else look("-in:spam -in:trash newer_than:90d")


def events(conn, start, end):
    data = _google(_token(conn), "GET", CALENDAR, params={
        "timeMin": start + "+05:30", "timeMax": end + "+05:30", "singleEvents": "true", "orderBy": "startTime",
        "maxResults": "50", "timeZone": TIMEZONE})
    when = lambda t: t.get("dateTime", t.get("date"))
    return [{"subject": e.get("summary", "(no title)"), "start": when(e["start"]), "end": when(e["end"])}
            for e in data.get("items", []) if e.get("status") != "cancelled"]
