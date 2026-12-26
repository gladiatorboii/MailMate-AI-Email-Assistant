import os
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA = Path(os.getenv("DATA_DIR") or ROOT / "data")
DATA.mkdir(parents=True, exist_ok=True)
REPORTS = DATA / "reports"
REPORTS.mkdir(exist_ok=True)

PORT = int(os.getenv("PORT") or 8100)
BASE_URL = f"http://localhost:{PORT}"
MCP_URL = f"http://127.0.0.1:{PORT}/mcp"  # + /outlook/ or /gmail/

# Postgres. Empty = a local SQLite file, so the app still starts without any setup.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
# Redis holds attachment text for 30 minutes. Empty = attachments are listed but cannot be opened.
REDIS_URL = os.getenv("REDIS_URL", "").strip()
# Made-up employees and practice mailboxes, for the automated tests. Off in normal use.
SAMPLE_DATA = os.getenv("SAMPLE_DATA", "").strip().lower() == "yes"
CHAT_KEEP_DAYS = int(os.getenv("CHAT_KEEP_DAYS") or 90)

LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_BASE_URL = os.getenv("LLM_BASE_URL") or "https://api.groq.com/openai/v1"
LLM_MODEL = os.getenv("LLM_MODEL") or "openai/gpt-oss-120b"

# A super admin can also paste the Microsoft and Google ID and secret on the Connections page; those win over .env.
MS_CLIENT_ID = os.getenv("MS_CLIENT_ID", "").strip()
MS_CLIENT_SECRET = os.getenv("MS_CLIENT_SECRET", "").strip()
MS_TENANT = os.getenv("MS_TENANT") or "common"
MS_REDIRECT = f"{BASE_URL}/connect/outlook/callback"
MS_SCOPES = ["User.Read", "Mail.Read", "Mail.Send", "Calendars.ReadWrite"]
OUTLOOK_LIVE = bool(MS_CLIENT_ID and MS_CLIENT_SECRET)

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REDIRECT = f"{BASE_URL}/connect/gmail/callback"
GOOGLE_SCOPES = [f"https://www.googleapis.com/auth/{s}" for s in ("gmail.readonly", "gmail.send", "calendar.events")]
GMAIL_LIVE = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)

# Summaries send real email text to the AI provider, so this has to be switched on knowingly.
REAL_EMAIL_TO_AI = os.getenv("ALLOW_REAL_EMAIL_TO_AI", "").strip().lower() in ("yes", "true", "1")

# A * in the list allows every address. Addresses outside the named domains are then marked on the preview.
ALLOWED_DOMAINS = {
    d.strip().lower()
    for d in os.getenv("ALLOWED_RECIPIENT_DOMAINS", "").split(",")
    if d.strip()
}


def _secret_key() -> bytes:
    """One local key encrypts tokens and signs sessions. Production: a key vault."""
    path = DATA / "secret.key"
    if not path.exists():
        path.write_bytes(Fernet.generate_key())
    return path.read_bytes()


SECRET_KEY = _secret_key()
