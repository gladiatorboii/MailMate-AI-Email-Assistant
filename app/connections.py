"""Each admin's own mailbox connections: Microsoft and Google sign-in, encrypted tokens, disconnect."""
import json
import logging
import re
import secrets
import time
from urllib.parse import urlencode

import httpx
import msal
from cryptography.fernet import Fernet, InvalidToken
from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import config, store, temp

_fernet = Fernet(config.SECRET_KEY)
_mcp_pass = URLSafeTimedSerializer(config.SECRET_KEY, salt="mail-mcp")
_flows: dict[str, tuple[tuple[str, str], float, dict]] = {}  # state -> ((user, provider), started, msal flow)
LABELS = {"outlook": "Outlook", "gmail": "Gmail"}
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE = "https://oauth2.googleapis.com/revoke"
PERSONAL_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"  # Microsoft's fixed id for personal accounts


class NotConnected(Exception):
    pass


class MissingPermission(RuntimeError):
    pass


# ---- the Microsoft and Google apps (client ID and secret) that the Connect buttons use ----
APPS = {  # provider: (name in app_settings, names in config)
    "outlook": ("microsoft_app", ("MS_CLIENT_ID", "MS_CLIENT_SECRET", "OUTLOOK_LIVE")),
    "gmail": ("google_app", ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GMAIL_LIVE")),
}
GUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


class BadApp(ValueError):
    pass


def _keys(provider):
    client_id, client_secret, _ = APPS[provider][1]
    return getattr(config, client_id), getattr(config, client_secret)


FROM_ENV = {p: _keys(p) for p in APPS}


def _use_app(provider, client_id, client_secret):
    for name, value in zip(APPS[provider][1], (client_id, client_secret, bool(client_id and client_secret))):
        setattr(config, name, value)


def _saved(provider):
    with store.db() as con:
        return con.execute("SELECT value FROM app_settings WHERE name=?", (APPS[provider][0],)).fetchone()


def load_apps():
    """At start: what was pasted on the page wins over .env."""
    for p in APPS:
        row = _saved(p)
        try:
            if row:
                _use_app(p, *json.loads(_fernet.decrypt(bytes(row["value"]))))
        except InvalidToken:
            logging.error("The saved %s keys cannot be read, because data/secret.key was changed. Paste them again.", LABELS[p])


def app_info(provider) -> dict:
    """For the setup form. The secret is sent only by app_secret, when a super admin asks to see it."""
    return {"client_id": _keys(provider)[0], "has_secret": bool(_keys(provider)[1]), "saved": bool(_saved(provider)),
            "redirect": config.GOOGLE_REDIRECT if provider == "gmail" else config.MS_REDIRECT}


def app_secret(provider) -> str:
    return _keys(provider)[1]


def _forget_signins(provider):
    # Sign-ins belong to the app they were made with, so another app cannot use them.
    with store.db() as con:
        users = [r["user_id"] for r in con.execute("SELECT user_id FROM mailboxes WHERE provider=?", (provider,)).fetchall()]
    for user_id in users:
        disconnect(user_id, provider)


def _check_google(client_id, client_secret):
    if not re.fullmatch(r"[\w-]{5,150}\.apps\.googleusercontent\.com", client_id, re.A):
        raise BadApp("This is not a Google Client ID. It ends with .apps.googleusercontent.com")
    # A made-up code: Google names a wrong ID or secret before it looks at the code.
    answer = _ask_google(client_id=client_id, client_secret=client_secret, grant_type="authorization_code",
                         code="check", redirect_uri=config.GOOGLE_REDIRECT)
    if answer.get("error") in ("invalid_client", "unauthorized_client"):
        raise BadApp("Google does not accept this Client ID and secret together. Copy both again from the same client.")


def _check_microsoft(client_id, client_secret):
    if not GUID.fullmatch(client_id):
        raise BadApp("This is not a Microsoft Client ID. Copy 'Application (client) ID' from the app's Overview page.")
    if GUID.fullmatch(client_secret):
        raise BadApp("This looks like the Secret ID. Paste the secret's Value instead.")
    # A made-up code again. It must look like a personal-account code, or Microsoft does not check the keys at all.
    answer = httpx.post(f"https://login.microsoftonline.com/{config.MS_TENANT}/oauth2/v2.0/token", timeout=30, data={
        "client_id": client_id, "client_secret": client_secret, "grant_type": "authorization_code", "scope": "User.Read",
        "code": f"M.C5_BAY.2.U.{PERSONAL_TENANT}", "redirect_uri": config.MS_REDIRECT}).json()
    if answer.get("error") == "invalid_client":
        raise BadApp("Microsoft does not accept this Client secret for this Client ID. Copy the secret's Value again, or make a new secret.")
    if answer.get("error") == "unauthorized_client" and config.MS_TENANT in ("common", "consumers"):
        raise BadApp("Microsoft does not know this Client ID for personal accounts. Check the ID, and that the app's supported "
                     "account types include personal Microsoft accounts.")


def save_app(provider, client_id: str, client_secret: str):
    client_id, client_secret = client_id.strip(), client_secret.strip() or _keys(provider)[1]  # empty = keep the saved one
    if not re.fullmatch(r"[!-~]{10,200}", client_secret):
        raise BadApp("Paste the whole Client secret, without spaces.")
    try:
        (_check_google if provider == "gmail" else _check_microsoft)(client_id, client_secret)
    except BadApp:
        raise
    except (httpx.HTTPError, RuntimeError, ValueError):
        raise BadApp(f"{'Google' if provider == 'gmail' else 'Microsoft'} could not be reached to check these. Nothing was saved. Try again.")
    if client_id != _keys(provider)[0]:
        _forget_signins(provider)
    value = _fernet.encrypt(json.dumps([client_id, client_secret]).encode())
    with store.db() as con:
        con.execute("INSERT INTO app_settings VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (APPS[provider][0], value))
    _use_app(provider, client_id, client_secret)


def remove_app(provider):
    """Back to .env, or to not set up when .env has none."""
    if FROM_ENV[provider][0] != _keys(provider)[0]:
        _forget_signins(provider)
    with store.db() as con:
        con.execute("DELETE FROM app_settings WHERE name=?", (APPS[provider][0],))
    _use_app(provider, *FROM_ENV[provider])


def is_live(provider):
    return getattr(config, APPS[provider][1][2])


def get(user_id, provider="outlook"):
    with store.db() as con:
        row = con.execute("SELECT * FROM mailboxes WHERE user_id=? AND provider=?", (user_id, provider)).fetchone()
    if row and row["mode"] == "demo" and not config.SAMPLE_DATA:
        return None
    # A simulated connection must not survive into live mode, or the other way round.
    if row and row["mode"] != ("live" if is_live(provider) else "demo"):
        return None
    return dict(row) if row else None


def connected(user_id) -> dict:
    """This admin's mailboxes: {"outlook": {...}, "gmail": {...}}, only the connected ones."""
    found = {p: get(user_id, p) for p in LABELS}
    return {p: c for p, c in found.items() if c}


def _save(user_id, provider, mode, account, personal, cache=None):
    blob = _fernet.encrypt(cache.encode()) if cache else None
    with store.db() as con:
        con.execute("INSERT INTO mailboxes VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id,provider) DO UPDATE SET mode=excluded.mode, "
                    "account=excluded.account, personal=excluded.personal, token_cache=excluded.token_cache, connected_at=excluded.connected_at",
                    (user_id, provider, mode, account, int(personal), blob, store.now()))
    keep_only(user_id, provider)


def keep_only(user_id, provider):
    """One mailbox at a time: a finished sign-in replaces the other mailbox. A failed one changes nothing."""
    for other in LABELS:
        if other != provider and get(user_id, other):
            disconnect(user_id, other)


def _update_token(user_id, provider, cache):
    with store.db() as con:  # UPDATE, so a disconnect made meanwhile stays disconnected
        con.execute("UPDATE mailboxes SET token_cache=? WHERE user_id=? AND provider=?",
                    (_fernet.encrypt(cache.encode()), user_id, provider))


def connect_demo(user_id, provider):
    domain = "demo-gmail.example" if provider == "gmail" else "demo-company.example"
    _save(user_id, provider, "demo", f"{user_id}@{domain}", False)


def disconnect(user_id, provider):
    old = get(user_id, provider)
    with store.db() as con:
        con.execute("DELETE FROM mailboxes WHERE user_id=? AND provider=?", (user_id, provider))
        con.execute("DELETE FROM mail_notes WHERE user_id=? AND provider=?", (user_id, provider))
    try:
        temp.clear(user_id, provider)
    except temp.Unavailable:
        logging.warning("Redis did not answer; temporary attachment text will expire by itself.")
    if provider == "gmail" and old and old["token_cache"]:
        try:  # also tell Google to cancel our access. Our copy is already gone either way.
            httpx.post(GOOGLE_REVOKE, data={"token": json.loads(_fernet.decrypt(old["token_cache"]))["refresh_token"]}, timeout=10)
        except Exception as e:
            logging.warning("Google access was not cancelled: %s", type(e).__name__)


def _app(cache=None):
    return msal.ConfidentialClientApplication(
        config.MS_CLIENT_ID, client_credential=config.MS_CLIENT_SECRET,
        authority=f"https://login.microsoftonline.com/{config.MS_TENANT}", token_cache=cache)


def start_login(user_id, provider) -> str:
    for key in [k for k, v in _flows.items() if time.time() - v[1] > 600]:
        _flows.pop(key, None)
    if provider == "gmail":
        state = secrets.token_urlsafe(32)
        _flows[state] = ((user_id, provider), time.time(), {})
        return GOOGLE_AUTH + "?" + urlencode({
            "client_id": config.GOOGLE_CLIENT_ID, "redirect_uri": config.GOOGLE_REDIRECT, "response_type": "code",
            "scope": " ".join(config.GOOGLE_SCOPES), "state": state,
            "access_type": "offline", "prompt": "consent select_account"})  # both are needed to get a lasting sign-in
    flow = _app().initiate_auth_code_flow(config.MS_SCOPES, redirect_uri=config.MS_REDIRECT, prompt="select_account")
    if "auth_uri" not in flow:
        raise RuntimeError(flow.get("error_description", "Could not start Microsoft sign-in"))
    _flows[flow["state"]] = ((user_id, provider), time.time(), flow)
    return flow["auth_uri"]


def finish_login(user_id, provider, query: dict):
    owner, started, flow = _flows.pop(query.get("state", ""), (None, 0, None))
    if owner != (user_id, provider) or time.time() - started > 600:
        raise RuntimeError("This sign-in link has expired or belongs to another login. Please connect again.")
    if provider == "gmail":
        return _finish_google(user_id, query)
    cache = msal.SerializableTokenCache()
    result = _app(cache).acquire_token_by_auth_code_flow(flow, query)
    if "access_token" not in result:
        raise RuntimeError(result.get("error_description") or result.get("error") or "Microsoft sign-in failed")
    claims = result.get("id_token_claims", {})
    account = claims.get("preferred_username") or claims.get("email") or "Outlook account"
    _save(user_id, "outlook", "live", account, claims.get("tid") == PERSONAL_TENANT, cache.serialize())


def graph_token(user_id) -> str:
    row = get(user_id)
    if not row or not row["token_cache"]:
        raise NotConnected("Outlook is not connected for this login.")
    cache = msal.SerializableTokenCache()
    cache.deserialize(_fernet.decrypt(row["token_cache"]).decode())
    app = _app(cache)
    accounts = app.get_accounts()
    result = app.acquire_token_silent(config.MS_SCOPES, account=accounts[0]) if accounts else None
    if not result or "access_token" not in result:
        raise NotConnected("The Outlook sign-in has expired. Please connect Outlook again.")
    if cache.has_state_changed:
        _update_token(user_id, "outlook", cache.serialize())
    return result["access_token"]


def _ask_google(**data):
    r = httpx.post(GOOGLE_TOKEN, timeout=30, data={
        "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET, **data})
    try:
        return r.json()
    except ValueError:
        raise RuntimeError(f"Google did not answer properly (HTTP {r.status_code}). Try again.")


def _finish_google(user_id, query):
    if "code" not in query:
        raise RuntimeError(query.get("error") or "Google sign-in failed")
    t = _ask_google(grant_type="authorization_code", code=query["code"], redirect_uri=config.GOOGLE_REDIRECT)
    if not t.get("access_token") or not t.get("refresh_token"):
        raise RuntimeError(t.get("error_description") or t.get("error") or "Google sign-in failed")
    # Google lets people untick permissions one by one.
    if set(config.GOOGLE_SCOPES) - set(t.get("scope", "").split()):
        raise MissingPermission("Google was connected without all permissions.")
    r = httpx.get("https://gmail.googleapis.com/gmail/v1/users/me/profile",
                  headers={"Authorization": f"Bearer {t['access_token']}"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"Gmail could not be opened (HTTP {r.status_code}). Is the Gmail API switched on? {r.text[:300]}")
    account = r.json()["emailAddress"]
    personal = account.lower().rpartition("@")[2] in ("gmail.com", "googlemail.com")
    _save(user_id, "gmail", "live", account, personal, json.dumps(
        {"refresh_token": t["refresh_token"], "access_token": t["access_token"], "until": time.time() + t.get("expires_in", 0)}))


def google_token(user_id) -> str:
    row = get(user_id, "gmail")
    if not row or not row["token_cache"]:
        raise NotConnected("Gmail is not connected for this login.")
    saved = json.loads(_fernet.decrypt(row["token_cache"]))
    if saved["until"] - 60 > time.time():
        return saved["access_token"]
    t = _ask_google(grant_type="refresh_token", refresh_token=saved["refresh_token"])
    if t.get("error") == "invalid_grant":
        raise NotConnected("The Gmail sign-in has expired. Please connect Gmail again.")
    if "access_token" not in t:
        raise RuntimeError(f"Google did not renew the sign-in ({t.get('error', 'no reason given')}). Try again.")
    saved |= {"access_token": t["access_token"], "until": time.time() + t.get("expires_in", 0)}
    _update_token(user_id, "gmail", json.dumps(saved))
    return t["access_token"]


def mcp_pass(user_id, provider, confirmed_action=None) -> str:
    """A 60-second pass naming whose mailbox to use. The Microsoft or Google token never reaches the AI or the MCP client."""
    return _mcp_pass.dumps({"user": user_id, "provider": provider, "action": confirmed_action})


def read_mcp_pass(token) -> dict:
    try:
        return _mcp_pass.loads(token, max_age=60)
    except BadSignature:
        raise NotConnected("Invalid or expired connection pass.")
