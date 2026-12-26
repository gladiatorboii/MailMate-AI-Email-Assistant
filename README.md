# MailMate: Your AI Email Assistant

MailMate connects to an admin's **own Outlook or Gmail**, summarises their email, opens attachments, writes replies and books
meetings. It never sends anything by itself: the admin checks every email and invite, then presses **Confirm** or **Send**.

**Status:** proof of concept (POC). It runs on one computer with demo logins and is not ready for real users yet. See [Before real use](#before-real-use).

## Contents

1. [What it does](#what-it-does)
2. [Tech stack](#tech-stack)
3. [System architecture](#system-architecture)
4. [How the main tasks work](#how-the-main-tasks-work)
5. [Setup and run](#setup-and-run)
6. [Settings](#settings)
7. [Connect Outlook](#connect-outlook)
8. [Connect Gmail](#connect-gmail)
9. [Data: what is stored and for how long](#data-what-is-stored-and-for-how-long)
10. [Security rules](#security-rules)
11. [Project files](#project-files)
12. [Web addresses (API)](#web-addresses-api)
13. [Tests](#tests)
14. [Limits](#limits)
15. [Before real use](#before-real-use)
16. [Common problems](#common-problems)

## What it does

| Feature | Details |
|---|---|
| **Own mailbox** | Each admin connects their own Outlook or Gmail. One at a time: connecting one disconnects the other |
| **Email summaries** | "Summarise my important emails from today". Reads up to 10 emails and leaves out promotions |
| **Floating mail window** | Unread emails with short summaries, the original mail, AI replies and a new-mail sound |
| **Write and send email** | The AI writes a draft. It is sent only after Confirm |
| **Meetings** | Lists the calendar and creates invites with a Teams or Google Meet link. A company or account may not allow the link |
| **Attachments** | Reads PDF, Word (.docx), Excel (.xlsx), CSV and text files up to 10 MB |
| **Find a contact** | Finds an address by name from recent email |
| **PDF files** | Saves a summary or letter as a PDF to download or email |
| **History** | Saved chats, approvals (sent and cancelled), reports and an activity log |
| **Token count** | Shows the AI tokens used today |

MailMate is **not connected to an HRMS database**, by choice, to keep the POC simple. It has no attendance, leave, payslip or employee records.

## Tech stack

| Part | Technology | Why |
|---|---|---|
| Language | Python 3.12 | |
| Web server | FastAPI, Uvicorn | The page and its API |
| Page | HTML, CSS and plain JavaScript | No framework and no build step |
| AI model | `openai/gpt-oss-120b` on Groq | Supports tool calling. Other OpenAI-compatible providers work by changing `.env` |
| AI library | `openai` Python SDK | Works with any OpenAI-compatible provider |
| Agent tools | MCP (Model Context Protocol), `mcp` Python SDK | A standard way to give the AI mail and calendar tools |
| Outlook | Microsoft Graph API, `msal` for sign-in | Mail and calendar |
| Gmail | Gmail API, Google Calendar API, Google OAuth 2.0 | Mail and calendar |
| Database | PostgreSQL with `psycopg` 3 | Without it the app uses a SQLite file |
| Temporary data | Redis 8 in Docker | Attachment text, removed after 30 minutes |
| Encryption | `cryptography` (Fernet) | Sign-ins, app keys, mail summaries, attachment text |
| Files | `pypdf`, `openpyxl`, `defusedxml`, `reportlab` | Read attachments, make PDF and Excel files |
| Tests | `pytest`, `fakeredis` | Run offline, without real email or AI |

Exact versions are in `requirements.txt`.

## System architecture

```
                         +--------------------------+
                         |   Admin's browser        |
                         |   (page, mail window)    |
                         +------------+-------------+
                                      |
                                      v
+---------------------------------------------------------------------------+
|  MailMate server (FastAPI, one Python process, localhost:8100)            |
|                                                                           |
|   Login and access checks                                                 |
|        |                                |                                 |
|        v                                v                                 |
|   Chat agent  ----------------->   Mail window                            |
|   (agent.py)   shared drafts and   (inbox.py)                             |
|        |       Confirm check            |                                 |
|        v                                | reads mail directly,            |
|   MCP client                            | sends through MCP               |
|        |  60-second pass for this admin |                                 |
|        v                                v                                 |
|   Outlook MCP server          Gmail MCP server                            |
+---------+-----------------------------+-----------------------------------+
          |                             |
          v                             v
   Microsoft Graph            Gmail and Google Calendar

  The server also uses:
   - AI provider (Groq):  understands requests, writes summaries and replies
   - PostgreSQL:          chats, approvals, activity, encrypted sign-ins and summaries
   - Redis (Docker):      encrypted attachment text, 30 minutes
```

### Why MCP

The AI never talks to Microsoft or Google itself. It can only ask for one of these tools, and our code decides whether to run it.

| Tool | Job | Needs Confirm |
|---|---|---|
| `read_emails` | Reads the newest Inbox emails | No |
| `read_attachment` | Reads the text of one attachment | No |
| `find_contact` | Finds an address by name | No |
| `list_events` | Lists calendar events | No |
| `send_email` | Sends an email or a reply | **Yes** |
| `create_event` | Creates a meeting and invites people | **Yes** |

Both MCP servers have the same tools and run inside the app. **They serve every admin:** 100 admins means 100 stored sign-ins,
not 100 servers. Each request carries a signed pass, valid for 60 seconds, that says whose mailbox to use.

## How the main tasks work

**A question in chat**

1. The page sends the question. The server checks the login and role.
2. The AI gets the question and the tool list, and chooses a tool.
3. Our code checks the request, runs the tool in that admin's mailbox and gives the result to the AI. This can repeat up to 8 times.
4. The answer is shown and saved with the chat.

**Sending an email or a meeting invite**

1. The AI prepares a draft. Nothing is sent.
2. The page shows who it is from and to, the subject and the text. Addresses outside the company are marked in orange.
3. The admin presses **Confirm**. The MCP server checks that this exact draft was confirmed, then sends it.
4. The result is written to Approvals and Activity.

**The floating mail window**

1. While the page is open it checks for unread mail every minute. This uses no AI. It shows up to 20 emails from the last 14 days, without promotions.
2. Opening the window summarises the newest 8 emails in one AI request. Older ones are summarised when asked. Each email is summarised once.
3. Clicking an email expands the window and lowers the number on the button. **Open original mail** shows the full text.
4. **Generate a response** writes a reply. The admin can **Send**, **Edit** or **Discard** it. It stays in the same email conversation.
5. New mail goes to the top with a sound. If the app is offline, the list updates when it is back.

**Opening an attachment**

1. The file is downloaded and read in a separate process, with a time limit and without our keys, because it comes from outside.
2. Only its text is kept, encrypted in Redis for 30 minutes. The file itself is never saved.

## Setup and run

**You need:** Windows with Python 3.12. PostgreSQL and Docker Desktop are recommended.

Run these in PowerShell, in this folder:

```powershell
python -m venv venv
.\venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
```

1. **AI:** put your Groq key in `.env` as `LLM_API_KEY`.
2. **PostgreSQL (recommended):** install it, then run this once:

   ```powershell
   .\venv\Scripts\python setup_postgres.py
   ```

   It asks for the password of the `postgres` user, creates a separate `hrms_agent` database and login, saves the address in
   `.env` and copies earlier data from the SQLite file.
3. **Redis (for attachments):** set `REDIS_PASSWORD` and `REDIS_URL` in `.env`, open Docker Desktop, then run:

   ```powershell
   docker compose up -d
   ```

4. **Start the app** and keep the window open:

   ```powershell
   .\venv\Scripts\python run.py
   ```

5. Open **http://localhost:8100**. Use `localhost`, not `127.0.0.1`, or the mailbox sign-in will fail.

Press `Ctrl+C` to stop it.

### Demo logins

There are no passwords yet. Choose a login from the list on the page.

| Login | Role | Can use MailMate | Can add Outlook and Gmail keys |
|---|---|---|---|
| Asha | Super admin | Yes | Yes |
| Vikram | Admin | Yes | No |
| Neha | Department admin | Yes | No |
| Rahul | Employee | No | No |

## Settings

Settings are in `.env`. Restart the app after changing it. **Never share or commit this file.**

| Setting | Meaning |
|---|---|
| `LLM_API_KEY` | Key of the AI provider. Empty = simple keyword mode without AI |
| `LLM_BASE_URL`, `LLM_MODEL` | AI provider and model. Default: Groq and `openai/gpt-oss-120b` |
| `ALLOW_REAL_EMAIL_TO_AI` | `yes` allows real email text to be sent to the AI provider. Default: `no` |
| `ALLOWED_RECIPIENT_DOMAINS` | Who may be emailed, for example `yourcompany.com`. Add `,*` to allow everyone and mark outside addresses |
| `DATABASE_URL` | PostgreSQL address. `setup_postgres.py` fills it in. Empty = SQLite file |
| `CHAT_KEEP_DAYS` | Chats not used for this many days are deleted. Default: 90 |
| `REDIS_PASSWORD`, `REDIS_URL` | Redis for attachments. Empty address = attachments cannot be opened |
| `MS_CLIENT_ID`, `MS_CLIENT_SECRET` | Outlook keys. Usually left empty and saved on the Connections page instead |
| `MS_TENANT` | `common` for all accounts, or your tenant ID for one company |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Gmail keys. Usually left empty and saved on the Connections page instead |
| `PORT` | Default: 8100. The callback addresses below must use the same port |
| `DATA_DIR` | Folder for `secret.key`, files and the SQLite database. Default: `data` |
| `SAMPLE_DATA` | `yes` turns on made-up data for the tests. Leave it out in normal use |

**One set of keys is enough for everyone.** A super admin adds the Outlook or Gmail keys once. Every other admin only presses
**Connect** and signs in with their own account. Keys saved on the page are used before those in `.env`.

## Connect Outlook

1. Open https://entra.microsoft.com > Entra ID > App registrations > **New registration**.
2. Account type: "Any Entra ID Tenant + Personal Microsoft accounts", or single tenant for one company.
3. Redirect URI: platform **Web**, `http://localhost:8100/connect/outlook/callback`.
4. API permissions > Microsoft Graph > Delegated: `User.Read`, `Mail.Read`, `Mail.Send`, `Calendars.ReadWrite`.
5. Certificates & secrets > New client secret. Copy its **Value**.
6. In MailMate, log in as super admin > **Connections** > **Set up Outlook**. Paste the Client ID and the secret.
7. Press **Connect Outlook** and sign in.

A company account may show "Need admin approval". The company's Microsoft 365 admin must then approve the app.

## Connect Gmail

1. Open https://console.cloud.google.com and create a project.
2. APIs & Services > Library: enable **Gmail API** and **Google Calendar API**.
3. Google Auth Platform: enter the app name and email, audience **External**.
4. Audience > **Test users**: add every Gmail address that will connect (up to 100 while in Testing).
5. Data Access > Add scopes: `gmail.readonly`, `gmail.send`, `calendar.events`.
6. Clients > Create client: type **Web application**, redirect URI `http://localhost:8100/connect/gmail/callback`.
7. In MailMate, log in as super admin > **Connections** > **Set up Gmail**. Paste the Client ID and secret.
8. Press **Connect Gmail** and tick every permission.

While the Google app is in Testing, each sign-in ends after 7 days and must be connected again.

## Data: what is stored and for how long

| Data | Where | Encrypted by the app | Removed |
|---|---|---|---|
| Mailbox sign-ins | `mailboxes` table | Yes | On disconnect |
| Outlook and Gmail app keys | `app_settings` table | Yes | When removed on the Connections page |
| Mail window summaries | `mail_notes` table | Yes | After 30 days or on disconnect |
| Chats, with the AI's answers | `chats`, `messages` tables | No | After 90 days without use, or when deleted |
| Drafts, sent emails and invites | `actions` table | No | Not removed automatically |
| Activity log | `audit` table | No | Not removed automatically |
| PDF and Excel files | `data/reports`, listed in `reports` table | No | Not removed automatically |
| Attachment text | Redis, in memory only | Yes | After 30 minutes or on disconnect |
| Original emails | Server memory only | - | Not saved to the database |

- The encryption key is `data/secret.key`. **If it is lost, saved keys and sign-ins cannot be read** and must be added again.
- Email and attachment text is sent to the AI provider when a summary, reply or answer is made. Groq runs outside India.
- `datasets` and `demo_outbox` are used only with sample data.

## Security rules

These are checked in code, whatever the AI says:

- Nothing is sent without a click by the admin. The MCP server refuses to send a draft that was not confirmed.
- Each admin reaches only their own mailbox, chats, drafts and files.
- Employees have no access. Only a super admin can add, see or remove the Outlook and Gmail keys.
- Recipients are checked against `ALLOWED_RECIPIENT_DOMAINS`.
- A draft is stopped if the connected account changed after it was written.
- Sign-ins and keys are never given to the AI.
- Text in emails and attachments is treated as data. The AI is told not to follow orders in it, and even if it did, sending still needs a click.
- Real email reaches the AI only when `ALLOW_REAL_EMAIL_TO_AI=yes`.
- The app and Redis accept connections from this computer only.

## Project files

| File | Job |
|---|---|
| `run.py` | Starts the app |
| `setup_postgres.py` | Creates the PostgreSQL database, once |
| `docker-compose.yml` | Redis settings |
| `app/main.py` | Web addresses, login and access checks |
| `app/config.py` | Reads `.env` |
| `app/agent.py` | Chat agent, draft checks and Confirm |
| `app/inbox.py` | Floating mail window: summaries and replies |
| `app/mail_mcp.py` | The Outlook and Gmail MCP servers |
| `app/mcp_client.py` | Calls those servers for one admin |
| `app/outlook_api.py`, `app/gmail_api.py` | Requests to Microsoft and Google |
| `app/connections.py` | Sign-ins, app keys, encryption and the 60-second pass |
| `app/mail_filter.py` | Rules that leave out promotions |
| `app/contacts.py` | Finds an address by name |
| `app/attachments.py`, `app/extract.py` | Attachment limits, and the separate process that reads files |
| `app/temp.py` | Encrypted temporary data in Redis |
| `app/reports.py` | Makes PDF and Excel files |
| `app/store.py` | Database tables and queries |
| `app/users.py` | Demo logins |
| `app/hrms.py`, `app/demo_mail.py` | Sample data for the tests. Not used in normal use |
| `static/` | The page: `index.html`, `style.css`, `app.js`, `mail.js` |
| `tests/test_poc.py` | Automated tests |

## Web addresses (API)

| Address | Job |
|---|---|
| `POST /api/login`, `GET /api/me`, `GET /api/users` | Demo login |
| `GET /api/overview` | Numbers and lists for Home, Approvals, Reports and Activity |
| `POST /api/chat` | Ask the agent |
| `GET /api/chats`, `GET /api/chats/{id}`, `POST /api/chats/{id}/delete` | Chat history |
| `POST /api/actions/{id}/confirm`, `/cancel` | Send or cancel a draft |
| `GET /api/reports/{id}` | Download a file |
| `GET /api/inbox` | Unread emails |
| `POST /api/inbox/summaries`, `/opened`, `/original`, `/reply`, `/send` | Mail window actions |
| `POST /api/connect/{provider}`, `/api/disconnect/{provider}` | Connect or disconnect a mailbox |
| `GET /connect/{provider}/callback` | Where Microsoft and Google return after sign-in |
| `POST /api/setup/{provider}`, `/secret`, `/remove` | Outlook and Gmail keys, super admin only |
| `/mcp/outlook/`, `/mcp/gmail/` | The MCP servers. They need the 60-second pass |

`{provider}` is `outlook` or `gmail`.

## Tests

```powershell
.\venv\Scripts\python -m pytest -q
```

61 tests. They use sample data, a temporary database and a stand-in AI, so they need no internet and use no AI tokens.

## Limits

- The app can read and send email but **cannot mark it as read**. Emails opened in MailMate stay unread in Outlook or Gmail.
- The sound works only while the page is open, and after the first click on it.
- Scanned PDFs, pictures, old .doc/.xls files and files with a password cannot be read.
- The free Groq plan has a daily limit.
- The AI can make mistakes. Labels such as "Suspicious" are only a hint.

## Before real use

- [ ] Real logins with passwords or company sign-in, instead of the demo list
- [ ] An AI model hosted in India, or a provider approved for real email
- [ ] HTTPS and a real web address
- [ ] A key vault for `data/secret.key`
- [ ] Automatic deletion of old drafts, activity and files
- [ ] Google's review and security assessment, because `gmail.readonly` is a restricted permission
- [ ] Approval from each company's Microsoft 365 admin
- [ ] Rules on who may be emailed. Remove `*` to allow only the company's own addresses
- [ ] A check that the name "MailMate" can be used. A Mac email app already has it

## Common problems

| Problem | What to do |
|---|---|
| The page does not open | Start the app with `run.py` and keep that window open |
| "The database is not answering" | Start the PostgreSQL service |
| Attachments cannot be opened | Open Docker Desktop, then run `docker start hrms-agent-redis` |
| "The AI's daily limit is used up" | Wait until the time shown |
| Outlook: "Need admin approval" | The company's Microsoft 365 admin must approve the app |
| Gmail: "Access blocked" | Add the address under Audience > Test users in Google Cloud |
| Gmail stopped working after a week | Press **Connect Gmail** again. Google's Testing mode ends each sign-in after 7 days |
| Sign-in fails on `127.0.0.1` | Open `http://localhost:8100` instead |
