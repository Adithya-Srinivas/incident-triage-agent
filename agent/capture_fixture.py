import os
import json
import shutil
import argparse
import subprocess
from pathlib import Path

import requests
from dotenv import load_dotenv

# ---------- Folders ----------
AGENT_DIR = Path(__file__).parent
REPO_DIR = AGENT_DIR.parent
VICTIM_APP_DIR = REPO_DIR / "victim_app"
FIXTURES_DIR = AGENT_DIR / "fixtures"

# ---------- Settings from .env ----------
load_dotenv(AGENT_DIR / ".env", override=True)
SENTRY_API_URL = os.getenv("SENTRY_API_URL", "https://sentry.io/api/0")
SENTRY_ORG = os.getenv("SENTRY_ORG")
SENTRY_AUTH_TOKEN = os.getenv("SENTRY_AUTH_TOKEN")


# ---------- Helpers ----------

def run(command, folder):
    """Run a terminal command in a folder and return what it printed."""
    result = subprocess.run(
        command, cwd=folder, capture_output=True, text=True, encoding="utf-8", check=True
    )
    return result.stdout


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)


def sentry_get(path):
    """Call the Sentry API with our read-only token."""
    response = requests.get(
        f"{SENTRY_API_URL}{path}",
        headers={"Authorization": f"Bearer {SENTRY_AUTH_TOKEN}"},
        timeout=30,
    )
    response.raise_for_status()   # stop with a clear error if Sentry says no
    return response.json()


# ---------- 1. Sentry ----------

def capture_sentry(issue_id, folder):
    """The Sentry issue (summary) and its latest event (stack trace and tags)."""
    issue = sentry_get(f"/organizations/{SENTRY_ORG}/issues/{issue_id}/")
    event = sentry_get(f"/organizations/{SENTRY_ORG}/issues/{issue_id}/events/latest/")
    save_json(folder / "sentry_issue.json", issue)
    save_json(folder / "sentry_event.json", event)
    print(f"  Sentry: {issue['title']} ({issue['count']} events)")


# ---------- 2. Logs ----------

def capture_logs(minutes, folder):
    """The app's JSON log lines from the last few minutes."""
    output = run(
        ["docker", "compose", "logs", "app", "--no-log-prefix", "--since", f"{minutes}m"],
        VICTIM_APP_DIR,
    )

    kept = []
    for line in output.splitlines():
        # Keep only our JSON log lines (skip uvicorn's startup text).
        if not line.startswith("{"):
            continue
        # Hide break switch activity (the switch event and the admin request).
        # A real incident has no "secret switch" telling you the answer,
        # so the agent shouldn't see them either.
        if "break_switch_changed" in line:
            continue
        if "/admin/" in line:
            continue
        kept.append(line)

    with open(folder / "app_logs.jsonl", "w", encoding="utf-8") as file:
        file.write("\n".join(kept) + "\n")
    print(f"  Logs: {len(kept)} lines")


# ---------- 3. Deploys ----------

def capture_deploys(folder):
    """The deploy history written by deploy.py."""
    shutil.copy(VICTIM_APP_DIR / "deploys.log", folder / "deploys.jsonl")
    print("  Deploys: copied deploys.log")


# ---------- 4. Commits ----------

def capture_commits(count, folder):
    """The last few commits that changed the shop, with their code changes."""
    # "-- victim_app" means: only commits that touched the shop's folder.
    log_output = run(
        ["git", "log", "-n", str(count), "--pretty=format:%h|%aI|%s", "--", "victim_app"],
        REPO_DIR,
    )

    commits = []
    for line in log_output.splitlines():
        commit_id, time, message = line.split("|", 2)
        diff = run(["git", "show", commit_id, "--format=", "--", "victim_app"], REPO_DIR)
        commits.append({"commit": commit_id, "time": time, "message": message, "diff": diff})

    save_json(folder / "commits.json", commits)
    print(f"  Commits: {len(commits)}")


# ---------- 5. Code ----------

def capture_code(folder):
    """A copy of the shop's main code, as it was at the time of the incident."""
    shutil.copy(VICTIM_APP_DIR / "main.py", folder / "code_main.py")
    print("  Code: copied main.py")

# ---------- Main ----------

parser = argparse.ArgumentParser(description="Save a snapshot of an incident as a fixture.")
parser.add_argument("name", help="Fixture name, for example payment_provider_down")
parser.add_argument("--issue-id", help="Sentry issue ID (leave out if there was no error)")
parser.add_argument("--minutes", type=int, default=10, help="How many minutes of logs to keep")
args = parser.parse_args()

folder = FIXTURES_DIR / args.name
folder.mkdir(parents=True, exist_ok=True)
print(f"Capturing fixture '{args.name}' into {folder}")

if args.issue_id:
    capture_sentry(args.issue_id, folder)
capture_logs(args.minutes, folder)
capture_deploys(folder)
capture_commits(5, folder)
capture_code(folder)

print("Done.")