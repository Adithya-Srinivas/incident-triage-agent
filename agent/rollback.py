import sys
import time
import subprocess
from pathlib import Path

import requests

AGENT_DIR = Path(__file__).parent
REPO_DIR = AGENT_DIR.parent
VICTIM_APP_DIR = REPO_DIR / "victim_app"
HEALTH_URL = "http://127.0.0.1:8000/health"


def run(command, folder=REPO_DIR):
    """Run a command. Return (True if it worked, everything it printed)."""
    result = subprocess.run(command, cwd=folder, capture_output=True, text=True, encoding="utf-8")
    output = (result.stdout + result.stderr).strip()
    return result.returncode == 0, output


def wait_until_healthy(seconds=60):
    """Keep checking /health until it says ok, or give up after some seconds."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            response = requests.get(HEALTH_URL, timeout=3)
            if response.status_code == 200 and response.json().get("status") == "ok":
                return True
        except requests.RequestException:
            pass   # the app is still restarting, try again
        time.sleep(2)
    return False


def perform_rollback(commit):
    """Revert one commit, push, deploy and check the shop is healthy.
    Returns a short text report of what happened."""

    # ---------- Guard 1: the commit really exists ----------
    ok, full_commit = run(["git", "rev-parse", "--verify", f"{commit}^{{commit}}"])
    if not ok:
        return f"REFUSED: {commit} is not a commit in this repository."

    # ---------- Guard 2: it changed the shop's code, and ONLY the shop's code ----------
    ok, all_files = run(["git", "show", "--format=", "--name-only", commit])
    changed_files = [line for line in all_files.splitlines() if line.strip()]
    shop_files = [path for path in changed_files if path.startswith("victim_app/")]
    other_files = [path for path in changed_files if not path.startswith("victim_app/")]

    if not shop_files:
        return f"REFUSED: {commit} did not change the shop (victim_app), so reverting it would fix nothing."
    if other_files:
        return (
            f"REFUSED: {commit} also changed files outside the shop, and a revert would undo those too: "
            f"{', '.join(other_files)}. A human should revert only the shop part by hand."
        )
    
    # ---------- Guard 3: it hasn't been reverted already ----------
    ok, reverted_by = run(["git", "log", "--format=%h %s", "--grep", f"This reverts commit {full_commit}"])
    if reverted_by:
        return f"REFUSED: {commit} was already reverted by: {reverted_by}"

    # ---------- Guard 4: no uncommitted changes ----------
    ok, uncommitted = run(["git", "status", "--porcelain"])
    if uncommitted:
        return f"REFUSED: there are uncommitted changes, so nothing was touched:\n{uncommitted}"

    report = []

    # ---------- Step 1: revert ----------
    ok, output = run(["git", "revert", "--no-edit", commit])
    if not ok:
        run(["git", "revert", "--abort"])   # undo the half-done revert
        return f"FAILED: git revert {commit} hit a conflict, so nothing was changed.\n{output}"
    ok, revert_commit = run(["git", "rev-parse", "--short", "HEAD"])
    report.append(f"Reverted {commit} with new commit {revert_commit}.")

    # ---------- Step 2: push ----------
    ok, output = run(["git", "push"])
    if not ok:
        report.append(f"FAILED to push, so nothing was deployed:\n{output}")
        return "\n".join(report)
    report.append("Pushed to GitHub.")

    # ---------- Step 3: deploy ----------
    ok, output = run([sys.executable, "deploy.py"], VICTIM_APP_DIR)
    if not ok:
        report.append(f"FAILED to deploy:\n{output[-1000:]}")
        return "\n".join(report)
    report.append(f"Deployed {revert_commit}.")

    # ---------- Step 4: check the shop is healthy ----------
    if wait_until_healthy():
        report.append("Health check: ok.")
    else:
        report.append("WARNING: health check did not return ok within 60 seconds.")

    return "\n".join(report)