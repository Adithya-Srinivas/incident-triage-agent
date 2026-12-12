import json
import logging
from datetime import datetime, timezone


class JsonFormatter(logging.Formatter):
    """Turns each log record into one line of JSON."""

    def format(self, record):
        log = {
            "time": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "message": record.getMessage(),
        }

        # Add any extra fields we passed in (order_id, path, and so on).
        extra_fields = getattr(record, "fields", None)
        if extra_fields:
            log.update(extra_fields)

        # If an error happened, include the full error text.
        if record.exc_info:
            log["error"] = self.formatException(record.exc_info)

        return json.dumps(log)


# Set up one logger for the whole app, called "shop".
logger = logging.getLogger("shop")
logger.setLevel(logging.INFO)
logger.propagate = False   # don't also print through the default logger

if not logger.handlers:
    handler = logging.StreamHandler()     # print to the terminal
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)


# Small helpers so the rest of the code stays simple.
def log_info(message, **fields):
    logger.info(message, extra={"fields": fields})


def log_warning(message, **fields):
    logger.warning(message, extra={"fields": fields})


def log_error(message, **fields):
    logger.error(message, extra={"fields": fields})