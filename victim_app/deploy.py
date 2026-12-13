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
print(f"Deploying commit {commit}: {message}")

# 3. Rebuild and restart only the app container, with APP_VERSION set to the commit.
environment = os.environ.copy()
environment["APP_VERSION"] = commit
subprocess.run(["docker", "compose", "up", "-d", "--build", "app"], env=environment, check=True)

# 4. Write down the deploy, so we have a history of what went out and when.
record = {
    "time": datetime.now(timezone.utc).isoformat(),
    "commit": commit,
    "message": message,
}
with open("deploys.log", "a") as file:
    file.write(json.dumps(record) + "\n")

print(f"Deployed {commit}. Check http://127.0.0.1:8000/health")