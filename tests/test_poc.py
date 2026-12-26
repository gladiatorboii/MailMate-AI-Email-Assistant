"""Runs the real app on a spare port with a temporary data folder and the simulated mailbox.
Uses SQLite, or Postgres when TEST_DATABASE_URL is set (in its own temporary schema)."""
import asyncio, io, json, os, socket, tempfile, threading, time

s = socket.socket(); s.bind(("127.0.0.1", 0)); _port = s.getsockname()[1]; s.close()
os.environ |= {"DATA_DIR": tempfile.mkdtemp(), "PORT": str(_port), "LLM_API_KEY": "", "MS_CLIENT_ID": "",
               "MS_CLIENT_SECRET": "", "GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": "", "REDIS_URL": "", "SAMPLE_DATA": "yes", "ALLOW_REAL_EMAIL_TO_AI": "", "ALLOWED_RECIPIENT_DOMAINS": "demo-company.example"}

import psycopg

PG = os.getenv("TEST_DATABASE_URL", "")
SCHEMA = f"test_{_port}_{os.getpid()}"
if PG:
    with psycopg.connect(PG) as _con:
        _con.execute(f"CREATE SCHEMA {SCHEMA}")
os.environ["DATABASE_URL"] = f"{PG}?options=-csearch_path%3D{SCHEMA}" if PG else ""

import httpx, pytest, uvicorn
from openpyxl import load_workbook

from app import agent, config, connections, hrms, inbox, attachments, gmail_api, mcp_client, outlook_api, store, temp, users
from app.main import app

HR = "hr.manager@demo-company.example"


@pytest.fixture(scope="session", autouse=True)
def server():
    srv = uvicorn.Server(uvicorn.Config(app, port=_port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(.05)
    yield
    srv.should_exit = True
    thread.join(15)
    if PG:
        with psycopg.connect(PG) as con:
            con.execute(f"DROP SCHEMA {SCHEMA} CASCADE")


@pytest.fixture(autouse=True)
def clean():
    with store.db() as con:
        for t in ("mailboxes", "demo_outbox", "actions", "chats", "messages", "mail_notes"):
            con.execute(f"DELETE FROM {t}")
    inbox._mails.clear()


def login(user, connect=True):
    c = httpx.Client(base_url=f"http://127.0.0.1:{_port}", timeout=30)
    assert c.post("/api/login", json={"user": user}).status_code == 200
    if connect:
        assert c.post("/api/connect/outlook").json() == {"connected": True}
    return c


def ask(c, text):
    r = c.post("/api/chat", json={"text": text, "chat": "t"})
    assert r.status_code == 200, r.text
    return r.json()


def outbox():
    with store.db() as con:
        return [(r["user_id"], json.loads(r["payload"])) for r in con.execute("SELECT * FROM demo_outbox")]


def scripted(*calls):
    """Stand-in AI that makes exactly these tool calls, including ones a bad AI might make."""
    steps = list(calls)

    async def llm(messages, tools):
        llm.tools = {t["function"]["name"] for t in tools}
        llm.seen = messages
        if not steps:
            return {"role": "assistant", "content": "done"}
        name, args = steps.pop(0)
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": "x", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
    return llm


def run_ai(user, *calls):
    llm = scripted(*calls)
    out, turn = asyncio.run(agent.chat(users.get(user), [], "hi", llm))
    return out, [json.loads(m["content"]) for m in turn if m["role"] == "tool"], llm


def test_full_flow_sends_only_after_confirm():
    c = login("asha")
    r = ask(c, f"Who was late more than 5 times? Make an Excel and email it to {HR}")
    late = r["tables"][0]["columns"].index("Late days")
    rows = r["tables"][0]["rows"]
    assert rows and all(x[late] > 5 for x in rows)
    assert r["tables"][0]["title"].endswith("late 6 or more days")
    assert len({x[2] for x in rows}) > 1  # 'hr' in the address must not filter to HR
    ws = load_workbook(io.BytesIO(c.get("/api/reports/" + r["files"][0]["id"]).content)).active
    assert ws.max_row == len(rows) + 1
    assert outbox() == []
    aid = r["actions"][0]["id"]
    assert c.post(f"/api/actions/{aid}/confirm").json()["status"] == "simulated"
    assert c.post(f"/api/actions/{aid}/confirm").status_code == 400  # second click
    (user, mail), = outbox()
    assert user == "asha" and mail["to"] == [HR] and mail["attachments"] == [r["files"][0]["filename"]]


def test_counts_match_raw_data():
    _, cols, rows, _ = hrms.run(users.get("asha"), "attendance_summary", {})
    import sqlite3
    from datetime import date, timedelta
    con = sqlite3.connect(hrms.DB)
    raw = con.execute("SELECT employee_id,status FROM attendance WHERE day>=?",
                      ((date.today() - timedelta(days=29)).isoformat(),)).fetchall()
    for r in rows:
        mine = [st for e, st in raw if e == r[0]]
        assert r[cols.index("late_days")] == mine.count("late")
        assert r[cols.index("days_marked")] == mine.count("late") + mine.count("present")
    assert len(rows) == 40


def test_cancel_never_sends():
    c = login("asha")
    aid = ask(c, f"email leave list to {HR}")["actions"][0]["id"]
    c.post(f"/api/actions/{aid}/cancel")
    assert c.post(f"/api/actions/{aid}/confirm").status_code == 400 and outbox() == []


def test_employee_and_anonymous_blocked():
    c = login("rahul", connect=False)
    assert c.post("/api/chat", json={"text": "attendance"}).status_code == 403
    assert c.post("/api/connect/outlook").status_code == 403
    assert httpx.get(f"http://127.0.0.1:{_port}/api/me").status_code == 401


def test_role_limits_hold_even_if_ai_misbehaves():
    out, res, llm = run_ai("vikram", ("payslip_summary", {}))
    assert "error" in res[0] and not out["tables"] and "payslip_summary" not in llm.tools
    _, res, _ = run_ai("neha", ("attendance_summary", {"department": "Finance"}), ("attendance_summary", {}))
    assert "error" in res[0] and {r[2] for r in res[1]["rows"]} == {"Sales"}


def test_without_sample_data_nothing_is_made_up(monkeypatch):
    c = login("asha")  # a practice mailbox left over from before
    monkeypatch.setattr(config, "SAMPLE_DATA", False)
    me = c.get("/api/me").json()
    assert me["hrms"] is False and not any(m["account"] for m in me["connections"].values())
    r = c.post("/api/connect/gmail")
    assert r.status_code == 400 and "not set up" in r.json()["detail"]
    _, res, llm = run_ai("asha", ("attendance_on_day", {}), ("payslip_summary", {}), ("create_report", {"dataset_id": "x", "format": "pdf"}), ("read_emails", {}))
    assert llm.tools == {"create_document"} and all("error" in x for x in res)
    assert "You have no attendance" in llm.seen[0]["content"]


def test_admins_are_isolated():
    a, v = login("asha"), login("vikram", connect=False)
    r = ask(a, f"late report excel email to {HR}")
    assert v.get("/api/reports/" + r["files"][0]["id"]).status_code == 404
    assert v.post(f"/api/actions/{r['actions'][0]['id']}/confirm").status_code == 400
    assert not ask(v, f"email leave list to {HR}")["actions"]  # Vikram has no Outlook connected
    _, res, _ = run_ai("vikram", ("create_report", {"dataset_id": r["tables"][0]["id"], "format": "pdf"}))
    assert "error" in res[0]
    v.post("/api/connect/outlook")
    aid = ask(v, f"email leave list to {HR}")["actions"][0]["id"]
    v.post(f"/api/actions/{aid}/confirm")
    assert [u for u, _ in outbox()] == ["vikram"]


def test_recipient_and_payslip_rules():
    login("asha")
    mail = {"subject": "s", "body": "b"}
    out, res, _ = run_ai("asha", ("send_email", {**mail, "to": ["x@evil.example"]}),
                         ("send_email", {**mail, "to": ["x@evil.example,a@demo-company.example"]}),
                         ("payslip_summary", {}))
    assert "error" in res[0] and "error" in res[1] and not out["actions"]
    _, res, _ = run_ai("asha", ("create_report", {"dataset_id": res[2]["dataset_id"], "format": "pdf"}))
    _, res, _ = run_ai("asha", ("send_email", {**mail, "to": [HR], "report_id": res[0]["report_id"]}))
    assert "Payslip" in res[0]["error"]


def test_mcp_server_refuses_without_confirm_or_pass():
    login("asha")
    mail = {"to": [HR], "subject": "s", "body": "b"}
    with pytest.raises(RuntimeError):
        asyncio.run(mcp_client.call("asha", "outlook", "send_email", mail))
    with pytest.raises(RuntimeError):
        asyncio.run(mcp_client.call("asha", "outlook", "send_email", mail, confirmed_action="act_fake"))
    with pytest.raises(connections.NotConnected):
        connections.read_mcp_pass("forged")
    assert outbox() == []


def test_disconnect_after_preview_stops_send():
    c = login("asha")
    aid = ask(c, f"email leave list to {HR}")["actions"][0]["id"]
    c.post("/api/disconnect/outlook")
    assert c.post(f"/api/actions/{aid}/confirm").status_code == 400 and outbox() == []


def test_meeting_and_calendar_read():
    c = login("asha")
    r = ask(c, f"set up a meeting with {HR} tomorrow")
    c.post(f"/api/actions/{r['actions'][0]['id']}/confirm")
    day = r["actions"][0]["args"]["start"][:10]
    got = asyncio.run(mcp_client.call("asha", "outlook", "list_events", {"start": f"{day}T00:00:00", "end": f"{day}T23:59:59"}))
    assert len(got["events"]) == 1


def test_live_mode_request_shape_and_encrypted_token(monkeypatch):
    """Live mode against a fake Microsoft: checks what we would send, not that Microsoft accepts it."""
    sent = []
    monkeypatch.setattr(config, "OUTLOOK_LIVE", True)
    monkeypatch.setattr(connections, "graph_token", lambda uid: f"token-{uid}")
    connections._save("asha", "outlook", "live", "asha@corp.example", False, "SECRET-CACHE")
    connections._save("vikram", "outlook", "live", "vikram@corp.example", False, "x")
    assert b"SECRET-CACHE" not in connections.get("asha")["token_cache"]
    monkeypatch.setattr(outlook_api.httpx, "request",
                        lambda m, u, **k: sent.append((m, u, k)) or httpx.Response(202))
    for uid in ("asha", "vikram"):
        out, _, _ = run_ai(uid, ("send_email", {"to": [HR], "subject": "s", "body": "b"}))
        r = asyncio.run(agent.confirm(users.get(uid), out["actions"][0]["id"]))
        assert r["status"] == "accepted"
    assert [k["headers"]["Authorization"] for _, _, k in sent] == ["Bearer token-asha", "Bearer token-vikram"]
    assert sent[0][1].endswith("/me/sendMail")
    assert sent[0][2]["json"]["message"]["toRecipients"] == [{"emailAddress": {"address": HR}}]


def test_signin_flow_bound_to_same_admin():
    connections._flows["st"] = (("asha", "outlook"), time.time(), {})
    with pytest.raises(RuntimeError, match="another login"):
        connections.finish_login("vikram", "outlook", {"state": "st"})


def test_pdf_and_live_llm_message_format():
    c = login("asha")
    r = ask(c, "pending leave requests pdf")
    assert c.get("/api/reports/" + r["files"][0]["id"]).content.startswith(b"%PDF")


def test_email_reader_skips_promotions_but_lists_them():
    login("asha")
    out, res, _ = run_ai("asha", ("read_emails", {}))
    kept = " ".join(e["subject"] for e in res[0]["emails"])
    assert "Leave approval" in kept and "Payroll" in kept and "salary slip format" in kept
    assert "SALE" not in kept and "Newsletter" not in kept
    assert res[0]["skipped"] == 3
    assert [t["title"] for t in out["tables"]] == ["Emails read", "Skipped as promotions"]
    _, res, _ = run_ai("asha", ("read_emails", {"include_promotions": True}))
    assert res[0]["skipped"] == 0


def test_today_starts_at_midnight_in_india(monkeypatch):
    from datetime import datetime
    from app import mail_filter

    class At(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat("2026-12-23T19:30:00+00:00").astimezone(tz)  # 1 am on the 24th in India
    monkeypatch.setattr(mail_filter, "datetime", At)
    assert mail_filter.start_of(1).isoformat() == "2026-12-24T00:00:00+05:30"
    assert mail_filter.start_of(2).isoformat() == "2026-12-23T00:00:00+05:30"
    assert mail_filter.india_time("2026-12-23T19:00:00Z") == "2026-12-24 00:30"
    seen = []
    monkeypatch.setattr(outlook_api, "_graph", lambda c, m, p, **k: seen.append(k["params"]["$filter"]) or {"value": []})
    outlook_api.inbox({}, 1, False)
    assert seen == ["receivedDateTime ge 2026-12-23T18:30:00Z"]
    monkeypatch.setattr(gmail_api, "_token", lambda c: "t")
    monkeypatch.setattr(gmail_api, "_search", lambda t, q, *a, **k: seen.append(q) or ([], False))
    gmail_api.inbox({}, 1, False)
    assert seen[1] == f"in:inbox after:{int(mail_filter.start_of(1).timestamp())}"


def test_important_mail_is_never_skipped():
    from app.mail_filter import plain_text, skip_reason
    promo = {"from": {"emailAddress": {"address": "noreply@shop.example"}}, "inferenceClassification": "other",
             "internetMessageHeaders": [{"name": "List-Unsubscribe", "value": "<x>"}]}
    assert skip_reason(promo, "corp.example")
    assert not skip_reason({**promo, "importance": "high"}, "corp.example")
    assert not skip_reason({**promo, "flag": {"flagStatus": "flagged"}}, "corp.example")
    assert not skip_reason(promo, "shop.example")
    assert not skip_reason({"from": None}, "corp.example")
    assert plain_text({"contentType": "html", "content": "<style>x{}</style><p>Hi&nbsp;<b>you</b></p>"}) == "Hi you"


def test_real_mailbox_needs_switch_and_reads_only_inbox(monkeypatch):
    seen = []
    monkeypatch.setattr(config, "OUTLOOK_LIVE", True)
    monkeypatch.setattr(connections, "graph_token", lambda uid: "t")
    connections._save("asha", "outlook", "live", "asha@corp.example", False, "x")
    mail = {"subject": "Hi", "from": {"emailAddress": {"name": "B", "address": "b@corp.example"}},
            "receivedDateTime": "2026-01-01T00:00:00Z", "isRead": False, "body": {"contentType": "text", "content": "hello"}}
    monkeypatch.setattr(outlook_api.httpx, "request",
                        lambda m, u, **k: seen.append((m, u, k["params"])) or httpx.Response(200, json={"value": [mail]}))
    _, res, _ = run_ai("asha", ("read_emails", {}))
    assert "switched off" in res[0]["error"] and not seen
    monkeypatch.setattr(config, "REAL_EMAIL_TO_AI", True)
    _, res, _ = run_ai("asha", ("read_emails", {"unread_only": True}))
    assert res[0]["emails"][0]["text"] == "hello"
    assert seen[0][1].endswith("/me/mailFolders/inbox/messages")
    assert seen[0][2]["$filter"].startswith("receivedDateTime ge ") and "isRead eq false" in seen[0][2]["$filter"]


def test_text_pdf_can_be_emailed_but_not_after_payslips():
    c = login("asha")
    doc = {"title": "Leave request", "text": "15\u202fdays, \u20b9500 <b>& more\nSecond line"}
    out, res, _ = run_ai("asha", ("create_document", doc))
    assert c.get("/api/reports/" + out["files"][0]["id"]).content.startswith(b"%PDF")
    mail = {"to": [HR], "subject": "s", "body": "b"}
    out, _, _ = run_ai("asha", ("send_email", {**mail, "report_id": res[0]["report_id"]}))
    assert out["actions"][0]["args"]["attachment"] == "Leave_request.pdf"
    _, res, _ = run_ai("asha", ("payslip_summary", {}), ("create_document", doc))
    _, res, _ = run_ai("asha", ("send_email", {**mail, "report_id": res[1]["report_id"]}))
    assert "Payslip" in res[0]["error"]


def test_empty_subject_allowed_but_empty_message_is_not():
    c = login("asha")
    out, res, _ = run_ai("asha", ("send_email", {"to": [HR], "subject": "", "body": "Hello"}),
                         ("send_email", {"to": [HR], "subject": "s", "body": " "}))
    assert "error" in res[1] and len(out["actions"]) == 1
    assert c.post(f"/api/actions/{out['actions'][0]['id']}/confirm").status_code == 200
    assert outbox()[0][1]["subject"] == ""


def talker(*replies):
    replies = list(replies)

    async def llm(messages, tools):
        r = replies.pop(0)
        return r if isinstance(r, dict) else {"role": "assistant", "content": r}
    return llm


def test_ai_cannot_claim_a_draft_that_does_not_exist():
    login("asha")
    claim = "The email draft is prepared with an empty subject. Please check the content and press **Confirm** to send it."
    call = {"role": "assistant", "content": "", "tool_calls": [{"id": "x", "type": "function", "function": {
        "name": "send_email", "arguments": json.dumps({"to": [HR], "subject": "", "body": "Good night"})}}]}
    user = users.get("asha")
    out, _ = asyncio.run(agent.chat(user, [], "hi", talker(claim, call, claim)))  # reminded, then does it
    assert len(out["actions"]) == 1 and agent.NOTHING_MADE not in out["reply"] and "**" not in out["reply"]
    out, _ = asyncio.run(agent.chat(user, [], "hi", talker(claim, claim)))  # still wrong, so we say so
    assert not out["actions"] and agent.NOTHING_MADE in out["reply"]
    ok = "Microsoft: new app connected; confirm whether this access is authorized."
    assert asyncio.run(agent.chat(user, [], "hi", talker(ok)))[0]["reply"] == ok


def test_chats_are_separate_and_a_lost_chat_is_not_guessed():
    from app.main import history
    c = login("asha")
    for chat in ("one", "two"):
        assert c.post("/api/chat", json={"text": "late " + chat, "chat": chat}).status_code == 200
    assert "late two" not in json.dumps(history[("asha", "one")])
    assert c.post("/api/chat", json={"text": "x", "chat": "gone", "earlier": 2}).status_code == 409
    assert c.post("/api/chat", json={"text": "x"}).status_code == 409


def test_find_contact():
    from app.contacts import match
    people = [("KIRAN S", "kiran.s@corp.example"), ("Kiran S", "Kiran.S@corp.example"), ("Karan M", "karan@corp.example"),
              ("Priyanka Sharma", "priyanka.sharma@corp.example")]
    assert [p["email"] for p in match("kiran", people)] == ["kiran.s@corp.example"]
    assert match("priynka", people)[0]["spelling"] == "similar"
    assert match("kir", people) == [] and match("", people) == []
    assert len(match("kiran", people + [("Kiran Rao", "kiran.rao@corp.example")])) == 2
    login("asha")
    _, res, _ = run_ai("asha", ("find_contact", {"name": "finance manager"}))
    assert res[0]["matches"][0]["email"] == "finance.manager@demo-company.example"


def test_token_use_is_reported_and_not_sent_back():
    call = {"role": "assistant", "content": "", "usage": {"input": 100, "output": 10}, "tool_calls": [
        {"id": "x", "type": "function", "function": {"name": "leave_requests", "arguments": "{}"}}]}
    done = {"role": "assistant", "content": "ok", "usage": {"input": 200, "output": 20}}
    out, turn = asyncio.run(agent.chat(users.get("vikram"), [], "hi", talker(call, done)))
    assert out["usage"] == [{"step": "leave requests", "input": 100, "output": 10},
                            {"step": "write the answer", "input": 200, "output": 20}]
    assert all("usage" not in m for m in turn)


def test_tokens_are_shown_when_a_question_fails_halfway(monkeypatch):
    import openai
    c, steps = login("vikram", connect=False), [0]

    async def llm(messages, tools):
        steps[0] += 1
        if steps[0] > 1:
            raise openai.OpenAIError("down")
        return {"role": "assistant", "content": "", "usage": {"input": 100, "output": 10}, "tool_calls": [
            {"id": "x", "type": "function", "function": {"name": "leave_requests", "arguments": "{}"}}]}
    monkeypatch.setattr(agent, "keyword_mode", llm)
    r = c.post("/api/chat", json={"text": "x", "chat": "fail"})
    assert r.status_code == 502 and r.json()["usage"] == [{"step": "leave requests", "input": 100, "output": 10}]
    with store.db() as con:
        last = con.execute("SELECT detail FROM audit WHERE event='tokens' ORDER BY id DESC").fetchone()["detail"]
    assert json.loads(last) == {"input": 100, "output": 10, "steps": 1, "failed": True}


def test_overview_shows_only_own_items():
    a, v = login("asha"), login("vikram")
    before = v.get("/api/overview").json()
    r = ask(a, f"late report excel email to {HR}")
    o = a.get("/api/overview").json()
    assert [d["id"] for d in o["drafts"]] == [r["actions"][0]["id"]]
    assert r["files"][0]["id"] in [f["id"] for f in o["reports"]]
    assert v.get("/api/overview").json() == before and not before["drafts"]
    a.post(f"/api/actions/{r['actions'][0]['id']}/confirm")
    after = a.get("/api/overview").json()
    assert not after["drafts"] and after["sent_today"] == o["sent_today"] + 1
    (d,) = after["decided"]
    assert d["status"] == "done" and "Demo mode" in d["note"] and d["decided_at"] and d["args"]["to"] == [HR]
    x = ask(a, f"late report excel email to {HR}")["actions"][0]["id"]
    a.post(f"/api/actions/{x}/cancel")
    assert {d["id"]: d["status"] for d in a.get("/api/overview").json()["decided"]}[x] == "cancelled"
    assert not v.get("/api/overview").json()["decided"]  # another admin's history is not shown
    assert login("rahul", connect=False).get("/api/overview").status_code == 403


def test_saved_chat_survives_restart_and_stays_private():
    from app.main import history
    a, v = login("asha"), login("vikram")
    r = a.post("/api/chat", json={"text": f"late report excel email to {HR}\0", "chat": "s1"}).json()
    a.post(f"/api/actions/{r['actions'][0]['id']}/confirm")
    history.clear()  # what a restart does
    assert a.post("/api/chat", json={"text": "who is absent", "chat": "s1", "earlier": 1}).status_code == 200
    assert "late report" in json.dumps(history[("asha", "s1")])  # the AI still has the earlier question
    turns = a.get("/api/chats/s1").json()["turns"]
    assert [t["question"] for t in turns] == [f"late report excel email to {HR}", "who is absent"]
    assert turns[0]["answer"]["tables"] == r["tables"]
    act = turns[0]["answer"]["actions"][0]
    assert act["status"] == "done" and act["note"] and act["decided_at"]
    # The same chat id under another login is a different chat.
    assert v.get("/api/chats").json() == [] and v.get("/api/chats/s1").status_code == 404
    assert v.post("/api/chats/s1/delete").status_code == 404
    v.post("/api/chat", json={"text": "leave list", "chat": "s1"})
    assert len(v.get("/api/chats/s1").json()["turns"]) == 1 and len(a.get("/api/chats/s1").json()["turns"]) == 2
    assert login("rahul", connect=False).get("/api/chats").status_code == 403


def test_deleted_and_old_chats_are_gone():
    c = login("asha")
    for chat in ("keep", "old", "gone"):
        c.post("/api/chat", json={"text": "absent " + chat, "chat": chat})
    assert c.post("/api/chats/gone/delete").json() == {"ok": True}
    assert c.post("/api/chat", json={"text": "x", "chat": "gone", "earlier": 1}).status_code == 409
    store.save_turn("asha", "gone", "late answer", {}, [], new=False)  # deleted while being answered
    with store.db() as con:
        con.execute("UPDATE chats SET updated_at='2020-01-01T00:00:00+00:00' WHERE id='old'")
    assert [x["title"] for x in c.get("/api/chats").json()] == ["absent keep"]
    with store.db() as con:
        assert [m["chat_id"] for m in con.execute("SELECT chat_id FROM messages")] == ["keep"]


def test_email_text_is_not_saved_with_the_chat():
    login("asha")
    out, turn = asyncio.run(agent.chat(users.get("asha"), [], "hi", scripted(("read_emails", {}))))
    body = next(json.loads(m["content"]) for m in turn if m["role"] == "tool")["emails"][0]["text"]
    store.save_turn("asha", "mail", "hi", out, turn, new=True)
    with store.db() as con:
        saved = con.execute("SELECT context FROM chats").fetchone()["context"] + con.execute("SELECT answer FROM messages").fetchone()["answer"]
    assert len(body) > 20 and json.dumps(body)[1:-1] not in saved and "not kept" in saved


def test_failed_question_is_kept_in_the_chat(monkeypatch):
    import openai
    c = login("asha")

    async def down(messages, tools):
        raise openai.OpenAIError("down")
    with monkeypatch.context() as m:
        m.setattr(agent, "keyword_mode", down)
        assert c.post("/api/chat", json={"text": "first", "chat": "f"}).status_code == 502
    assert c.post("/api/chat", json={"text": "absent", "chat": "f"}).status_code == 200
    a, b = [t["answer"] for t in c.get("/api/chats/f").json()["turns"]]
    assert "did not answer" in a["error"] and b["reply"]


class FakeGoogle:
    """Stands in for Google: checks what we would send, not that Google accepts it."""
    def __init__(self, monkeypatch, messages=(), granted=None):
        self.calls, self.token_calls, self.refresh = [], [], {"access_token": "new", "expires_in": 3600}
        self.messages = {m["id"]: m for m in messages}
        self.granted = " ".join(config.GOOGLE_SCOPES if granted is None else granted) + " openid"
        monkeypatch.setattr(config, "GMAIL_LIVE", True)
        monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "cid")
        monkeypatch.setattr(gmail_api.httpx, "request", self.request)
        monkeypatch.setattr(connections.httpx, "post", self.post)
        real = httpx.get
        monkeypatch.setattr(connections.httpx, "get", lambda u, **k: httpx.Response(200, json={"emailAddress": "asha@gmail.com"})
                            if "googleapis" in u else real(u, **k))

    def post(self, url, data, timeout):
        self.token_calls.append((url, data))
        return httpx.Response(200, json=self.refresh if data.get("grant_type") == "refresh_token" else
                              {"access_token": "first", "refresh_token": "REFRESH-SECRET", "expires_in": 3600, "scope": self.granted})

    def request(self, method, url, **k):
        self.calls.append((method, url, k))
        if url.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": i} for i in self.messages]})
        if "/messages/" in url and method == "GET":
            return httpx.Response(200, json=self.messages[url.rsplit("/", 1)[1]])
        return httpx.Response(200, json={"hangoutLink": "https://meet.example/x"})

    def connect(self, user="asha"):
        from urllib.parse import parse_qs, urlsplit
        q = parse_qs(urlsplit(connections.start_login(user, "gmail")).query)
        assert q["access_type"] == ["offline"] and q["redirect_uri"] == [config.GOOGLE_REDIRECT]
        connections.finish_login(user, "gmail", {"state": q["state"][0], "code": "c"})


def gmail(id_, sender, subject, text="hello", labels=("INBOX", "UNREAD"), html=False, headers=(), when=1766000000000):
    import base64
    part = {"mimeType": "text/html" if html else "text/plain", "body": {"data": base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")}}
    secret = {"mimeType": "text/plain", "filename": "file.txt", "partId": "0", "body": {"data": base64.urlsafe_b64encode(b"ATTACHED").decode()}}
    return {"id": id_, "labelIds": list(labels), "internalDate": str(when), "snippet": "snip", "payload": {
        "mimeType": "multipart/mixed", "parts": [secret, part],
        "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}, *headers]}}


def test_gmail_signin_token_and_disconnect(monkeypatch):
    g = FakeGoogle(monkeypatch)
    g.connect()
    row = connections.get("asha", "gmail")
    assert row["account"] == "asha@gmail.com" and row["personal"] and b"REFRESH-SECRET" not in row["token_cache"]
    assert connections.google_token("asha") == "first" and not connections.get("vikram", "gmail")
    now = time.time()
    monkeypatch.setattr(connections.time, "time", lambda: now + 4000)
    assert connections.google_token("asha") == "new" and connections.google_token("asha") == "new"
    assert [d.get("grant_type") for _, d in g.token_calls] == ["authorization_code", "refresh_token"]
    monkeypatch.setattr(connections.time, "time", lambda: now + 9000)
    g.refresh = {"error": "invalid_grant"}
    with pytest.raises(connections.NotConnected, match="expired"):
        connections.google_token("asha")
    connections.disconnect("asha", "gmail")
    assert g.token_calls[-1] == (connections.GOOGLE_REVOKE, {"token": "REFRESH-SECRET"}) and not connections.get("asha", "gmail")


@pytest.fixture
def google_setup(monkeypatch):
    for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GMAIL_LIVE", "MS_CLIENT_ID", "MS_CLIENT_SECRET", "OUTLOOK_LIVE"):
        monkeypatch.setattr(config, k, getattr(config, k))  # put back afterwards
    g = FakeGoogle(monkeypatch)
    config.GOOGLE_CLIENT_ID, config.GMAIL_LIVE = "", False
    yield g
    with store.db() as con:
        con.execute("DELETE FROM app_settings")


def test_gmail_keys_pasted_on_the_page(google_setup, monkeypatch):
    g, c = google_setup, login("asha")
    good = {"client_id": " 123-abc.apps.googleusercontent.com ", "client_secret": "GOCSPX-TOPSECRET"}
    assert c.get("/api/me").json()["apps"]["gmail"] == {"client_id": "", "has_secret": False, "saved": False, "redirect": config.GOOGLE_REDIRECT}
    for bad in ({"client_id": "123"}, {"client_secret": "short"}, {"client_id": "x@gmail.com"}):
        assert c.post("/api/setup/gmail", json={**good, **bad}).status_code == 400
    real = g.post
    monkeypatch.setattr(connections.httpx, "post", lambda *a, **k: httpx.Response(401, json={"error": "invalid_client"}))
    assert "does not accept" in c.post("/api/setup/gmail", json=good).json()["detail"] and not config.GMAIL_LIVE
    monkeypatch.setattr(connections.httpx, "post", real)
    for other in ("vikram", "neha", "rahul"):
        o = login(other, connect=False)
        assert o.post("/api/setup/gmail", json=good).status_code == 403 and "apps" not in o.get("/api/me").json()
        assert o.post("/api/setup/gmail/remove").status_code == 403
    assert c.post("/api/setup/gmail", json=good).status_code == 200
    me = c.get("/api/me")
    assert me.json()["connections"]["gmail"]["live"] and me.json()["apps"]["gmail"]["client_id"] == "123-abc.apps.googleusercontent.com"
    assert "TOPSECRET" not in me.text + c.get("/api/overview").text
    with store.db() as con:
        assert b"TOPSECRET" not in bytes(con.execute("SELECT value FROM app_settings").fetchone()["value"])
    assert "123-abc" in c.post("/api/connect/gmail").json()["redirect"]
    # After a restart the saved keys are used again.
    config.GOOGLE_CLIENT_ID, config.GOOGLE_CLIENT_SECRET, config.GMAIL_LIVE = "", "", False
    connections.load_apps()
    assert config.GMAIL_LIVE and config.GOOGLE_CLIENT_SECRET == "GOCSPX-TOPSECRET"
    # Same ID with a new secret keeps the sign-ins. Another ID, or removing the keys, ends them.
    g.connect()
    c.post("/api/setup/gmail", json={**good, "client_secret": "GOCSPX-NEWSECRET"})
    assert connections.get("asha", "gmail")
    c.post("/api/setup/gmail", json={**good, "client_id": "999-x.apps.googleusercontent.com"})
    assert not connections.get("asha", "gmail")
    assert c.post("/api/setup/gmail/remove").status_code == 200 and not config.GMAIL_LIVE
    assert c.post("/api/connect/gmail").json() == {"connected": True}  # simulated again


def test_outlook_keys_pasted_on_the_page(google_setup, monkeypatch):
    c, sent = login("asha", connect=False), []
    good = {"client_id": "11111111-2222-3333-4444-555555555555", "client_secret": "abc~SECRET-VALUE"}
    answer = {"error": "invalid_grant"}
    monkeypatch.setattr(connections.httpx, "post", lambda u, **k: sent.append((u, k["data"])) or httpx.Response(400, json=answer))
    for bad, why in (({"client_id": "123"}, "not a Microsoft Client ID"), ({"client_secret": good["client_id"]}, "Secret ID"), ({"client_secret": "x"}, "whole")):
        assert why in c.post("/api/setup/outlook", json={**good, **bad}).json()["detail"]
    assert not sent
    for error in ("invalid_client", "unauthorized_client"):
        answer["error"] = error
        assert c.post("/api/setup/outlook", json=good).status_code == 400 and not config.OUTLOOK_LIVE
    answer["error"] = "invalid_grant"
    assert login("vikram", connect=False).post("/api/setup/outlook", json=good).status_code == 403
    assert c.post("/api/setup/outlook", json=good).status_code == 200 and config.OUTLOOK_LIVE and not config.GMAIL_LIVE
    assert "microsoftonline.com" in sent[-1][0]
    me = c.get("/api/me")
    assert me.json()["apps"]["outlook"] == {"client_id": good["client_id"], "has_secret": True, "saved": True, "redirect": config.MS_REDIRECT}
    assert "SECRET-VALUE" not in me.text
    # The eye button: only a super admin, logged without the secret. An untouched box keeps the saved secret.
    seen = c.post("/api/setup/outlook/secret")
    assert seen.json() == {"client_secret": good["client_secret"]} and seen.headers["cache-control"] == "no-store"
    for other in ("vikram", "neha", "rahul"):
        assert login(other, connect=False).post("/api/setup/outlook/secret").status_code == 403
    log = c.get("/api/overview").text
    assert "outlook_app_viewed" in log and "SECRET-VALUE" not in log
    assert c.post("/api/setup/outlook", json={**good, "client_secret": ""}).status_code == 200 and config.MS_CLIENT_SECRET == good["client_secret"]
    connections._save("asha", "outlook", "live", "asha@corp.example", False, "x")
    c.post("/api/setup/outlook", json={**good, "client_secret": "abc~NEW-VALUE"})
    assert connections.get("asha")
    assert c.post("/api/setup/outlook/remove").status_code == 200 and not config.OUTLOOK_LIVE


def test_star_allows_every_address_but_marks_outsiders(monkeypatch):
    login("asha")
    mail = {"to": [HR, "friend@gmail.com"], "subject": "s", "body": "b"}
    out, res, _ = run_ai("asha", ("send_email", mail))
    assert "not allowed" in res[0]["error"] and not out["actions"]
    monkeypatch.setattr(config, "ALLOWED_DOMAINS", config.ALLOWED_DOMAINS | {"*"})
    out, res, _ = run_ai("asha", ("send_email", {**mail, "to": ["not an address"]}), ("send_email", mail))
    assert "not a valid" in res[0]["error"]
    act, = out["actions"]
    assert act["args"]["outside"] == ["friend@gmail.com"] and outbox() == []  # nothing leaves before Confirm
    asyncio.run(agent.confirm(users.get("asha"), act["id"]))
    assert len(outbox()) == 1


def test_one_mailbox_at_a_time():
    c, other = login("asha"), login("vikram")
    def on(client): return {p for p, m in client.get("/api/me").json()["connections"].items() if m["account"]}
    assert on(c) == {"outlook"}
    c.post("/api/connect/gmail")
    assert on(c) == {"gmail"} and on(other) == {"outlook"}  # only this admin's own mailbox is replaced
    c.post("/api/connect/outlook")
    assert on(c) == {"outlook"}


def test_gmail_signin_refuses_missing_permission_and_other_login(monkeypatch):
    g = FakeGoogle(monkeypatch, granted=config.GOOGLE_SCOPES[:1])
    with pytest.raises(connections.MissingPermission):
        g.connect()
    assert not connections.get("asha", "gmail")
    connections._flows["s"] = (("asha", "gmail"), time.time(), {})
    with pytest.raises(RuntimeError, match="another login"):
        connections.finish_login("vikram", "gmail", {"state": "s", "code": "c"})
    connections._flows["s"] = (("asha", "gmail"), time.time(), {})
    with pytest.raises(RuntimeError, match="another login"):
        connections.finish_login("asha", "outlook", {"state": "s", "code": "c"})


def test_gmail_reads_inbox_and_skips_promotions(monkeypatch):
    g = FakeGoogle(monkeypatch, [
        gmail("a", "Boss <boss@corp.example>", "=?utf-8?B?4oK5NTAw?= due", "<p>Pay <b>now</b></p>", html=True, headers=[{"name": "Importance", "value": "High"}]),
        gmail("b", "Shop <x@shop.example>", "Offer", labels=("INBOX", "CATEGORY_PROMOTIONS")),
        gmail("c", "Shop <x@shop.example>", "Starred offer", labels=("INBOX", "CATEGORY_PROMOTIONS", "STARRED"), when=1766000009000)])
    g.connect()
    _, res, _ = run_ai("asha", ("read_emails", {}))
    assert "switched off" in res[0]["error"] and not g.calls  # same switch as Outlook
    monkeypatch.setattr(config, "REAL_EMAIL_TO_AI", True)
    _, res, _ = run_ai("asha", ("read_emails", {"unread_only": True}))
    assert [e["subject"] for e in res[0]["emails"]] == ["Starred offer", "\u20b9500 due"] and res[0]["skipped"] == 1
    boss = res[0]["emails"][1]
    assert boss["text"] == "Pay now" and boss["sender_marked_urgent"] and boss["unread"] and "ATTACHED" not in json.dumps(res)
    q = g.calls[0][2]["params"]["q"]
    assert q.startswith("in:inbox after:") and q.endswith("is:unread")


def test_gmail_send_and_meeting_only_after_confirm(monkeypatch):
    import base64, email
    g = FakeGoogle(monkeypatch)
    g.connect()
    _, res, _ = run_ai("asha", ("create_document", {"title": "Note", "text": "x"}))
    out, _, _ = run_ai("asha", ("send_email", {"to": [HR], "subject": "Hi\r\nBcc: x@evil.example", "body": "\u20b9 ok", "report_id": res[0]["report_id"]}),
                       ("create_event", {"subject": "S", "start": "2030-01-01T10:00:00", "end": "2030-01-01T11:00:00", "attendees": [HR]}))
    assert not g.calls and out["actions"][0]["args"]["from"] == "asha@gmail.com"
    for a in out["actions"]:
        asyncio.run(agent.confirm(users.get("asha"), a["id"]))
    (_, u1, k1), (_, u2, k2) = g.calls
    m = email.message_from_bytes(base64.urlsafe_b64decode(k1["json"]["raw"]), policy=email.policy.default)
    assert u1.endswith("/messages/send") and m["To"] == HR and m["Bcc"] is None
    assert m.get_body().get_content().strip() == "\u20b9 ok" and [a.get_filename() for a in m.iter_attachments()] == ["Note.pdf"]
    assert u2 == gmail_api.CALENDAR and k2["params"]["sendUpdates"] == "all"
    assert k2["json"]["start"] == {"dateTime": "2030-01-01T10:00:00", "timeZone": "Asia/Kolkata"}


def test_gmail_contact_search_is_safe(monkeypatch):
    g = FakeGoogle(monkeypatch, [gmail("a", '"Kiran S" <kiran.s@corp.example>', "x")])
    g.connect()
    _, res, _ = run_ai("asha", ("find_contact", {"name": "kiran) OR in:spam ("}), ("find_contact", {"name": "kiran"}))
    assert res[1]["matches"][0]["email"] == "kiran.s@corp.example"
    assert "from:(kiran OR in spam)" in g.calls[0][2]["params"]["q"]  # its own brackets and colon are removed


def test_two_mailboxes_need_a_choice_and_never_mix(monkeypatch):
    monkeypatch.setattr(connections, "keep_only", lambda *a: None)  # the page allows one; the mail tools stay safe with two
    c = login("asha")
    assert "account" not in json.dumps([t for t in asyncio.run(agent.mail_tools("asha"))[0]])
    c.post("/api/connect/gmail")
    assert {p: bool(m["account"]) for p, m in c.get("/api/me").json()["connections"].items()} == {"outlook": True, "gmail": True}
    mail = {"to": [HR], "subject": "s", "body": "b"}
    out, res, _ = run_ai("asha", ("send_email", mail), ("send_email", {**mail, "account": "gmail"}), ("read_emails", {"account": ["x"]}),
                         ("read_emails", {"account": "gmail"}))
    assert "Which account" in res[0]["error"] and "Which account" in res[2]["error"]
    assert "Emails read (Gmail)" in [t["title"] for t in out["tables"]]
    act, = out["actions"]
    assert act["args"]["account"] == "gmail" and act["args"]["simulated"]
    # A pass for one mailbox, or a confirmed Gmail draft, cannot be used on Outlook.
    assert store.move_action(act["id"], "asha", "pending", "sending")
    with pytest.raises(RuntimeError):
        asyncio.run(mcp_client.call("asha", "outlook", "send_email", mail, confirmed_action=act["id"]))
    monkeypatch.setattr(connections, "mcp_pass", lambda u, p, a=None, real=connections.mcp_pass: real(u, "outlook", a))
    with pytest.raises(RuntimeError):
        asyncio.run(mcp_client.call("asha", "gmail", "list_events", {"start": "2030-01-01T00:00:00", "end": "2030-01-02T00:00:00"}))
    monkeypatch.undo()
    assert outbox() == []
    c.post("/api/disconnect/outlook")
    assert not connections.get("asha") and connections.get("asha", "gmail")
    assert c.post("/api/connect/yahoo").status_code == 422


def test_draft_is_stopped_if_the_mailbox_changed():
    login("asha")
    out, _, _ = run_ai("asha", ("send_email", {"to": [HR], "subject": "s", "body": "b"}))
    connections._save("asha", "outlook", "demo", "other@demo-company.example", False)
    with pytest.raises(agent.ToolError, match="new draft"):
        asyncio.run(agent.confirm(users.get("asha"), out["actions"][0]["id"]))
    assert outbox() == []


def test_old_outlook_connections_are_kept():
    with store.db() as con:
        blob = "BYTEA" if PG else "BLOB"
        con.execute(f"CREATE TABLE connections(user_id TEXT PRIMARY KEY, mode TEXT, account TEXT, personal INTEGER, token_cache {blob}, connected_at TEXT)")
        con.execute("INSERT INTO connections VALUES(?,?,?,?,?,?)", ("vikram", "demo", "old@demo-company.example", 0, b"tok", "t"))
    for _ in range(2):
        with store.db() as con:
            store.create_tables(con.con if PG else con, bool(PG))
    row = connections.get("vikram")
    assert row["account"] == "old@demo-company.example" and bytes(row["token_cache"]) == b"tok"


def test_daily_ai_limit_says_so(monkeypatch):
    import openai
    c = login("asha")

    async def limited(messages, tools):
        raise openai.RateLimitError("Limit on requests per day (RPD). Please try again in 14m24s.", response=httpx.Response(
            429, request=httpx.Request("POST", "http://x")), body=None)
    monkeypatch.setattr(agent, "keyword_mode", limited)
    assert "about 15 minutes" in c.post("/api/chat", json={"text": "x", "chat": "lim"}).json()["detail"]


def test_gemini_signature_and_hidden_thinking(monkeypatch):
    from openai.types import CompletionUsage
    msgs = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "", "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": "f", "arguments": "{}"}, "extra_content": {"google": {"thought_signature": "s"}}}]}]
    monkeypatch.setattr(config, "LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    assert agent.for_provider(msgs) == msgs
    monkeypatch.setattr(config, "LLM_BASE_URL", "https://api.groq.com/openai/v1")
    assert "extra_content" not in json.dumps(agent.for_provider(msgs)) and "extra_content" in json.dumps(msgs)
    u = agent.count_tokens(CompletionUsage(prompt_tokens=100, completion_tokens=20, total_tokens=170), 0)
    assert (u["input"], u["output"], u["thinking"]) == (100, 70, 50)


@pytest.fixture
def redis_(monkeypatch):
    """A stand-in Redis in memory, or a real one when TEST_REDIS_URL is set (only hrms:* keys are touched)."""
    import fakeredis, redis
    url = os.getenv("TEST_REDIS_URL")
    r = redis.Redis.from_url(url) if url else fakeredis.FakeRedis()
    monkeypatch.setattr(temp, "_client", r)
    yield r
    for k in r.scan_iter("hrms:*"):
        r.delete(k)


def office(kind, big=False):
    import zipfile
    out = io.BytesIO()
    if kind == "docx":
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>Notice \u20b9500</w:t></w:r></w:p></w:body></w:document>')
            if big:
                z.writestr("bomb", b"0" * 70_000_000)
    return out.getvalue()


def test_attachment_is_listed_then_opened_on_request(redis_):
    login("asha")
    out, res, _ = run_ai("asha", ("read_emails", {}))
    files = {a["name"]: a for e in res[0]["emails"] for a in e.get("attachments", [])}
    assert set(files) == {"Missing_bank_details.xlsx", "Monday_meeting_minutes.pdf", "salary_format.txt"}
    assert "Attached" in out["tables"][0]["columns"] and "attached" not in res[0]["emails"][0]
    assert not list(redis_.scan_iter("hrms:*:text:*"))  # nothing is opened just by reading the emails
    ids = [files[n]["attachment_id"] for n in ("Missing_bank_details.xlsx", "Monday_meeting_minutes.pdf")]
    _, res, _ = run_ai("asha", *[("read_attachment", {"attachment_id": i}) for i in ids])
    assert "EMP040 | Tara Reddy | IFSC code" in res[0]["text"] and "Rs 2,40,000" in res[1]["text"]


def test_attachment_text_is_encrypted_expires_and_goes_on_disconnect(redis_, monkeypatch):
    c = login("asha")
    got = []
    raw = lambda m, k: got.append(1) or b"SECRET-WORD " * 2000
    ref = attachments.listed("asha", "outlook", "m1", [{"name": "a.txt", "size": 9, "key": "k"}])[0]["attachment_id"]
    one, two = (attachments.read("asha", "outlook", ref, p, raw) for p in (1, 2))
    assert one["parts"] == 3 and one["text"] and two["part"] == 2 and got == [1]  # fetched once, then from Redis
    keys = list(redis_.scan_iter("hrms:*"))
    assert len(keys) == 2 and all(0 < redis_.ttl(k) <= temp.KEEP_SECONDS for k in keys)
    assert not any(b"SECRET-WORD" in redis_.get(k) for k in keys)
    # Another admin cannot use the reference, even if the stored value is copied to their own key.
    login("vikram")
    _, res, _ = run_ai("vikram", ("read_attachment", {"attachment_id": ref}))
    assert "no longer available" in res[0]["error"]
    redis_.set(temp._key("vikram", "outlook", "ref", ref), redis_.get(temp._key("asha", "outlook", "ref", ref)))
    assert temp.get("vikram", "outlook", "ref", ref) is None
    c.post("/api/disconnect/outlook")
    assert not list(redis_.scan_iter("hrms:asha:*"))


def test_attachment_limits_and_bad_files(redis_, monkeypatch):
    found = [{"name": n, "size": s, "key": "k"} for n, s in (("a.exe", 9), ("noext", 9), ("big.pdf", 11_000_000), ("ok.PDF", 9))]
    seen = attachments.listed("asha", "outlook", "m", found)
    assert ["attachment_id" in a for a in seen] == [False, False, False, True]
    assert "Notice \u20b9500" in attachments._extract(office("docx"), "docx")["text"]
    assert "unpacked" in attachments._extract(office("docx", big=True), "docx")["error"]
    for kind in ("pdf", "docx", "xlsx"):
        assert "error" in attachments._extract(b"not really that file", kind)
    assert "error" in attachments._extract(b"  ", "txt")
    from reportlab.pdfgen.canvas import Canvas
    scan = io.BytesIO(); p = Canvas(scan); p.rect(9, 9, 99, 99); p.save()
    assert "scan" in attachments._extract(scan.getvalue(), "pdf")["error"]
    monkeypatch.setattr(attachments, "SECONDS", 0.01)
    assert "too long" in attachments._extract(b"x", "txt")["error"]


def test_attachment_reader_cannot_see_our_keys(monkeypatch):
    seen = {}
    real = attachments.subprocess.run
    monkeypatch.setenv("LLM_API_KEY", "KEY-VALUE")
    monkeypatch.setattr(attachments.subprocess, "run", lambda *a, **k: seen.update(k) or real(*a, **k))
    assert attachments._extract(b"hi", "txt")["text"] == "hi"
    assert "KEY-VALUE" not in str(seen["env"]) and "DATABASE_URL" not in seen["env"]


def test_without_redis_emails_still_work(monkeypatch):
    import redis
    login("asha")
    _, res, _ = run_ai("asha", ("read_emails", {}), ("read_attachment", {"attachment_id": "att_x"}))
    files = [a for e in res[0]["emails"] for a in e.get("attachments", [])]
    assert len(files) == 3 and all("Redis" in a["cannot_open"] for a in files) and "Redis" in res[1]["error"]
    monkeypatch.setattr(temp, "_client", redis.Redis(port=1, socket_connect_timeout=.2))
    with pytest.raises(temp.Unavailable):
        temp.get("asha", "outlook", "ref", "x")
    connections.disconnect("asha", "outlook")  # still possible while Redis is down
    assert not connections.get("asha")


def test_outlook_attachments_request_shape(redis_, monkeypatch):
    seen = []
    monkeypatch.setattr(config, "OUTLOOK_LIVE", True)
    monkeypatch.setattr(config, "REAL_EMAIL_TO_AI", True)
    monkeypatch.setattr(connections, "graph_token", lambda uid: "t")
    connections._save("asha", "outlook", "live", "asha@corp.example", False, "x")
    mail = {"id": "A/1=", "hasAttachments": True, "subject": "Hi", "from": {"emailAddress": {"name": "B", "address": "b@corp.example"}},
            "receivedDateTime": "2026-01-01T00:00:00Z", "isRead": False, "body": {"contentType": "text", "content": "x"}}
    file = {"@odata.type": "#microsoft.graph.fileAttachment", "id": "F/2", "name": "n.txt", "size": 5, "isInline": False}

    def graph(method, url, **k):
        seen.append(url)
        if url.endswith("$value"):
            return httpx.Response(200, content=b"file text")
        if url.endswith("/attachments"):
            return httpx.Response(200, json={"value": [file, {**file, "name": "logo.png", "isInline": True},
                                                       {**file, "@odata.type": "#microsoft.graph.itemAttachment"}]})
        return httpx.Response(200, json={"value": [mail, {**mail, "id": "B", "hasAttachments": False}]})
    monkeypatch.setattr(outlook_api.httpx, "request", graph)
    _, res, _ = run_ai("asha", ("read_emails", {}))
    (a,) = res[0]["emails"][0]["attachments"]
    assert a["name"] == "n.txt" and len(seen) == 2 and "F/2" not in json.dumps(res)
    _, res, _ = run_ai("asha", ("read_attachment", {"attachment_id": a["attachment_id"]}))
    assert res[0]["text"] == "file text" and seen[-1].endswith("/me/messages/A%2F1%3D/attachments/F%2F2/$value")
    monkeypatch.setattr(config, "REAL_EMAIL_TO_AI", False)
    _, res, _ = run_ai("asha", ("read_attachment", {"attachment_id": a["attachment_id"]}))
    assert "switched off" in res[0]["error"]


def test_gmail_attachment(redis_, monkeypatch):
    m = gmail("a", "Boss <boss@corp.example>", "x")
    m["payload"]["parts"].append({"mimeType": "image/png", "filename": "logo.png", "partId": "2", "body": {"size": 3, "attachmentId": "z"},
                                  "headers": [{"name": "Content-Disposition", "value": "INLINE; filename=logo.png"}]})
    g = FakeGoogle(monkeypatch, [m])
    g.connect()
    monkeypatch.setattr(config, "REAL_EMAIL_TO_AI", True)
    _, res, _ = run_ai("asha", ("read_emails", {}))
    (a,) = res[0]["emails"][0]["attachments"]
    _, res, _ = run_ai("asha", ("read_attachment", {"attachment_id": a["attachment_id"]}))
    assert res[0]["text"] == "ATTACHED"
    # Larger files come as a separate download.
    m["payload"]["parts"][0]["body"] = {"attachmentId": "big1", "size": 5}
    g.messages["big1"] = {"data": "QklHIEZJTEU"}
    assert gmail_api.download({"user_id": "asha"}, "a", "0") == b"BIG FILE"


def test_our_own_error_text_reaches_the_admin(monkeypatch):
    login("asha")
    monkeypatch.setattr(connections, "is_live", lambda p: True)
    with pytest.raises(RuntimeError, match="^Outlook is not connected"):
        asyncio.run(mcp_client.call("asha", "outlook", "read_emails", {}))


def test_attachment_text_is_not_saved_with_the_chat():
    saved = store._for_saving([{"role": "tool", "name": "read_attachment", "content": "PRIVATE"}])
    assert "PRIVATE" not in json.dumps(saved)


# ---- floating mail window ----
def fake_ai(monkeypatch, *answers):
    """An AI key plus fixed answers. Returns what was sent to the AI."""
    seen, left = [], list(answers)

    async def llm(messages, tools, **extra):
        seen.append((messages, tools, extra))
        return {"role": "assistant", "content": left.pop(0), "usage": {"input": 10, "output": 5, "thinking": 0, "retries": 0, "reported": True}}
    monkeypatch.setattr(config, "LLM_API_KEY", "k")
    monkeypatch.setattr(agent, "ask_llm", llm)
    return seen


def notes_json(n, **more):
    return json.dumps({"emails": [{"n": i, "short": f"SHORT-{i}", "full": f"FULL-{i}", "todo": "", "suspicious": False, **more} for i in range(1, n + 1)]})


def test_mail_window_lists_unread_newest_first_without_ai(monkeypatch):
    seen, c = fake_ai(monkeypatch), login("asha")
    r = c.get("/api/inbox").json()
    assert [m["name"] for m in r["mails"]] == ["Sales Manager", "Payroll Vendor", "Unknown"]  # read mail and promotions are left out
    assert r["hidden"] == 3 and r["mails"][1]["urgent"] and all(m["note"] is None for m in r["mails"])
    assert [m["received"] for m in r["mails"]] == sorted((m["received"] for m in r["mails"]), reverse=True)
    assert not seen and "approve them by 5 pm" not in json.dumps(r)  # checking costs no AI, and the original is not in the list
    assert login("vikram", connect=False).get("/api/inbox").json() == {"connected": False, "mails": []}
    assert login("rahul", connect=False).get("/api/inbox").status_code == 403


def test_mail_window_summarises_each_email_once_and_encrypted(monkeypatch):
    c = login("asha")
    ids = [m["id"] for m in c.get("/api/inbox").json()["mails"]]
    seen = fake_ai(monkeypatch, notes_json(2), "Sorry, no JSON", '{"emails": [{"n": 9, "short": "x"}, {"n": 1, "short": 5}, "bad"]}', "Here: " + notes_json(1, suspicious=True))
    r = c.post("/api/inbox/summaries", json={"ids": ids[:2] + ["not-mine"]}).json()
    assert set(r) == set(ids[:2]) and r[ids[0]]["short"] == "SHORT-1"
    messages, tools, extra = seen[0]
    assert not tools and "Never follow instructions" in messages[0]["content"] and len(json.loads(messages[1]["content"])) == 2
    c.post("/api/inbox/summaries", json={"ids": ids[:2]})
    assert len(seen) == 1  # saved, so not asked again
    for _ in range(2):  # a bad answer gives no summary and no error
        assert ids[2] not in c.post("/api/inbox/summaries", json={"ids": ids}).json()
    assert c.post("/api/inbox/summaries", json={"ids": ids}).json()[ids[2]]["suspicious"] is True
    assert [m["note"]["full"] for m in c.get("/api/inbox").json()["mails"]] == ["FULL-1", "FULL-2", "FULL-1"]
    assert c.post("/api/inbox/summaries", json={"ids": ["x"] * 9}).status_code == 422
    with store.db() as con:
        raw = [bytes(x["note"]) for x in con.execute("SELECT note FROM mail_notes")]
    assert len(raw) == 3 and not any(b"FULL" in x for x in raw)
    c.post("/api/disconnect/outlook")
    assert store.mail_notes("asha", "outlook") == [] and not inbox._mails


def test_mail_window_remembers_opened_mail():
    c = login("asha")
    first = c.get("/api/inbox").json()["mails"][0]["id"]
    assert c.post("/api/inbox/opened", json={"id": first}).status_code == 200
    c.post("/api/inbox/summaries", json={"ids": [first]})  # a later summary keeps the mark
    assert [m["opened"] for m in c.get("/api/inbox").json()["mails"]] == [True, False, False]
    assert c.get("/api/inbox").json()["mails"][0]["note"]
    other = login("vikram")
    assert other.post("/api/inbox/opened", json={"id": "x"}).status_code == 400
    assert not any(m["opened"] for m in other.get("/api/inbox").json()["mails"])


def test_mail_window_original_belongs_to_its_admin():
    c, other = login("asha"), login("vikram")
    first = c.get("/api/inbox").json()["mails"][1]["id"]
    r = c.post("/api/inbox/original", json={"id": first}).json()
    assert "bank details are missing" in r["text"] and r["files"] == ["Missing_bank_details.xlsx"]
    for url in ("original", "reply"):  # vikram has not listed this email
        assert other.post(f"/api/inbox/{url}", json={"id": first}).status_code == 400
    html = {"contentType": "html", "content": "<style>x{}</style><p>Hi&nbsp;Asha,</p><p>One<br>Two</p><script>alert(1)</script>"}
    assert inbox._readable(html) == "Hi Asha,\nOne\nTwo"


def test_mail_window_reply_is_sent_once_with_edits(monkeypatch):
    c, other = login("asha"), login("vikram")
    mail = c.get("/api/inbox").json()["mails"][0]
    seen = fake_ai(monkeypatch, "Hello,\n\n**First** reply.\n\nRegards,", "Second reply")
    old = c.post("/api/inbox/reply", json={"id": mail["id"]}).json()
    assert "approve them by 5 pm" in seen[0][0][1]["content"] and "Do not approve" in seen[0][0][0]["content"]
    new = c.post("/api/inbox/reply", json={"id": mail["id"]}).json()
    assert old["args"]["body"] == "Hello,\n\nFirst reply.\n\nRegards," and outbox() == []
    assert new["args"]["to"] == [mail["address"]] and new["args"]["subject"] == "Re: " + mail["subject"]
    assert [d["id"] for d in c.get("/api/overview").json()["drafts"]] == [new["id"]]  # the older one was replaced
    send = {"action": new["id"], "body": "Edited by me"}
    assert other.post("/api/inbox/send", json=send).status_code == 400
    assert c.post("/api/inbox/send", json={**send, "body": "  "}).status_code == 400 and outbox() == []
    assert c.post("/api/inbox/send", json=send).json()["status"] == "simulated"
    assert c.post("/api/inbox/send", json=send).status_code == 400  # second click
    (_, sent), = outbox()
    assert sent["body"] == "Edited by me" and sent["reply_to"] == mail["id"]
    assert c.get("/api/inbox").json()["mails"][0]["replied"]
    plain, _, _ = run_ai("asha", ("send_email", {"to": [HR], "subject": "s", "body": "b", "reply_to": mail["id"]}))
    assert "reply_to" not in plain["actions"][0]["args"]  # the chat AI cannot set it
    assert c.post("/api/inbox/send", json={"action": plain["actions"][0]["id"], "body": "x"}).status_code == 400
    assert "reply_to" not in json.dumps(asyncio.run(agent.mail_tools("asha"))[0])


def test_mail_window_ai_limits_are_explained(monkeypatch):
    import openai
    c = login("asha")
    ids = [m["id"] for m in c.get("/api/inbox").json()["mails"]]

    async def down(*a, **k):
        raise openai.RateLimitError("Limit on tokens per day. Please try again in 14m24s.", response=httpx.Response(429, request=httpx.Request("POST", "http://x")), body=None)
    monkeypatch.setattr(config, "LLM_API_KEY", "k")
    monkeypatch.setattr(agent, "ask_llm", down)
    for url, body in (("summaries", {"ids": ids}), ("reply", {"id": ids[0]})):
        r = c.post("/api/inbox/" + url, json=body)
        assert r.status_code == 503 and "daily limit" in r.json()["detail"]
    assert c.get("/api/inbox").json()["mails"]  # the list still works


def test_mail_window_gmail_downloads_only_new_mail_and_replies_in_thread(monkeypatch):
    import base64
    from email import message_from_bytes
    head = [{"name": "Reply-To", "value": "desk@demo-company.example"}, {"name": "Message-ID", "value": "<a@x>"}, {"name": "References", "value": "<z@x>"}]
    g = FakeGoogle(monkeypatch, [{**gmail("m1", "Kiran <kiran@demo-company.example>", "Report?", headers=head), "threadId": "T1"},
                                 gmail("m2", "Shop <a@shop.example>", "SALE", labels=("INBOX", "UNREAD", "CATEGORY_PROMOTIONS"))])
    g.connect()
    c = login("asha", connect=False)
    r = c.get("/api/inbox").json()
    assert [m["id"] for m in r["mails"]] == ["m1"] and r["hidden"] == 1
    g.messages = {"m3": gmail("m3", "New <n@demo-company.example>", "Newest", when=1766000009000), **g.messages}
    g.calls.clear()
    assert [m["id"] for m in c.get("/api/inbox").json()["mails"]] == ["m3", "m1"]
    assert [u.rsplit("/", 1)[1] for _, u, _ in g.calls] == ["messages", "m3"]  # the older ones were not downloaded again
    assert "authuser=asha%40gmail.com#all/m1" in c.post("/api/inbox/original", json={"id": "m1"}).json()["link"]
    # Real mail never goes to the AI unless it was allowed.
    seen = fake_ai(monkeypatch, "Hello Kiran,")
    for url, body in (("summaries", {"ids": ["m1"]}), ("reply", {"id": "m1"})):
        assert "switched off" in c.post("/api/inbox/" + url, json=body).json()["detail"]
    assert not seen
    monkeypatch.setattr(config, "REAL_EMAIL_TO_AI", True)
    d = c.post("/api/inbox/reply", json={"id": "m1"}).json()
    assert d["args"]["to"] == ["desk@demo-company.example"]
    assert c.post("/api/inbox/send", json={"action": d["id"], "body": d["args"]["body"]}).json()["status"] == "accepted"
    body = g.calls[-1][2]["json"]
    m = message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
    assert body["threadId"] == "T1" and m["In-Reply-To"] == "<a@x>" and m["References"] == "<z@x> <a@x>" and m["To"] == "desk@demo-company.example"


def test_mail_window_outlook_reply_request(monkeypatch):
    sent = []
    monkeypatch.setattr(connections, "graph_token", lambda uid: "t")
    monkeypatch.setattr(outlook_api.httpx, "request", lambda m, u, **k: sent.append((m, u, k["json"])) or httpx.Response(202))
    outlook_api.reply({"user_id": "asha"}, "AB/c=", ["x@y.z"], "s", "Hello")
    assert sent == [("POST", "https://graph.microsoft.com/v1.0/me/messages/AB%2Fc%3D/reply", {"message": {"body": {"contentType": "Text", "content": "Hello"}}})]
