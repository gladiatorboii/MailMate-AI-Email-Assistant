"""Reads the text of one attachment. Files come from strangers, so this runs as its own short-lived process with a
time limit and none of the app's settings or keys. It takes the file on stdin and prints JSON: {"text"} or {"error"}."""
import io
import json
import sys
import zipfile

MAX_TEXT = 100_000
MAX_UNPACKED = 60_000_000  # a small zip can unpack to gigabytes
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class Problem(Exception):
    pass


def pdf(raw):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted and not reader.decrypt(""):
        raise Problem("This PDF is protected with a password.")
    parts, size = [], 0
    for n, page in enumerate(reader.pages, 1):
        text = (page.extract_text() or "").strip()
        if text:
            parts.append(f"[Page {n}]\n{text}")
            size += len(text)
        if size > MAX_TEXT:
            break
    if not parts:
        raise Problem("No text was found in this PDF. It is probably a scan or a picture, which cannot be read yet.")
    return "\n\n".join(parts)


def _office(raw):
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise Problem("This file is damaged, protected with a password, or not really an Office file.")
    if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
        raise Problem("This file is too large once unpacked.")
    return z


def docx(raw):
    from defusedxml.ElementTree import fromstring
    root = fromstring(_office(raw).read("word/document.xml"))
    lines = []
    for p in root.iter(W + "p"):
        lines.append("".join(t.text or "" if t.tag == W + "t" else "\t" if t.tag == W + "tab" else "\n"
                             for t in p.iter() if t.tag in (W + "t", W + "tab", W + "br")))
    return "\n".join(lines)


def xlsx(raw):
    _office(raw)
    from openpyxl import load_workbook
    parts, size = [], 0
    for ws in load_workbook(io.BytesIO(raw), read_only=True, data_only=True).worksheets:
        parts.append(f"[Sheet {ws.title}]")
        for row in ws.iter_rows(max_row=5000, max_col=60, values_only=True):
            if any(v is not None for v in row):
                line = " | ".join("" if v is None else str(v) for v in row).rstrip(" |")
                parts.append(line)
                size += len(line)
            if size > MAX_TEXT:
                break
    return "\n".join(parts) if size else ""


def txt(raw):
    for code in ("utf-8-sig", "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "cp1252"):
        try:
            return raw.decode(code)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


READERS = {"pdf": pdf, "docx": docx, "xlsx": xlsx, "txt": txt, "csv": txt}

if __name__ == "__main__":
    try:
        text = READERS[sys.argv[1]](sys.stdin.buffer.read()).replace("\0", "").strip()
        out = {"text": text[:MAX_TEXT], "cut": len(text) > MAX_TEXT} if text else {"error": "This file has no text in it."}
    except Problem as e:
        out = {"error": str(e)}
    except Exception:
        out = {"error": "This file could not be read. It may be damaged."}
    print(json.dumps(out))
