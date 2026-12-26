import logging
import re
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Literal

import httpx
import openai
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import agent, config, connections, hrms, inbox, reports, store, users
from .mail_mcp import servers

Provider = Literal["outlook", "gmail"]
mcp_apps = {p: s.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True) for p, s in servers.items()}
history: dict[tuple[str, str], list] = {}  # recent chats, (admin, chat) -> what the AI sees. The database has the saved copy
MAX_CHATS = 200


@asynccontextmanager
async def lifespan(_):
    store.init()
    connections.load_apps()
    if config.SAMPLE_DATA:
        hrms.seed()
    async with AsyncExitStack() as running:
        for s in servers.values():
            await running.enter_async_context(s.session_manager.run())
        yield
    store.close()


app = FastAPI(title="MailMate", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY.decode(), same_site="lax", max_age=8 * 3600)
for _provider, _mcp_app in mcp_apps.items():
    app.mount(f"/mcp/{_provider}", _mcp_app)
app.mount("/static", StaticFiles(directory=config.ROOT / "static"), name="static")


@app.exception_handler(psycopg.OperationalError)
def database_down(_, e):
    logging.error("Database error: %s", e)
    return JSONResponse({"detail": "The database is not answering. Check that Postgres is running."}, 503)


def current_user(request: Request):
    user = users.get(request.session.get("user"))
    if not user:
        raise HTTPException(401, "Please log in.")
    return user


def admin(user=Depends(current_user)):
    if not user["modules"]:
        raise HTTPException(403, "Your role does not have access to the AI agent.")
    return user


def super_admin(user=Depends(admin)):
    if user["role"] != "super_admin":
        raise HTTPException(403, "Only a super admin can change this.")
    return user


class MailApp(BaseModel):
    client_id: str
    client_secret: str


class Mails(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=inbox.BATCH)


class Mail(BaseModel):
    id: str = Field(max_length=1000)


class Reply(BaseModel):
    action: str = Field(max_length=64)
    body: str = Field(max_length=20000)


class Login(BaseModel):
    user: str


class Ask(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    chat: str = Field("", max_length=64)  # made by the page when it opens
    earlier: int = 0  # how many answers the page already shows


@app.get("/")
def home():
    return FileResponse(config.ROOT / "static" / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/users")
def list_users():
    return [{"id": k, "name": v["name"], "role": v["role"]} for k, v in users.USERS.items()]


@app.post("/api/login")
def login(body: Login, request: Request):
    if not users.get(body.user):
        raise HTTPException(404, "Unknown user")
    request.session.clear()
    request.session["user"] = body.user
    return {"ok": True}


@app.get("/api/me")
def me(user=Depends(current_user)):
    mine = connections.connected(user["id"])
    setup = {"apps": {p: connections.app_info(p) for p in connections.LABELS}} if user["role"] == "super_admin" else {}
    return {**user, **setup, "hrms": bool(hrms.allowed(user)), "ai": config.LLM_MODEL if config.LLM_API_KEY else None, "connections": {
        p: {"label": label, "live": connections.is_live(p), "account": mine[p]["account"] if p in mine else None}
        for p, label in connections.LABELS.items()}}


@app.get("/api/overview")
def overview(user=Depends(admin)):
    return store.overview(user["id"], config.OUTLOOK_LIVE or config.GMAIL_LIVE)


def ai_problem(e):
    """What to tell the admin when the AI service fails."""
    if isinstance(e, openai.AuthenticationError):
        code, problem = 502, "The AI key was rejected. Check LLM_API_KEY in .env."
    elif isinstance(e, openai.RateLimitError):
        code, problem = 503, "The AI service is busy (rate limit). Try again in a minute."
        said = f"{e} {e.response.text}"  # Groq says "per day", Gemini "PerDay"
        if re.search("per ?day", said, re.I):
            wait = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?", said)
            minutes = int(wait[1] or 0) * 60 + int(wait[2] or 0) + 1 if wait else 0
            problem = "The AI's daily limit is used up." + (f" Try again in about {minutes} minutes." if minutes else " Try again later.")
    else:
        logging.exception("AI call failed")
        code, problem = 502, "The AI service did not answer. Try again."
    return code, problem


@app.post("/api/chat")
async def chat(body: Ask, user=Depends(admin)):
    if not body.chat:
        raise HTTPException(409, "This page is out of date. Please refresh it and ask again.")
    # Postgres text cannot hold these characters, and they mean nothing in a question.
    text = body.text.replace("\0", "").encode("utf-8", "ignore").decode()
    key = (user["id"], body.chat)
    past = history.get(key)
    if past is None:
        past = store.chat_context(*key)
    new = past is None
    if new and body.earlier:
        # Guessing without the earlier messages could draft the wrong email, so ask again instead.
        raise HTTPException(409, "This chat was deleted. Please start a new chat and give the full request again.")
    try:
        out, context = await agent.chat(user, past or [], text)
        store.save_turn(*key, text, out, context, new)
        history[key] = context
        while len(history) > MAX_CHATS:
            history.pop(next(iter(history)))
    except openai.OpenAIError as e:
        code, problem = ai_problem(e)
        usage = getattr(e, "usage_so_far", [])
        store.save_turn(*key, text, {"error": problem, "usage": usage}, past or [], new)
        return JSONResponse({"detail": problem, "usage": usage}, code)
    return out


@app.get("/api/chats")
def list_chats(user=Depends(admin)):
    return store.list_chats(user["id"])


@app.get("/api/chats/{chat_id}")
def get_chat(chat_id: str, user=Depends(admin)):
    found = store.get_chat(user["id"], chat_id)
    if not found:
        raise HTTPException(404, "This chat was not found.")
    return found


@app.post("/api/chats/{chat_id}/delete")
def delete_chat(chat_id: str, user=Depends(admin)):
    history.pop((user["id"], chat_id), None)
    if not store.delete_chat(user["id"], chat_id):
        raise HTTPException(404, "This chat was not found.")
    store.audit(user["id"], "chat_deleted")
    return {"ok": True}


@app.post("/api/actions/{action_id}/confirm")
async def confirm(action_id: str, user=Depends(admin)):
    try:
        return await agent.confirm(user, action_id)
    except agent.ToolError as e:
        raise HTTPException(400, str(e))


@app.post("/api/actions/{action_id}/cancel")
def cancel(action_id: str, user=Depends(admin)):
    if not store.move_action(action_id, user["id"], "pending", "cancelled"):
        raise HTTPException(400, "This action was not found, or was already handled.")
    store.audit(user["id"], "action_cancelled", action=action_id)
    return {"ok": True}


@app.get("/api/reports/{report_id}")
def download(report_id: str, user=Depends(admin)):
    rep = store.get_report(report_id, user["id"])
    if not rep:
        raise HTTPException(404, "Report not found")
    return FileResponse(reports.path_of(rep), filename=rep["filename"])


@app.post("/api/connect/{provider}")
def connect(provider: Provider, user=Depends(admin)):
    if not connections.is_live(provider) and not config.SAMPLE_DATA:
        raise HTTPException(400, f"{connections.LABELS[provider]} is not set up yet. A super admin has to add its keys first.")
    if not connections.is_live(provider):
        connections.connect_demo(user["id"], provider)
        store.audit(user["id"], f"{provider}_connected", mode="demo")
        return {"connected": True}
    try:
        return {"redirect": connections.start_login(user["id"], provider)}
    except Exception:
        logging.exception("%s sign-in could not start", provider)
        raise HTTPException(502, "Could not start the sign-in. Check the client ID and secret.")


@app.post("/api/setup/{provider}")
def setup_app(provider: Provider, body: MailApp, user=Depends(super_admin)):
    try:
        connections.save_app(provider, body.client_id, body.client_secret)
    except connections.BadApp as e:
        raise HTTPException(400, str(e))
    store.audit(user["id"], f"{provider}_app_saved", client_id=body.client_id.strip())  # never the secret
    return {"ok": True}


@app.post("/api/setup/{provider}/secret")
def show_secret(provider: Provider, user=Depends(super_admin)):
    """For the eye and Copy buttons. Each use is written to the activity log, without the secret."""
    store.audit(user["id"], f"{provider}_app_viewed")
    return JSONResponse({"client_secret": connections.app_secret(provider)}, headers={"Cache-Control": "no-store"})


@app.post("/api/setup/{provider}/remove")
def remove_app(provider: Provider, user=Depends(super_admin)):
    connections.remove_app(provider)
    store.audit(user["id"], f"{provider}_app_removed")
    return {"ok": True}


@app.get("/connect/{provider}/callback")
def callback(provider: Provider, request: Request, user=Depends(admin)):
    label = connections.LABELS[provider]
    try:
        connections.finish_login(user["id"], provider, dict(request.query_params))
    except Exception as e:
        logging.warning("%s sign-in failed: %s", label, e)
        store.audit(user["id"], f"{provider}_connect_failed", error=str(e))
        why = ("Some permissions were left unticked. Please try again and tick all of them."
               if isinstance(e, connections.MissingPermission) else "The reason is in the server log.")
        return HTMLResponse(f"<p>{label} was not connected. {why} <a href='/'>Go back and try again</a></p>", 400)
    store.audit(user["id"], f"{provider}_connected", mode="live")
    return RedirectResponse("/", 303)


# ---- floating mail window ----
def mail_error(e):
    """Errors of the mail window as a message for the page. Unknown ones are raised as they are."""
    if isinstance(e, openai.OpenAIError):
        code, problem = ai_problem(e)
        return HTTPException(code, problem)
    if isinstance(e, (inbox.Problem, agent.ToolError, connections.NotConnected, RuntimeError)):
        return HTTPException(400, str(e))
    if isinstance(e, httpx.HTTPError):
        return HTTPException(502, "The mailbox did not answer. Check the internet connection.")
    raise e


@app.get("/api/inbox")
def unread_mail(user=Depends(admin)):
    try:
        return inbox.unread(user["id"])
    except Exception as e:
        raise mail_error(e)


@app.post("/api/inbox/summaries")
async def mail_summaries(body: Mails, user=Depends(admin)):
    try:
        return await inbox.summarise(user["id"], body.ids)
    except Exception as e:
        raise mail_error(e)


@app.post("/api/inbox/opened")
def mail_opened(body: Mail, user=Depends(admin)):
    try:
        inbox.opened(user["id"], body.id)
    except Exception as e:
        raise mail_error(e)
    return {"ok": True}


@app.post("/api/inbox/original")
def original_mail(body: Mail, user=Depends(admin)):
    try:
        return inbox.original(user["id"], body.id)
    except Exception as e:
        raise mail_error(e)


@app.post("/api/inbox/reply")
async def write_reply(body: Mail, user=Depends(admin)):
    try:
        return await inbox.write_reply(user, body.id)
    except Exception as e:
        raise mail_error(e)


@app.post("/api/inbox/send")
async def send_reply(body: Reply, user=Depends(admin)):
    try:
        return await inbox.send_reply(user, body.action, body.body)
    except Exception as e:
        raise mail_error(e)


@app.post("/api/disconnect/{provider}")
def disconnect(provider: Provider, user=Depends(admin)):
    connections.disconnect(user["id"], provider)
    inbox.forget(user["id"])
    store.audit(user["id"], f"{provider}_disconnected")
    return {"ok": True}
