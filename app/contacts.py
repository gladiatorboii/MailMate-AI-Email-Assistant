"""Finds a person's email address from people the admin has already exchanged mail with."""
import re
from difflib import SequenceMatcher


def _words(text):
    return [w for w in re.split(r"[^\w]+", text.lower()) if w]


def match(query, people, limit=5):
    """people: (name, address) pairs, newest first. Exact name parts win; close spellings are a fallback."""
    wanted = _words(query)
    if not wanted:
        return []
    exact, close, seen = [], [], set()
    for name, address in people:
        if not address or address.lower() in seen:
            continue
        seen.add(address.lower())
        have = _words(name) + _words(address.split("@")[0])
        person = {"name": name, "email": address}
        if all(w in have for w in wanted):
            exact.append({**person, "spelling": "same"})
        elif all(any(SequenceMatcher(None, w, h).ratio() >= .85 for h in have) for w in wanted):
            close.append({**person, "spelling": "similar"})
    return (exact or close)[:limit]
