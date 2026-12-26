"""Short-lived data in Redis: which attachment a reference means, and the text of an opened attachment.

Everything has an expiry, so it is removed even if the app crashes. Values are encrypted, because Redis
itself is not where secrets should be readable. Without Redis the app works, but attachments cannot be opened.
"""
import json
import secrets

import redis
from cryptography.fernet import Fernet, InvalidToken

from . import config

KEEP_SECONDS = 30 * 60
_fernet = Fernet(config.SECRET_KEY)
_client = redis.Redis.from_url(config.REDIS_URL, socket_timeout=3, socket_connect_timeout=2) if config.REDIS_URL else None


class Unavailable(RuntimeError):
    def __init__(self):
        super().__init__("Attachments cannot be opened right now, because temporary storage (Redis) is not running.")


def _run(fn):
    if not _client:
        raise Unavailable
    try:
        return fn(_client)
    except redis.RedisError as e:
        raise Unavailable from e


def _key(user_id, provider, kind, ref):
    return f"hrms:{user_id}:{provider}:{kind}:{ref}"


def new_ref() -> str:
    return "att_" + secrets.token_hex(6)


def put(user_id, provider, kind, ref, value):
    key = _key(user_id, provider, kind, ref)
    # The key is sealed inside too, so a value moved to another admin's key is refused.
    _run(lambda r: r.set(key, _fernet.encrypt(json.dumps([key, value]).encode()), ex=KEEP_SECONDS))


def get(user_id, provider, kind, ref):
    key = _key(user_id, provider, kind, ref)
    raw = _run(lambda r: r.get(key))
    if raw is None:
        return None
    try:
        sealed, value = json.loads(_fernet.decrypt(raw))
    except InvalidToken:
        return None
    return value if sealed == key else None


def clear(user_id, provider):
    """Removes everything kept for one mailbox, for example when it is disconnected."""
    def run(r):
        keys = list(r.scan_iter(f"hrms:{user_id}:{provider}:*"))
        if keys:
            r.delete(*keys)
    if _client:
        _run(run)
