import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from report import IncidentReport


def make_checkpointer():
    """Postgres checkpointer backed by a small connection POOL (not one long-lived connection).

    A pool hands out a connection per use and tests it first (check_connection),
    so a connection that went stale overnight is replaced instead of breaking a resume.
    """
    pool = ConnectionPool(
        os.getenv("AGENT_DATABASE_URL"),
        min_size=1,
        max_size=4,
        max_idle=300,                              # close connections unused for 5 minutes
        check=ConnectionPool.check_connection,     # test each connection before handing it out
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=True,
    )
    serializer = JsonPlusSerializer(allowed_msgpack_modules=[IncidentReport])
    checkpointer = PostgresSaver(pool, serde=serializer)
    checkpointer.setup()
    return checkpointer