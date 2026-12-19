# live_snapshot.py
# Builds an incident snapshot from LIVE sources, in the same 5 files the tools already read:
#   sentry_issue.json / sentry_event.json  <- Sentry API
#   app_logs.jsonl                         <- CloudWatch Logs (the shop's logs in AWS)
#   deploys.jsonl                          <- ECS task revisions (one revision = one deploy) + git
#   commits.json                           <- git
#   code_main.py                           <- git, at the commit that is running right now
#
# Test from your PC:  python live_snapshot.py --minutes 30 [--issue-id 1234567890]

import os
import json
import argparse
import subprocess
from pathlib import Path
from datetime import datetime, timedelta, timezone

import boto3
import requests
from dotenv import load_dotenv

# ---------- Test setup the agent must never see (same lists as capture_fixture.py) ----------
HIDDEN_COMMITS = {
    "a51c345",   # moved the fake payment provider into its own file
    "5684a8b",   # moved the slow_search switch into the database layer
}
HIDDEN_FILES = [
    ":(exclude)victim_app/break_switches.py",
    ":(exclude)victim_app/payment_provider.py",
]
HIDDEN_LOG_WORDS = ["break_switch_changed", "/admin/"]

# ---------- Settings ----------
AGENT_DIR = Path(__file__).parent
REPO_DIR = AGENT_DIR.parent        # on your PC: this repo. In the cloud: a fresh clone.
load_dotenv(AGENT_DIR / ".env", override=True)

REGION = os.getenv("AWS_REGION", "ap-southeast-2")
LOG_GROUP = os.getenv("SHOP_LOG_GROUP", "/ecs/incident-triage/shop")
CLUSTER = os.getenv("ECS_CLUSTER", "incident-triage")
SERVICE = os.getenv("ECS_SERVICE", "shop")
TASK_FAMILY = os.getenv("SHOP_TASK_FAMILY", "incident-triage-shop")

SENTRY_API_URL = os.getenv("SENTRY_API_URL", "https://sentry.io/api/0")
SENTRY_ORG = os.getenv("SENTRY_ORG")
SENTRY_AUTH_TOKEN = os.getenv("SENTRY_AUTH_TOKEN")


# ---------- Helpers ----------

def git(args, repo_dir):
    """Run a git command in the repo and return what it printed."""
    result = subprocess.run(["git"] + args, cwd=repo_dir, capture_output=True,
                            text=True, encoding="utf-8", check=True)
    return result.stdout.strip()


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)


def sentry_get(path):
    """Call the Sentry API with our read-only token."""
    response = requests.get(f"{SENTRY_API_URL}{path}",
                            headers={"Authorization": f"Bearer {SENTRY_AUTH_TOKEN}"}, timeout=30)
    response.raise_for_status()
    return response.json()


def image_commit(task_definition):
    """The commit ID is the image tag of the shop container, like .../shop:d891d47"""
    for container in task_definition["containerDefinitions"]:
        if container["name"] == "shop":
            return container["image"].rsplit(":", 1)[1]
    return "unknown"


# ---------- 1. Sentry ----------

def snapshot_sentry(issue_id, folder):
    issue = sentry_get(f"/organizations/{SENTRY_ORG}/issues/{issue_id}/")
    event = sentry_get(f"/organizations/{SENTRY_ORG}/issues/{issue_id}/events/latest/")
    save_json(folder / "sentry_issue.json", issue)
    save_json(folder / "sentry_event.json", event)
    print(f"  Sentry: {issue['title']} ({issue['count']} events)")


# ---------- 2. Logs (CloudWatch) ----------

def snapshot_logs(minutes, folder):
    logs = boto3.client("logs", region_name=REGION)
    start = datetime.now(timezone.utc) - timedelta(minutes=minutes)

    events = []
    # A "paginator" keeps asking AWS for the next page until there are no more.
    pages = logs.get_paginator("filter_log_events").paginate(
        logGroupName=LOG_GROUP, startTime=int(start.timestamp() * 1000))
    for page in pages:
        for event in page["events"]:
            line = event["message"].strip()
            if not line.startswith("{"):
                continue                                     # skip non-JSON text (uvicorn startup)
            if any(word in line for word in HIDDEN_LOG_WORDS):
                continue                                     # hide the break switches
            events.append((event["timestamp"], line))

    events.sort()                                            # oldest first, across all log streams
    with open(folder / "app_logs.jsonl", "w", encoding="utf-8") as file:
        file.write("".join(line + "\n" for _, line in events))
    print(f"  Logs: {len(events)} lines")


# ---------- 3. Deploys (ECS task revisions) ----------

def snapshot_deploys(folder, repo_dir, how_many=10):
    ecs = boto3.client("ecs", region_name=REGION)

    # Newest revisions first, then keep the last few and put them oldest first.
    arns = []
    for page in ecs.get_paginator("list_task_definitions").paginate(familyPrefix=TASK_FAMILY, sort="DESC"):
        arns.extend(page["taskDefinitionArns"])
    arns = list(reversed(arns[:how_many]))

    deploys = []
    previous_commit = None
    for arn in arns:
        task_definition = ecs.describe_task_definition(taskDefinition=arn)["taskDefinition"]
        commit = image_commit(task_definition)

        if commit in HIDDEN_COMMITS:
            previous_commit = commit
            continue

        message = git(["log", "-1", "--format=%s", commit], repo_dir)

        # Every shop commit between the previous deploy and this one = what this deploy shipped.
        if previous_commit:
            lines = git(["log", "--pretty=%h|%s", f"{previous_commit}..{commit}", "--", "victim_app"], repo_dir)
            shop_changes = []
            for line in lines.splitlines():
                change_commit, change_message = line.split("|", 1)
                if change_commit not in HIDDEN_COMMITS:
                    shop_changes.append({"commit": change_commit, "message": change_message})
        else:
            shop_changes = None    # first deploy we know about: can't tell what it shipped

        deploys.append({
            "time": task_definition["registeredAt"].isoformat(),
            "commit": commit,
            "message": message,
            "shop_changes": shop_changes,
        })
        previous_commit = commit

    with open(folder / "deploys.jsonl", "w", encoding="utf-8") as file:
        file.write("".join(json.dumps(deploy) + "\n" for deploy in deploys))
    print(f"  Deploys: {len(deploys)}")


# ---------- 4. Commits (git) ----------

def snapshot_commits(folder, repo_dir, count=5):
    log_output = git(["log", "-n", str(count + 10), "--pretty=format:%h|%aI|%s", "--", "victim_app"], repo_dir)

    commits = []
    for line in log_output.splitlines():
        commit_id, time, message = line.split("|", 2)
        if commit_id in HIDDEN_COMMITS:
            continue
        diff = git(["show", commit_id, "--format=", "--", "victim_app"] + HIDDEN_FILES, repo_dir)
        commits.append({"commit": commit_id, "time": time, "message": message, "diff": diff})
        if len(commits) == count:
            break

    save_json(folder / "commits.json", commits)
    print(f"  Commits: {len(commits)}")


# ---------- 5. Code (the version that is running right now) ----------

def snapshot_code(folder, repo_dir):
    ecs = boto3.client("ecs", region_name=REGION)
    service = ecs.describe_services(cluster=CLUSTER, services=[SERVICE])["services"][0]
    running = ecs.describe_task_definition(taskDefinition=service["taskDefinition"])["taskDefinition"]
    commit = image_commit(running)

    code = git(["show", f"{commit}:victim_app/main.py"], repo_dir)
    (folder / "code_main.py").write_text(code + "\n", encoding="utf-8")
    print(f"  Code: main.py at running commit {commit}")


# ---------- All together ----------

def build_snapshot(folder, issue_id=None, minutes=15, repo_dir=REPO_DIR):
    """Fill 'folder' with a live snapshot. The worker calls this when an alert arrives."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if issue_id:
        snapshot_sentry(issue_id, folder)
    snapshot_logs(minutes, folder)
    snapshot_deploys(folder, repo_dir)
    snapshot_commits(folder, repo_dir)
    snapshot_code(folder, repo_dir)
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build a live incident snapshot from AWS, Sentry and git.")
    parser.add_argument("--issue-id", help="Sentry issue ID (leave out if there was no error)")
    parser.add_argument("--minutes", type=int, default=15, help="How many minutes of logs to read")
    args = parser.parse_args()

    folder = AGENT_DIR / "live" / datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"Building live snapshot in {folder}")
    build_snapshot(folder, args.issue_id, args.minutes)
    print("Done.")