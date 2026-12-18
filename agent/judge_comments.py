# judge_comments.py
# Prints the judge's comment for every failed evidence_grounded score in one experiment.
#   python judge_comments.py triage-with-judge-5aa08e2d

import sys
from pathlib import Path

from dotenv import load_dotenv
from langsmith import Client

load_dotenv(Path(__file__).parent / ".env", override=True)
client = Client()

experiment = sys.argv[1]

# Each top-level run in the experiment = one agent run on one incident.
runs = list(client.list_runs(project_name=experiment, is_root=True))


def fixture_name(run):
    """The incident name is in the run's inputs (sometimes one level down)."""
    inputs = run.inputs or {}
    return inputs.get("fixture") or inputs.get("inputs", {}).get("fixture", "?")


fixture_of = {run.id: fixture_name(run) for run in runs}

# Feedback = the scores and comments the evaluators attached to each run.
for feedback in client.list_feedback(run_ids=list(fixture_of), feedback_key=["evidence_grounded"]):
    if not feedback.score:
        print(f"\n{fixture_of.get(feedback.run_id)}:")
        print(f"  {feedback.comment}")