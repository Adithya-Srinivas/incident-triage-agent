# check_keys.py
# Compares the keys in agent/.env with infra/terraform.tfvars, without printing them.

import os
from pathlib import Path
from dotenv import load_dotenv

AGENT_DIR = Path(__file__).parent
load_dotenv(AGENT_DIR / ".env", override=True)

# Read terraform.tfvars into a dictionary: name -> value (without the quotes)
tfvars = {}
for line in (AGENT_DIR.parent / "infra" / "terraform.tfvars").read_text(encoding="utf-8").splitlines():
    line = line.split("#")[0].strip()          # ignore comments
    if "=" not in line:
        continue
    name, value = line.split("=", 1)
    tfvars[name.strip()] = value.strip().strip('"')

for env_name in ["ANTHROPIC_API_KEY", "SENTRY_AUTH_TOKEN", "SLACK_BOT_TOKEN",
                 "SLACK_APP_TOKEN", "LANGSMITH_API_KEY"]:
    env_value = (os.getenv(env_name) or "").strip().strip('"')
    tf_value = tfvars.get(env_name.lower(), "")
    if not tf_value:
        result = "MISSING in terraform.tfvars"
    elif env_value == tf_value:
        result = "SAME"
    else:
        result = f"DIFFERENT (.env {len(env_value)} chars, tfvars {len(tf_value)} chars)"
    print(f"{env_name:20} {result}")