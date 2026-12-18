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


# ---------- The three possible results ----------
# Plain dictionaries, so they save in the Postgres checkpoint with no extra setup.

def blocked(check, reason):
    """Our own guardrail said no. Nothing was touched."""
    return {"outcome": "blocked", "stopped_by": "Agent safety check",
            "step": check, "reason": reason, "done": []}


def failed(step, stopped_by, reason, done):
    """A real step (git, deploy, health check) went wrong. 'done' = what already happened."""
    return {"outcome": "failed", "stopped_by": stopped_by,
            "step": step, "reason": reason, "done": done}


def succeeded(done):
    """Everything worked."""
    return {"outcome": "done", "stopped_by": None,
            "step": None, "reason": None, "done": done}


def to_text(result):
    """Turn a result into plain text for the terminal."""
    if result["outcome"] == "done":
        lines = ["ROLLED BACK"]
    elif result["outcome"] == "blocked":
        lines = [f"BLOCKED by the agent safety check ({result['step']}): {result['reason']}"]
    else:
        lines = [f"FAILED at {result['step']} (stopped by {result['stopped_by']}): {result['reason']}"]
    lines += [f"  done: {step}" for step in result["done"]]
    return "\n".join(lines)


def perform_rollback(commit):
    """Revert one commit, push, deploy and check the shop is healthy.
    Returns a dictionary saying what happened and who stopped it (if anyone)."""

    # ---------- Guard 1: the commit really exists ----------
    ok, full_commit = run(["git", "rev-parse", "--verify", f"{commit}^{{commit}}"])
    if not ok:
        return blocked("commit exists", f"{commit} is not a commit in this repository.")

    # ---------- Guard 2: it changed the shop's code, and ONLY the shop's code ----------
    ok, all_files = run(["git", "show", "--format=", "--name-only", commit])
    changed_files = [line for line in all_files.splitlines() if line.strip()]
    shop_files = [path for path in changed_files if path.startswith("victim_app/")]
    other_files = [path for path in changed_files if not path.startswith("victim_app/")]

    if not shop_files:
        return blocked("only shop files",
                       f"{commit} did not change the shop (victim_app), so reverting it would fix nothing.")
    if other_files:
        return blocked("only shop files",
                       f"{commit} also changed files outside the shop, and a revert would undo those too: "
                       f"{', '.join(other_files)}. A human should revert only the shop part by hand.")

    # ---------- Guard 3: it hasn't been reverted already ----------
    ok, reverted_by = run(["git", "log", "--format=%h %s", "--grep", f"This reverts commit {full_commit}"])
    if reverted_by:
        return blocked("not already reverted", f"{commit} was already reverted by: {reverted_by}")

    # ---------- Guard 4: no uncommitted changes ----------
    ok, uncommitted = run(["git", "status", "--porcelain"])
    if uncommitted:
        return blocked("no uncommitted changes",
                       f"there are uncommitted changes, so nothing was touched:\n{uncommitted}")

    done = []   # steps that finished, so a failure report shows how far we got

    # ---------- Step 1: revert ----------
    ok, output = run(["git", "revert", "--no-edit", commit])
    if not ok:
        run(["git", "revert", "--abort"])   # undo the half-done revert
        return failed("git revert", "git", f"conflict, so the revert was undone:\n{output}", done)
    ok, revert_commit = run(["git", "rev-parse", "--short", "HEAD"])
    done.append(f"Reverted {commit} with new commit {revert_commit}")

    # ---------- Step 2: push ----------
    ok, output = run(["git", "push"])
    if not ok:
        return failed("git push", "git", f"push was rejected, so nothing was deployed:\n{output}", done)
    done.append("Pushed to GitHub")

    # ---------- Step 3: deploy ----------
    ok, output = run([sys.executable, "deploy.py"], VICTIM_APP_DIR)
    if not ok:
        return failed("deploy", "deploy script", output[-1000:], done)
    done.append(f"Deployed {revert_commit}")

    # ---------- Step 4: check the shop is healthy ----------
    if not wait_until_healthy():
        return failed("health check", "health check",
                      "/health did not return ok within 60 seconds. The revert IS deployed, check the shop.",
                      done)
    done.append("Health check: ok")

    return succeeded(done)