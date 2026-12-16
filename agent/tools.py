import os
import json
from pathlib import Path

from langchain.tools import tool

# Which fixture (saved incident) the tools read from.
# Change it with the INCIDENT_FIXTURE setting, without touching this file.
AGENT_DIR = Path(__file__).parent
FIXTURE_NAME = os.getenv("INCIDENT_FIXTURE", "payment_provider_down")
FIXTURE_DIR = AGENT_DIR / "fixtures" / FIXTURE_NAME


def read_json(file_name):
    """Read a JSON file from the fixture folder, or return None if it isn't there."""
    path = FIXTURE_DIR / file_name
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as file:
        return json.load(file)


@tool
def get_sentry_error() -> str:
    """Get the Sentry error for this incident: what crashed, where in our code, and which release.

    Use this first when an incident involves errors or crashes.
    """
    issue = read_json("sentry_issue.json")
    event = read_json("sentry_event.json")

    # Some incidents (like slow responses) never create a Sentry error.
    if issue is None or event is None:
        return "No Sentry error was recorded for this incident."

    lines = []

    # 1. The summary of the issue.
    lines.append(f"Error: {issue['title']}")
    lines.append(f"Times seen: {issue['count']}")
    lines.append(f"First seen: {issue['firstSeen']}")
    lines.append(f"Last seen: {issue['lastSeen']}")

    # 2. The useful tags only (release, server, request ID and so on).
    useful_tags = ["release", "environment", "server_name", "transaction", "request_id"]
    for tag in event["tags"]:
        if tag["key"] in useful_tags:
            lines.append(f"{tag['key']}: {tag['value']}")

    # 3. The stack trace, but only frames from OUR code (not FastAPI or Starlette).
    for entry in event["entries"]:
        if entry["type"] != "exception":
            continue
        for exception in entry["data"]["values"]:
            lines.append(f"Exception: {exception['type']}: {exception['value']}")
            lines.append("Our code, from outer to inner:")
            for frame in exception["stacktrace"]["frames"]:
                if not frame.get("inApp"):
                    continue   # skip library code
                # Find the exact line of code that ran in this frame.
                code_line = ""
                for line_number, code in frame.get("context") or []:
                    if line_number == frame["lineNo"]:
                        code_line = code.strip()
                lines.append(
                    f"  {frame['filename']} line {frame['lineNo']}, in {frame['function']}: {code_line}"
                )

    return "\n".join(lines)