"""Opening an email attachment: limits, a safe text reader, and temporary storage."""
import json
import os
import subprocess
import sys
from pathlib import Path

from . import temp

READABLE = ("pdf", "docx", "xlsx", "txt", "csv")
MAX_BYTES = 10_000_000
PART = 8000  # characters given to the AI at a time, about 2,000 tokens
SECONDS = 25


def kind_of(name):
    kind = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return kind if kind in READABLE else None


def listed(user_id, provider, message_id, found):
    """What the AI is told about an email's attachments. The real ids stay in Redis; the AI gets a short reference."""
    out = []
    for a in found[:10]:
        item = {"name": a["name"][:150], "size_kb": max(1, round(a["size"] / 1024))}
        if not kind_of(a["name"]):
            item["cannot_open"] = "file type not supported"
        elif a["size"] > MAX_BYTES:
            item["cannot_open"] = "larger than 10 MB"
        else:
            ref = temp.new_ref()
            try:
                temp.put(user_id, provider, "ref", ref, {**a, "message_id": message_id})
                item["attachment_id"] = ref
            except temp.Unavailable:
                item["cannot_open"] = "temporary storage (Redis) is not running"
        out.append(item)
    return out


def _extract(raw, kind):
    keep = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "TEMP", "TMP") if k in os.environ}
    try:
        p = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("extract.py")), kind], input=raw,
                           capture_output=True, timeout=SECONDS, env=keep,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return json.loads(p.stdout)
    except subprocess.TimeoutExpired:
        return {"error": "This file took too long to read, so it was stopped."}
    except json.JSONDecodeError:
        return {"error": "This file could not be read."}


def read(user_id, provider, ref, part, download):
    """download(message_id, key) fetches the file. Only its text is kept, for 30 minutes; the file itself is not."""
    known = temp.get(user_id, provider, "ref", ref)
    if not known:
        raise RuntimeError("This attachment is no longer available here. Read the emails again to open it.")
    text = temp.get(user_id, provider, "text", ref)
    if not text:
        raw = download(known["message_id"], known["key"])
        if len(raw) > MAX_BYTES:
            raise RuntimeError("This attachment is larger than 10 MB.")
        text = _extract(raw, kind_of(known["name"]))
        if "error" in text:
            raise RuntimeError(f"{known['name']}: {text['error']}")
        temp.put(user_id, provider, "text", ref, text)
    parts = -(-len(text["text"]) // PART)
    part = max(1, min(part, parts))
    return {"name": known["name"], "part": part, "parts": parts, "text": text["text"][(part - 1) * PART:part * PART],
            "rest_of_file_left_out": text["cut"]}
