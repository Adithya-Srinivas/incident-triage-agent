import os
import sys
import time
import subprocess
from pathlib import Path

import requests

AGENT_DIR = Path(__file__).parent
REPO_DIR = AGENT_DIR.parent
VICTIM_APP_DIR = REPO_DIR / "victim_app"
LOCAL_HEALTH_URL = "http://127.0.0.1:8000/health"

# "local": revert, push, run deploy.py, check 127.0.0.1 (your PC).
# "cloud": revert, push, let GitHub Actions deploy to ECS, check the new task's /health.
MODE = os.getenv("ROLLBACK_MODE", "local")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
REPO_PUSH_URL = os.getenv("REPO_PUSH_URL", "")
REGION = os.getenv("AWS_REGION", "ap-southeast-2")
ECS_CLUSTER = os.getenv("ECS_CLUSTER", "incident-triage")
ECS_SERVICE = os.getenv("ECS_SERVICE", "shop")
CLOUD_REPO_DIR = Path("/tmp/rollback-repo")
DEPLOY_WAIT_MINUTES = 12


def run(command, folder=REPO_DIR):
    """Run a command. Return (True if it worked, everything it printed).
    The GitHub token is hidden from the output, so it never ends up in Slack or logs."""
    result = subprocess.run(command, cwd=folder, capture_output=True, text=True, encoding="utf-8")
    output = (result.stdout + result.stderr).strip()
    if GITHUB_TOKEN:
        output = output.replace(GITHUB_TOKEN, "***")
    return result.returncode == 0, output


def wait_until_healthy(url, seconds=60):
    """Keep checking /health until it says ok, or give up after some seconds."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            response = requests.get(url, timeout=3)
            if response.status_code == 200 and response.json().get("status") == "ok":
                return True
        except requests.RequestException:
            pass   # the app is still starting, try again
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


# ---------- The 4 safety checks (same in both modes) ----------

def check_guards(commit, repo):
    """Return (blocked result or None, full commit ID)."""
    # Guard 1: the commit really exists
    ok, full_commit = run(["git", "rev-parse", "--verify", f"{commit}^{{commit}}"], repo)
    if not ok:
        return blocked("commit exists", f"{commit} is not a commit in this repository."), None

    # Guard 2: it changed the shop's code, and ONLY the shop's code
    ok, all_files = run(["git", "show", "--format=", "--name-only", commit], repo)
    changed_files = [line for line in all_files.splitlines() if line.strip()]
    shop_files = [path for path in changed_files if path.startswith("victim_app/")]
    other_files = [path for path in changed_files if not path.startswith("victim_app/")]
    if not shop_files:
        return blocked("only shop files",
                       f"{commit} did not change the shop (victim_app), so reverting it would fix nothing."), None
    if other_files:
        return blocked("only shop files",
                       f"{commit} also changed files outside the shop, and a revert would undo those too: "
                       f"{', '.join(other_files)}. A human should revert only the shop part by hand."), None

    # Guard 3: it hasn't been reverted already
    ok, reverted_by = run(["git", "log", "--format=%h %s", "--grep", f"This reverts commit {full_commit}"], repo)
    if reverted_by:
        return blocked("not already reverted", f"{commit} was already reverted by: {reverted_by}"), None

    # Guard 4: no uncommitted changes
    ok, uncommitted = run(["git", "status", "--porcelain"], repo)
    if uncommitted:
        return blocked("no uncommitted changes",
                       f"there are uncommitted changes, so nothing was touched:\n{uncommitted}"), None

    return None, full_commit


# ---------- Cloud helpers ----------

def cloud_repo():
    """A fresh, up-to-date clone that is allowed to push (uses the GitHub token)."""
    push_url = REPO_PUSH_URL.replace("https://", f"https://x-access-token:{GITHUB_TOKEN}@")
    if not CLOUD_REPO_DIR.exists():
        ok, output = run(["git", "clone", push_url, str(CLOUD_REPO_DIR)], Path("/tmp"))
        if not ok:
            return False, output
    for command in (["git", "fetch", "origin"],
                    ["git", "reset", "--hard", "origin/main"],
                    ["git", "clean", "-fd"]):
        ok, output = run(command, CLOUD_REPO_DIR)
        if not ok:
            return False, output
    return True, ""


def running_deploy(ecs):
    """Which commit the shop service is rolling out right now, and how far along it is."""
    from live_snapshot import image_commit
    service = ecs.describe_services(cluster=ECS_CLUSTER, services=[ECS_SERVICE])["services"][0]
    primary = next(d for d in service["deployments"] if d["status"] == "PRIMARY")
    task_definition = ecs.describe_task_definition(taskDefinition=primary["taskDefinition"])["taskDefinition"]
    # rolloutState: IN_PROGRESS while starting, COMPLETED when healthy, FAILED if it gave up
    return image_commit(task_definition), primary.get("rolloutState"), primary["taskDefinition"]


def wait_for_deploy(ecs, revert_commit):
    """Wait until GitHub Actions has deployed the revert and ECS says it is running."""
    deadline = time.time() + DEPLOY_WAIT_MINUTES * 60
    while time.time() < deadline:
        commit, state, _ = running_deploy(ecs)
        same_commit = commit.startswith(revert_commit) or revert_commit.startswith(commit)
        if same_commit and state == "COMPLETED":
            return "deployed"
        if same_commit and state == "FAILED":
            return "ecs failed"
        time.sleep(15)
    return "timed out"


def shop_private_ip(ecs):
    """The private address of the shop task that is running the newest version."""
    _, _, newest_task_definition = running_deploy(ecs)
    task_arns = ecs.list_tasks(cluster=ECS_CLUSTER, serviceName=ECS_SERVICE,
                               desiredStatus="RUNNING")["taskArns"]
    if not task_arns:
        return None
    for task in ecs.describe_tasks(cluster=ECS_CLUSTER, tasks=task_arns)["tasks"]:
        if task["taskDefinitionArn"] != newest_task_definition:
            continue
        for attachment in task.get("attachments", []):
            for detail in attachment.get("details", []):
                if detail["name"] == "privateIPv4Address":
                    return detail["value"]
    return None


# ---------- The rollback ----------

def perform_rollback(commit):
    """Revert one commit, push, deploy and check the shop is healthy.
    Returns a dictionary saying what happened and who stopped it (if anyone)."""
    done = []

    if MODE == "cloud":
        ok, output = cloud_repo()
        if not ok:
            return failed("git clone", "git", f"could not get the repo:\n{output}", done)
        repo = CLOUD_REPO_DIR
    else:
        repo = REPO_DIR

    # ---------- The 4 safety checks ----------
    refusal, full_commit = check_guards(commit, repo)
    if refusal:
        return refusal

    # ---------- Step 1: revert ----------
    ok, output = run(["git", "revert", "--no-edit", commit], repo)
    if not ok:
        run(["git", "revert", "--abort"], repo)   # undo the half-done revert
        return failed("git revert", "git", f"conflict, so the revert was undone:\n{output}", done)
    ok, revert_commit = run(["git", "rev-parse", "--short", "HEAD"], repo)
    done.append(f"Reverted {commit} with new commit {revert_commit}")

    # ---------- Step 2: push ----------
    ok, output = run(["git", "push", "origin", "HEAD:main"], repo)
    if not ok:
        return failed("git push", "git", f"push was rejected, so nothing was deployed:\n{output}", done)
    done.append("Pushed to GitHub")

    # ---------- Step 3 and 4 (local): run deploy.py, check 127.0.0.1 ----------
    if MODE != "cloud":
        ok, output = run([sys.executable, "deploy.py"], VICTIM_APP_DIR)
        if not ok:
            return failed("deploy", "deploy script", output[-1000:], done)
        done.append(f"Deployed {revert_commit}")
        if not wait_until_healthy(LOCAL_HEALTH_URL):
            return failed("health check", "health check",
                          "/health did not return ok within 60 seconds. The revert IS deployed, check the shop.",
                          done)
        done.append("Health check: ok")
        return succeeded(done)

    # ---------- Step 3 (cloud): GitHub Actions deploys the push to ECS ----------
    import boto3
    ecs = boto3.client("ecs", region_name=REGION)
    result = wait_for_deploy(ecs, revert_commit)
    if result == "timed out":
        return failed("deploy", "GitHub Actions deploy",
                      f"ECS was not running {revert_commit} after {DEPLOY_WAIT_MINUTES} minutes. "
                      "Check the 'Deploy shop' run in GitHub Actions.", done)
    if result == "ecs failed":
        return failed("deploy", "ECS", f"ECS could not start {revert_commit} (rollout FAILED).", done)
    done.append(f"GitHub Actions deployed {revert_commit} to ECS")

    # ---------- Step 4 (cloud): health check on the new task ----------
    ip = shop_private_ip(ecs)
    if not ip:
        return failed("health check", "health check", "could not find the new shop task's address.", done)
    if not wait_until_healthy(f"http://{ip}:8000/health"):
        return failed("health check", "health check",
                      "/health did not return ok within 60 seconds. The revert IS deployed, check the shop.",
                      done)
    done.append("Health check: ok")
    return succeeded(done)