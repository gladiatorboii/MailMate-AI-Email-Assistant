import uvicorn

from app import config
from app.main import app

if __name__ == "__main__":
    print(f"Open {config.BASE_URL}  (database: {'Postgres' if config.DATABASE_URL else 'SQLite file'})")
    uvicorn.run(app, host="127.0.0.1", port=config.PORT)
