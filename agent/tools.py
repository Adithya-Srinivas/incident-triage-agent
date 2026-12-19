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


def set_fixture(name):
    """Point every tool at a different incident snapshot.

    The eval runs many incidents in one program, so it calls this before each one.
    This changes the folder for the WHOLE program, so only run one incident at a time.
    """
    global FIXTURE_NAME, FIXTURE_DIR   # change the module's settings, not local copies
    folder = AGENT_DIR / "fixtures" / name
    if not folder.exists():
        raise ValueError(f"No fixture called {name}")
    FIXTURE_NAME = name
    FIXTURE_DIR = folder

def set_fixture_dir(path):
    """Point every tool at any snapshot folder (used for live snapshots in the cloud)."""
    global FIXTURE_NAME, FIXTURE_DIR
    folder = Path(path)
    if not folder.exists():
        raise ValueError(f"No snapshot folder at {path}")
    FIXTURE_NAME = folder.name
    FIXTURE_DIR = folder

# ---------- Helpers ----------

def read_json(file_name):
    """Read a JSON file from the fixture folder, or return None if it isn't there."""
    path = FIXTURE_DIR / file_name
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def read_jsonl(file_name):
    """Read a file with one JSON object per line, or return an empty list if it isn't there."""
    path = FIXTURE_DIR / file_name
    if not path.exists():
        return []
    items = []
    with open(path, encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def to_utc(time_text):
    """Turn any ISO time (with any time zone) into UTC, like 2026-12-13T10:58:00."""
    time = datetime.fromisoformat(time_text)
    return time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def read_logs():
    """Read every log line from the fixture into a list of dictionaries."""
    return read_jsonl("app_logs.jsonl")


def describe_shop_changes(deploy):
    """Say which shop commits a deploy shipped, in one line."""
    changes = deploy.get("shop_changes")
    if changes is None:
        return "not recorded"
    if not changes:
        return "none (no shop code changed)"
    return "; ".join(f"{change['commit']} {change['message']}" for change in changes)


# ---------- Tool 1: Sentry ----------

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


# ---------- Tool 2: traffic summary ----------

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


# ---------- Tool 3: recent deploys ----------

@tool
def list_recent_deploys() -> str:
    """List the most recent deploys of the shop: when each happened, the deploy commit,
    and every shop code change that deploy shipped.

    A deploy ships ALL shop changes made since the previous deploy, not just its newest commit.
    Use get_commit_changes on the shipped shop change commits to see what they changed.
    """
    deploys = read_jsonl("deploys.jsonl")
    if not deploys:
        return "No deploy history available."

    # Newest first, and only the last 5 (older deploys rarely matter).
    deploys.reverse()
    lines = ["time (UTC) | deploy commit | message | shop changes shipped in this deploy"]
    for deploy in deploys[:5]:
        lines.append(
            f"{to_utc(deploy['time'])} | {deploy['commit']} | {deploy['message']} | "
            f"{describe_shop_changes(deploy)}"
        )

    return "\n".join(lines)


# ---------- Tool 4: commit changes ----------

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
            return f"Commit {item['commit']} (committed {to_utc(item['time'])} UTC): {item['message']}\n\n{diff}"

    # Not a shop commit. Was it a deploy? Then point to the shop changes it shipped.
    for deploy in read_jsonl("deploys.jsonl"):
        if deploy["commit"] == commit:
            changes = deploy.get("shop_changes")
            if changes:
                return (
                    f"Commit {commit} is a deploy, and its own commit did not change the shop's code. "
                    f"It shipped these shop changes: {describe_shop_changes(deploy)}. "
                    f"Call get_commit_changes on those commits to see their code."
                )
            return (
                f"Commit {commit} was deployed, but it did not change the shop's code "
                f"(victim_app), so it cannot have changed how the shop behaves."
            )

    # Not found anywhere: tell the agent which commits it CAN look at.
    available = ", ".join(item["commit"] for item in commits)
    return f"Commit {commit} not found. Available commits: {available}"


# ---------- Tool 5: search logs ----------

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


# ---------- Tool 6: read code ----------

@tool(parse_docstring=True)
def read_code(name: str) -> str:
    """Read the shop's code for one endpoint or one function, as it was during the incident.

    Use this to see what an endpoint does, for example which other functions or
    outside services it calls. Then read those functions too.

    Args:
        name: An endpoint path like /payments, or a function or class name like charge_card.
    """
    path = FIXTURE_DIR / "code_main.py"
    if not path.exists():
        return "No code snapshot is available for this incident."
    lines = path.read_text(encoding="utf-8").splitlines()

    # 1. Find the line where this endpoint or function starts.
    start = None
    for index, line in enumerate(lines):
        if name.startswith("/"):
            # An endpoint: find its decorator, like @app.post("/payments")
            if line.startswith("@app.") and f'"{name}"' in line:
                start = index
                break
        else:
            # A function or class: find its definition line.
            if line.startswith((f"def {name}(", f"async def {name}(", f"class {name}(", f"class {name}:")):
                start = index
                break

    if start is None:
        return f"Could not find {name} in the code."

    # 2. Keep lines until the next top-level line (a line with no indentation).
    found = []
    seen_definition = False
    for index in range(start, len(lines)):
        line = lines[index]
        is_top_level = line != "" and not line[0].isspace()
        if seen_definition and is_top_level:
            break
        if line.startswith(("def ", "async def ", "class ")):
            seen_definition = True
        found.append(f"{index + 1}: {line}")   # add line numbers, so the agent can quote them

    return "\n".join(found).rstrip()