# upload_dataset.py
# Uploads fixtures to two LangSmith datasets:
#   incident-triage-fixtures -> the incidents we tuned the prompts on
#   incident-triage-holdout  -> folders starting with "holdout_", never used for tuning
# Run it again any time you change an answer.json or add a fixture.

import json
from pathlib import Path

from dotenv import load_dotenv
from langsmith import Client

load_dotenv(Path(__file__).parent / ".env", override=True)

FIXTURES_DIR = Path(__file__).parent / "fixtures"
client = Client()   # reads LANGSMITH_API_KEY from the environment


def load_examples(holdout):
    """One example per fixture folder. holdout=True picks only folders starting with 'holdout_'."""
    examples = []
    for folder in sorted(FIXTURES_DIR.iterdir()):
        if folder.name.startswith("holdout_") != holdout:
            continue
        alert_file = folder / "alert.txt"
        answer_file = folder / "answer.json"
        if not (alert_file.exists() and answer_file.exists()):
            print(f"skipping {folder.name} (no alert.txt or answer.json)")
            continue
        examples.append({
            "inputs": {
                "fixture": folder.name,                              # which snapshot the tools read
                "alert": alert_file.read_text(encoding="utf-8"),     # what the agent is told
            },
            "outputs": json.loads(answer_file.read_text(encoding="utf-8")),   # the answer key
        })
        print(f"added {folder.name}")
    return examples


def upload(dataset_name, description, examples):
    """Start fresh each time, so the dataset always matches the files on disk."""
    if client.has_dataset(dataset_name=dataset_name):
        client.delete_dataset(dataset_name=dataset_name)
    dataset = client.create_dataset(dataset_name=dataset_name, description=description)
    client.create_examples(dataset_id=dataset.id, examples=examples)
    print(f"Uploaded {len(examples)} incidents to '{dataset_name}'.\n")


upload("incident-triage-fixtures",
       "Incidents used while building and tuning the agent.",
       load_examples(holdout=False))

upload("incident-triage-holdout",
       "Unseen incidents. Never tune prompts on these.",
       load_examples(holdout=True))