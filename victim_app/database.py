import os
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
import redis

from break_switches import is_on

# Load the .env file that sits next to this file.
env_path = Path(__file__).parent / ".env"
load_dotenv(env_path, override=True)

# Connection to Postgres.
engine = create_engine(os.getenv("DATABASE_URL"))

# A "session" is one conversation with the database.
# SessionLocal() gives us a fresh session each time we call it.
SessionLocal = sessionmaker(bind=engine)

# Connection to Redis.
# decode_responses=True means we get normal strings back, not bytes.
# socket_connect_timeout: give up connecting after 1 second.
# socket_timeout: give up waiting for an answer after 1 second.
redis_client = redis.Redis.from_url(
    os.getenv("REDIS_URL"),
    decode_responses=True,
    socket_connect_timeout=1,
    socket_timeout=1,
)


# Every table class in models.py inherits from this.
class Base(DeclarativeBase):
    pass


def get_db():
    """Give one endpoint call its own session, and always close it after."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------- Break switch: slow listing searches ----------
# This runs automatically before EVERY query the app sends to Postgres.
# When the slow_search switch is on, it makes Postgres wait 3 seconds before
# listing searches, like a query with a missing index.
# It lives here (not in main.py), so the agent can't see it when reading the code.

@event.listens_for(engine, "before_cursor_execute")
def slow_down_listing_searches(conn, cursor, statement, parameters, context, executemany):
    sql = statement.lower()
    if is_on("slow_search") and "from listings" in sql and "ilike" in sql:
        cursor.execute("SELECT pg_sleep(3)")