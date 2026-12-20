# worker.py
# The agent's main loop in the cloud: wait for alerts, investigate each one.
#
#   Cloud:     python worker.py                      (reads alerts from the SQS queue)
#   Your PC:   python worker.py --issue-id 12345     (one alert, no queue, for testing)

import os
import json
import time
import uuid
import argparse
import subprocess
from pathlib import Path

import boto3
from dotenv import load_dotenv

AGENT_DIR = Path(__file__).parent
load_dotenv(AGENT_DIR / ".env", override=True)

import tools
from live_snapshot import build_snapshot, REPO_DIR
from graph_agent import build_graph
from checkpointer import make_checkpointer

REGION = os.getenv("AWS_REGION", "ap-southeast-2")
QUEUE_URL = os.getenv("ALERT_QUEUE_URL")                     # only needed in the cloud
REPO_URL = os.getenv("REPO_URL", "https://github.com/Adithya-Srinivas/incident-triage-agent.git")
CLONE_DIR = Path(os.getenv("CLONE_DIR", "/tmp/repo"))         # where the cloud worker keeps its clone
SNAPSHOTS_DIR = Path(os.getenv("SNAPSHOTS_DIR", AGENT_DIR / "live"))
LOG_MINUTES = int(os.getenv("LOG_MINUTES", "15"))
DUPLICATE_WINDOW_SECONDS = 60 * 60                           # same issue within an hour = skip

recently_seen = {}   # issue_id -> when we last investigated it


# ---------- The repo the snapshot reads git history from ----------

def get_repo_dir(use_local_repo):
    """On your PC use this repo. In the cloud keep a clone, updated before every incident."""
    if use_local_repo:
        return REPO_DIR
    if not CLONE_DIR.exists():
        subprocess.run(["git", "clone", REPO_URL, str(CLONE_DIR)], check=True)
    subprocess.run(["git", "fetch", "origin"], cwd=CLONE_DIR, check=True)
    subprocess.run(["git", "reset", "--hard", "origin/main"], cwd=CLONE_DIR, check=True)
    return CLONE_DIR


# ---------- Reading an alert ----------

def read_alert(body):
    """Pull the Sentry issue ID and title out of a message.
    Accepts our own simple test format, or a Sentry webhook payload."""
    data = json.loads(body)

    # Our own format: {"issue_id": "...", "title": "..."}
    if "issue_id" in data:
        return str(data["issue_id"]), data.get("title", "")

    # Sentry webhook payloads keep the issue in slightly different places,
    # depending on the webhook type. Try the common ones.
    issue = data.get("data", {}).get("issue") or {}
    event = data.get("data", {}).get("event") or data.get("event") or {}
    issue_id = issue.get("id") or event.get("issue_id") or data.get("id")
    title = issue.get("title") or event.get("title") or data.get("message") or ""
    if not issue_id:
        raise ValueError("No Sentry issue ID found in the message")
    return str(issue_id), title


def make_alert_text(title):
    """What the agent is told. Like a real pager alert: short, no diagnosis."""
    return (f"ALERT from Sentry: {title or 'new error in the shop'}. "
            "Customers may be affected. Please investigate.")


# ---------- One incident ----------

def investigate(issue_id, title, use_local_repo):
    # Skip repeats of the same issue (Sentry can alert several times for one problem).
    last_time = recently_seen.get(issue_id)
    if last_time and time.time() - last_time < DUPLICATE_WINDOW_SECONDS:
        print(f"Issue {issue_id} was investigated recently. Skipping.")
        return

    thread_id = f"issue-{issue_id}-{uuid.uuid4().hex[:8]}"
    print(f"\n=== Investigating Sentry issue {issue_id} (thread {thread_id}) ===")

    # 1. Fresh snapshot from live sources, in its own folder.
    repo_dir = get_repo_dir(use_local_repo)
    folder = build_snapshot(SNAPSHOTS_DIR / thread_id, issue_id, LOG_MINUTES, repo_dir)

    # 2. Point the (unchanged) tools at it.
    tools.set_fixture_dir(folder)

    # 3. Run the graph. It posts to Slack and pauses in Postgres if a rollback is proposed.
    graph = build_graph(make_checkpointer())
    config = {"configurable": {"thread_id": thread_id}}
    start_state = {"alert": make_alert_text(title), "findings": [], "report": None,
                   "slack_ts": None, "approval": None, "rollback_result": None}
    result = graph.invoke(start_state, config=config, version="v2")

    report = result.value["report"]
    print(f"Report: {report.category}, roll back: {report.should_roll_back} {report.suspect_commit or ''}")
    print("Waiting for a human in Slack." if result.interrupts else "No rollback proposed.")

    # Only remember the issue once it was handled. If anything above crashed,
    # we never get here, so the retry from the queue is not skipped.
    recently_seen[issue_id] = time.time()

    
# ---------- The loop (cloud) ----------

def run_forever():
    sqs = boto3.client("sqs", region_name=REGION)
    print(f"Worker started. Waiting for alerts on {QUEUE_URL}")
    while True:
        # Long polling: wait up to 20 seconds for a message (cheaper than asking constantly).
        response = sqs.receive_message(QueueUrl=QUEUE_URL, MaxNumberOfMessages=1, WaitTimeSeconds=20)
        for message in response.get("Messages", []):
            try:
                issue_id, title = read_alert(message["Body"])
                investigate(issue_id, title, use_local_repo=False)
            except Exception as error:
                # Leave the message in the queue: SQS will hand it out again later.
                # After a few failed tries it moves to the "dead letter" queue (set up in Terraform).
                print(f"Failed to handle message: {error}")
                continue
            # Only delete it once it was handled.
            sqs.delete_message(QueueUrl=QUEUE_URL, ReceiptHandle=message["ReceiptHandle"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Investigate alerts.")
    parser.add_argument("--issue-id", help="Investigate one Sentry issue now (testing, no queue)")
    parser.add_argument("--title", default="", help="Alert title for the test")
    args = parser.parse_args()

    if args.issue_id:
        investigate(args.issue_id, args.title, use_local_repo=True)
    else:
        run_forever()