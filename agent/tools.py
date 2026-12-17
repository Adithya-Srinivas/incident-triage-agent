import os
import json
from pathlib import Path
from datetime import datetime, timezone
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

def to_utc(time_text):
    """Turn any ISO time (with any time zone) into UTC, like 2026-12-13T10:58:00."""
    time = datetime.fromisoformat(time_text)
    return time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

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

def read_logs():
    """Read every log line from the fixture into a list of dictionaries."""
    logs = []
    with open(FIXTURE_DIR / "app_logs.jsonl", encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if line:
                logs.append(json.loads(line))
    return logs

@tool
def get_traffic_summary() -> str:
    """Summarise traffic minute by minute for each endpoint: number of requests,
    number of errors (status 500 or above), and average and slowest response times.

    Use this to see WHEN a problem started and WHICH endpoints are affected.
    """
    # Group requests by (minute, endpoint).
    groups = {}
    for log in read_logs():
        # Only the lines that describe a finished or failed request.
        if log["message"] not in ("request_finished", "request_failed"):
            continue

        minute = log["time"][:16]          # "2026-12-16T08:52" (drop the seconds)
        key = (minute, log["path"])

        if key not in groups:
            groups[key] = {"requests": 0, "errors": 0, "durations": []}

        group = groups[key]
        group["requests"] += 1
        if log["status"] >= 500:
            group["errors"] += 1
        group["durations"].append(log["duration_ms"])

    # Turn the groups into a simple table, in time order.
    lines = ["minute (UTC) | endpoint | requests | errors | average ms | slowest ms"]
    for minute, path in sorted(groups):
        group = groups[(minute, path)]
        average = round(sum(group["durations"]) / len(group["durations"]))
        slowest = max(group["durations"])
        lines.append(
            f"{minute} | {path} | {group['requests']} | {group['errors']} | {average} | {slowest}"
        )

    return "\n".join(lines)

@tool
def list_recent_deploys() -> str:
    """List the most recent deploys of the shop: when each happened, which commit, and its message.

    Use this to check whether a deploy happened shortly before the problem started.
    """
    path = FIXTURE_DIR / "deploys.jsonl"
    if not path.exists():
        return "No deploy history available."

    deploys = []
    with open(path, encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if line:
                deploys.append(json.loads(line))

    # Newest first, and only the last 5 (older deploys rarely matter).
    deploys.reverse()
    lines = ["time (UTC) | commit | message"]
    for deploy in deploys[:5]:
        lines.append(f"{deploy['time'][:19]} | {deploy['commit']} | {deploy['message']}")

    return "\n".join(lines)

@tool(parse_docstring=True)
def get_commit_changes(commit: str) -> str:
    """Show the code changes (diff) of one commit to the shop.

    Use this after list_recent_deploys, to check what a suspicious deploy changed.

    Args:
        commit: The short commit ID, for example dd05834.
    """
    commits = read_json("commits.json") or []

    for item in commits:
        if item["commit"] == commit:
            diff = item["diff"]
            # Very large diffs are cut, so they don't flood the agent.
            if len(diff) > 6000:
                diff = diff[:6000] + "\n... (diff cut, too long)"
            return f"Commit {item['commit']} ({to_utc(item['time'])} UTC): {item['message']}\n\n{diff}"

    # Not found: tell the agent which commits it CAN look at.
    available = ", ".join(item["commit"] for item in commits)
    return f"Commit {commit} not found. Available commits: {available}"

@tool(parse_docstring=True)
def search_logs(
    path: str = "",
    request_id: str = "",
    errors_only: bool = False,
    limit: int = 20,
) -> str:
    """Search the app's log lines. Every filter is optional, and they can be combined.

    Use this to zoom in after get_traffic_summary, or to follow one request
    using the request_id from the Sentry error.

    Args:
        path: Only lines for this endpoint, for example /payments.
        request_id: Only lines for this one request, for example c45750c0.
        errors_only: If true, only lines with status 500 or above.
        limit: The most lines to return (default 20).
    """
    matches = []
    for log in read_logs():
        if path and log.get("path") != path:
            continue
        if request_id and log.get("request_id") != request_id:
            continue
        if errors_only and log.get("status", 0) < 500:
            continue
        matches.append(log)

    if not matches:
        return "No log lines matched."

    # Say how many matched in total, then show only the first few.
    lines = [f"{len(matches)} lines matched. Showing the first {min(limit, len(matches))}:"]
    for log in matches[:limit]:
        lines.append(json.dumps(log))
    return "\n".join(lines)
