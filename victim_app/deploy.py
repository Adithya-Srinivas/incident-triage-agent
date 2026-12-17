import os
import json
import subprocess
from datetime import datetime, timezone


def run(command):
    """Run a terminal command and return what it printed."""
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    return result.stdout.strip()


# 1. Refuse to deploy uncommitted changes.
#    Every deploy must match a real commit, or the release label would lie.
uncommitted = run(["git", "status", "--porcelain"])
if uncommitted:
    print("You have uncommitted changes. Commit them first, then deploy.")
    print(uncommitted)
    raise SystemExit(1)

# 2. Find the current commit, in short form (like a1b2c3d).
commit = run(["git", "rev-parse", "--short", "HEAD"])
message = run(["git", "log", "-1", "--pretty=%s"])

# 3. Find the last deployed commit, from our deploy history.
last_deployed = None
if os.path.exists("deploys.log"):
    with open("deploys.log") as file:
        lines = [line for line in file.read().splitlines() if line.strip()]
    if lines:
        last_deployed = json.loads(lines[-1])["commit"]

# 4. List every commit since the last deploy that changed the shop ("." = this folder).
#    A deploy ships ALL of them, not just the newest commit.
shop_changes = []
if last_deployed:
    log_output = run(["git", "log", "--pretty=%h|%s", f"{last_deployed}..HEAD", "--", "."])
    for line in log_output.splitlines():
        change_commit, change_message = line.split("|", 1)
        shop_changes.append({"commit": change_commit, "message": change_message})

print(f"Deploying commit {commit}: {message}")
for change in shop_changes:
    print(f"  ships shop change {change['commit']}: {change['message']}")

# 5. Rebuild and restart only the app container, with APP_VERSION set to the commit.
environment = os.environ.copy()
environment["APP_VERSION"] = commit
subprocess.run(["docker", "compose", "up", "-d", "--build", "app"], env=environment, check=True)

# 6. Write down the deploy, including every shop change it shipped.
record = {
    "time": datetime.now(timezone.utc).isoformat(),
    "commit": commit,
    "message": message,
    "shop_changes": shop_changes,
}
with open("deploys.log", "a") as file:
    file.write(json.dumps(record) + "\n")

print(f"Deployed {commit}. Check http://127.0.0.1:8000/health")