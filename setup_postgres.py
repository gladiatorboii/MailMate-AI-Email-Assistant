"""Run once: makes the app's own Postgres database and login, saves the address in .env, copies earlier data."""
import argparse
import getpass
import secrets
import sqlite3
import sys

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from app import config, store

NAME = "hrms_agent"
ENV = config.ROOT / ".env"


def save_url(url):
    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    lines = [x for x in lines if not x.strip().startswith("DATABASE_URL=")]
    ENV.write_text("\n".join(lines + [f"DATABASE_URL={url}"]) + "\n", encoding="utf-8")


def copy_old_data(con):
    """Copies data/app.db, all or nothing. The old file is left as it is."""
    old_file = config.DATA / "app.db"
    if not old_file.exists():
        return print("No earlier data to copy.")
    if any(con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in store.TABLES):
        return print("The new database already has data, so nothing was copied.")
    old = sqlite3.connect(old_file)
    store.create_tables(old, postgres=False)  # adds anything an older file is missing
    for t in store.TABLES:
        cols = [r[1] for r in old.execute(f"PRAGMA table_info({t})") if not (r[1] == "id" and t in ("audit", "messages"))]
        rows = old.execute(f"SELECT {','.join(cols)} FROM {t} ORDER BY rowid").fetchall()
        if rows:
            con.cursor().executemany(f"INSERT INTO {t}({','.join(cols)}) VALUES({','.join(['%s'] * len(cols))})", rows)
        print(f"  copied {t}: {len(rows)}")
    old.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=5432)
    p.add_argument("--user", default="postgres", help="an existing Postgres admin user")
    a = p.parse_args()
    if config.DATABASE_URL:
        sys.exit("DATABASE_URL is already set in .env, so there is nothing to do.")
    password = getpass.getpass(f"Password of the Postgres user '{a.user}' (nothing shows while you type): ")
    try:
        root = psycopg.connect(host=a.host, port=a.port, user=a.user, password=password, dbname="postgres",
                               autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as e:
        sys.exit(f"Could not log in to Postgres. Nothing was changed.\n{e}")
    name, new_password = sql.Identifier(NAME), secrets.token_urlsafe(24)
    with root:
        taken = (root.execute("SELECT 1 FROM pg_database WHERE datname=%s", (NAME,)).fetchone()
                 or root.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (NAME,)).fetchone())
        if taken:
            sys.exit(f"A database or login called '{NAME}' already exists. Nothing was changed. "
                     "If it is this app's, put its address in .env as DATABASE_URL.")
        root.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(name, sql.Literal(new_password)))
        root.execute(sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8' TEMPLATE template0").format(name, name))
        root.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(name))
    url = f"postgresql://{NAME}:{new_password}@{a.host}:{a.port}/{NAME}"
    save_url(url)
    print(f"Made the database and login '{NAME}', and saved the address in .env.")
    with psycopg.connect(url, row_factory=dict_row) as con:
        store.create_tables(con, postgres=True)
        copy_old_data(con)
    print("Done. Now restart the app.")


if __name__ == "__main__":
    main()
