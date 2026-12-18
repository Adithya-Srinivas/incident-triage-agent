# upload_dataset.py
# Uploads every fixture as one row of a LangSmith dataset:
#   input  = which fixture + its alert text
#   output = its answer.json (the answer key)
# Run it again any time you change an answer.json or add a fixture.

import json
from pathlib import Path

from dotenv import load_dotenv
from langsmith import Client

load_dotenv(Path(__file__).parent / ".env", override=True)

DATASET_NAME = "incident-triage-fixtures"
FIXTURES_DIR = Path(__file__).parent / "fixtures"

client = Client()   # reads LANGSMITH_API_KEY from the environment

# Collect one example per fixture folder
examples = []
for folder in sorted(FIXTURES_DIR.iterdir()):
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

# Start fresh each time, so the dataset always matches the files on disk
if client.has_dataset(dataset_name=DATASET_NAME):
    client.delete_dataset(dataset_name=DATASET_NAME)

dataset = client.create_dataset(
    dataset_name=DATASET_NAME,
    description="Frozen production incidents with the correct diagnosis for each.",
)
client.create_examples(dataset_id=dataset.id, examples=examples)

print(f"\nUploaded {len(examples)} incidents to dataset '{DATASET_NAME}'.")