import os

from psycopg import Connection
from psycopg.rows import dict_row
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from report import IncidentReport


def make_checkpointer():
    """A checkpointer that saves paused graphs in Postgres, so they survive restarts."""
    connection = Connection.connect(
        os.getenv("AGENT_DATABASE_URL"),
        autocommit=True,          # needed so setup() really saves its tables
        prepare_threshold=0,
        row_factory=dict_row,     # PostgresSaver expects rows as dictionaries
    )

    # Only allow our own IncidentReport class to be rebuilt from saved data.
    # This also removes the "Deserializing unregistered type" warning.
    serializer = JsonPlusSerializer(allowed_msgpack_modules=[IncidentReport])

    checkpointer = PostgresSaver(connection, serde=serializer)
    checkpointer.setup()          # creates the checkpoint tables the first time
    return checkpointer