"""Eruna's own MCP servers for mail and calendar: one for Outlook, one for Gmail, with the same tools.

Each server handles every admin: the signed pass on each request decides whose mailbox is used.
Tools that send something also need a pass made by a Confirm click.
"""
import functools
import json
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import attachments, connections, contacts, demo_mail, gmail_api, outlook_api, store
from .mail_filter import plain_text, skip_reason

READ = ToolAnnotations(read_only_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)


def build(provider, api):
    label = connections.LABELS[provider]
    mcp = MCPServer(f"eruna-{provider}", instructions="Send email and manage the calendar of the connected admin.",
                    log_level="WARNING")

    def tool(kind):
        """Registers a tool. MCP hides the text of any error except ToolError, so errors we wrote ourselves are passed on."""
        def add(fn):
            @functools.wraps(fn)
            def run(*args, **kw):
                try:
                    return fn(*args, **kw)
                except (RuntimeError, PermissionError, connections.NotConnected) as e:
                    raise ToolError(str(e)) from e
            return mcp.tool(annotations=kind)(run)
        return add

    def who(ctx: Context, write=False) -> dict:
        auth = (ctx.headers or {}).get("authorization", "")
        claims = connections.read_mcp_pass(auth.removeprefix("Bearer "))
        if claims.get("provider") != provider:
            raise PermissionError("This pass is for another mailbox.")
        if write:
            action = store.get_action(claims.get("action") or "", claims["user"])
            if not action or action["status"] != "sending" or action["args"].get("account", "outlook") != provider:
                raise PermissionError("The admin has not confirmed this action.")
        conn = connections.get(claims["user"], provider)
        if not conn:
            raise connections.NotConnected(f"{label} is not connected for this login.")
        return conn

    def simulate(conn, kind, payload):
        with store.db() as con:
            con.execute("INSERT INTO demo_outbox VALUES(?,?,?,?,?)", (
                store.new_id("demo"), conn["user_id"], kind, json.dumps({**payload, "provider": provider}), store.now()))

    @tool(WRITE)
    def send_email(ctx: Context, to: list[str], subject: str, body: str,
                   attachments: list[dict[str, str]] | None = None, reply_to: str = "") -> dict[str, Any]:
        """Send an email from the admin's own mailbox."""
        conn = who(ctx, write=True)
        if conn["mode"] == "demo":
            simulate(conn, "email", {"to": to, "subject": subject, "body": body,
                                     "attachments": [a["name"] for a in attachments or []], **({"reply_to": reply_to} if reply_to else {})})
            return {"status": "simulated", "message": "Demo mode: saved to the simulated outbox, no real email sent."}
        if reply_to:
            api.reply(conn, reply_to, to, subject, body)
        else:
            api.send_email(conn, to, subject, body, attachments or [])
        return {"status": "accepted", "message": f"{label} accepted the email from {conn['account']}."}

    @tool(WRITE)
    def create_event(ctx: Context, subject: str, start: str, end: str, attendees: list[str],
                     body: str = "", video_link: bool = True) -> dict[str, Any]:
        """Create a calendar event and invite people. Times are India time, like 2026-01-31T16:00:00."""
        conn = who(ctx, write=True)
        if conn["mode"] == "demo":
            simulate(conn, "event", {"subject": subject, "start": start, "end": end, "attendees": attendees, "body": body})
            return {"status": "simulated", "message": "Demo mode: saved to the simulated calendar, no real invite sent."}
        link = api.create_event(conn, subject, start, end, attendees, body, video_link)
        return {"status": "created", "video_link": link,
                "message": "Event created" + (" with a video link." if link else ", without a video link.")}

    @tool(READ)
    def read_emails(ctx: Context, days: int = 1, unread_only: bool = False, include_promotions: bool = False,
                    max_emails: int = 10) -> dict[str, Any]:
        """Read the newest emails in the admin's own Inbox, to summarise them. Spam is never included, and
        newsletters and promotions are left out unless include_promotions is true. days counts calendar days in India:
        1 is only today, 2 is yesterday and today, 7 is this day and the six before it."""
        conn = who(ctx)
        days, max_emails = max(1, min(days, 14)), max(1, min(max_emails, 10))
        found, more = (demo_mail.messages(unread_only), False) if conn["mode"] == "demo" else api.inbox(conn, days, unread_only)
        # Everyone shares outlook.com or gmail.com, so there the same domain proves nothing.
        own_domain = "" if conn["personal"] else conn["account"].lower().rpartition("@")[2]
        source = demo_mail if conn["mode"] == "demo" else api
        keep, skipped, over = [], [], 0
        for m in found:
            sender = (m.get("from") or {}).get("emailAddress") or {}
            row = {"from": f"{sender.get('name', '')} <{sender.get('address', '')}>", "subject": m.get("subject") or "(no subject)",
                   "received": m["receivedDateTime"]}
            reason = None if include_promotions else skip_reason(m, own_domain)
            if reason:
                skipped.append({**row, "reason": reason})
            elif len(keep) == max_emails:
                over += 1
            else:
                files = attachments.listed(conn["user_id"], provider, m.get("id"), source.attachments(conn, m))
                keep.append({**row, **({"attachments": files} if files else {}), "unread": not m.get("isRead"),
                             "sender_marked_urgent": m.get("importance") == "high",
                             "text": plain_text(m.get("body") or {})})
        return {"emails": keep, "over_limit": over, "more_in_inbox": more, "skipped": skipped}

    @tool(READ)
    def read_attachment(ctx: Context, attachment_id: str, part: int = 1) -> dict[str, Any]:
        """Read the text of one email attachment, using its attachment_id from read_emails. Long files come in parts."""
        conn = who(ctx)
        source = demo_mail if conn["mode"] == "demo" else api
        return attachments.read(conn["user_id"], provider, attachment_id, part, lambda m, key: source.download(conn, m, key))

    @tool(READ)
    def find_contact(ctx: Context, name: str) -> dict[str, Any]:
        """Find a person's email address by name, from people the admin recently exchanged email with."""
        conn = who(ctx)
        if conn["mode"] == "demo":
            people = [(m["from"]["emailAddress"]["name"], m["from"]["emailAddress"]["address"]) for m in demo_mail.messages()]
        else:
            people = api.people(conn, name)
        return {"matches": contacts.match(name, people)}

    @tool(READ)
    def list_events(ctx: Context, start: str, end: str) -> dict[str, Any]:
        """List the admin's own calendar events between two India times, like 2026-01-31T00:00:00."""
        conn = who(ctx)
        if conn["mode"] == "live":
            return {"events": api.events(conn, start, end)}
        with store.db() as con:
            rows = con.execute("SELECT payload FROM demo_outbox WHERE user_id=? AND kind='event'", (conn["user_id"],)).fetchall()
        events = [json.loads(r["payload"]) for r in rows]
        return {"events": [{k: e[k] for k in ("subject", "start", "end")} for e in events
                           if e.get("provider", "outlook") == provider and e["start"] < end and e["end"] > start]}

    return mcp


servers = {"outlook": build("outlook", outlook_api), "gmail": build("gmail", gmail_api)}
