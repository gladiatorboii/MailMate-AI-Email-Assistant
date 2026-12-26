"""Decides which emails are worth summarising. Plain rules, so it costs no AI tokens.

Spam never reaches this code: only the Inbox is read, and Outlook and Gmail keep spam elsewhere.
Skipped emails are always listed to the admin, so a wrong guess is never hidden.
"""
import re
from datetime import datetime, timedelta, timezone
from html import unescape

INDIA = timezone(timedelta(hours=5, minutes=30))

NO_REPLY = re.compile(r"^(no-?reply|do-?not-?reply|newsletter|marketing|promo(tion)?s?|offers?|deals?)\b", re.I)


def start_of(days) -> datetime:
    """Midnight in India: 1 is today, 2 is yesterday and today."""
    return datetime.now(INDIA).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)


def india_time(received) -> str:
    """Outlook and Gmail give UTC, where a late evening email in India can have the wrong date."""
    return datetime.fromisoformat(received).astimezone(INDIA).strftime("%Y-%m-%d %H:%M")


def plain_text(body, limit=1000):
    text = body.get("content") or ""
    if (body.get("contentType") or "").lower() == "html":
        text = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", text)
        text = unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] + (" [cut]" if len(text) > limit else "")


def skip_reason(msg, own_domain):
    """Returns why an email is skipped, or None to keep it. When unsure, keep it."""
    sender = ((msg.get("from") or {}).get("emailAddress") or {}).get("address", "").lower()
    name, _, domain = sender.partition("@")
    if msg.get("importance") == "high" or (msg.get("flag") or {}).get("flagStatus") == "flagged":
        return None
    if own_domain and domain == own_domain:
        return None
    headers = {h["name"].lower(): h["value"].lower() for h in msg.get("internetMessageHeaders") or []}
    if msg.get("promotion"):
        return "In Gmail's Promotions tab"
    if "list-unsubscribe" in headers:
        return "Newsletter or promotion (has an unsubscribe link)"
    if headers.get("precedence", "").strip() in ("bulk", "list", "junk"):
        return "Bulk email"
    if msg.get("inferenceClassification") == "other" and NO_REPLY.match(name):
        return "Automatic sender, marked 'Other' by Outlook"
    return None
