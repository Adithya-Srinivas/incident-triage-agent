import os
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase
import redis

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