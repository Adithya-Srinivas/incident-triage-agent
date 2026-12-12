import os
from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI
from sqlalchemy import create_engine, text
import redis

# Build the full path to the .env file that sits next to this main.py file.
env_path = Path(__file__).parent / ".env"
print("Loading .env from:", env_path)
print("Does that file exist?", env_path.exists())

# override=True means the values in .env win over anything set in Windows.
load_dotenv(env_path, override=True)

print("Using database:", os.getenv("DATABASE_URL"))
print("Using redis:", os.getenv("REDIS_URL"))

# Connections to the database and the cache.
engine = create_engine(os.getenv("DATABASE_URL"))
redis_client = redis.Redis.from_url(os.getenv("REDIS_URL"))

app = FastAPI(title="Shopfront API")


@app.get("/health")
def health():
    """Check that the database and Redis are both reachable."""

    # --- Check the database ---
    database_ok = False
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        database_ok = True
    except Exception as error:
        print("Database check failed:", error)

    # --- Check Redis ---
    redis_ok = False
    try:
        redis_client.ping()
        redis_ok = True
    except Exception as error:
        print("Redis check failed:", error)

    # --- Overall status ---
    if database_ok and redis_ok:
        status = "ok"
    else:
        status = "degraded"

    return {
        "status": status,
        "database": database_ok,
        "redis": redis_ok,
    }