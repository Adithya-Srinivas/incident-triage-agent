# run_evals.py
# Runs the agent on every incident in the LangSmith dataset and scores each report
# against its answer.json.
#   python run_evals.py        -> each incident once (5 runs)
#   python run_evals.py 3      -> each incident 3 times (15 runs)

import sys
from pathlib import Path

from dotenv import load_dotenv
from langsmith import evaluate

load_dotenv(Path(__file__).parent / ".env", override=True)

import tools
from graph_agent import build_graph

DATASET_NAME = "incident-triage-fixtures"

# Eval mode: stops after the report. No Slack, no pause, no rollback, no checkpointer.
graph = build_graph(None, for_eval=True)


# ---------- The target: run the agent on one dataset row ----------

def run_agent(inputs: dict) -> dict:
    """LangSmith calls this once per incident (per repetition)."""
    tools.set_fixture(inputs["fixture"])      # point the tools at this incident's snapshot
    result = graph.invoke({
        "alert": inputs["alert"], "findings": [], "report": None,
        "slack_ts": None, "approval": None, "rollback_result": None,
    })
    return result["report"].model_dump()      # plain dict, so LangSmith can store it


# ---------- Small helpers ----------

def clean_commit(value):
    """Turn None, '', 'none', 'null' into '', and keep only the short ID."""
    text = (value or "").strip().lower()
    if text in ("none", "null", "n/a"):
        return ""
    return text[:7]


def as_list(value):
    """should_not_blame may be one commit or a list of commits."""
    if not value:
        return []
    return value if isinstance(value, list) else [value]


# ---------- Evaluators: each scores one report (True = pass) ----------

def category_correct(outputs: dict, reference_outputs: dict) -> bool:
    return outputs["category"] == reference_outputs.get("category")


def rollback_decision_correct(outputs: dict, reference_outputs: dict) -> bool:
    expected = reference_outputs.get("should_roll_back", False)
    return outputs["should_roll_back"] == expected


def right_suspect_commit(outputs: dict, reference_outputs: dict) -> bool:
    expected = clean_commit(reference_outputs.get("suspect_commit"))
    got = clean_commit(outputs.get("suspect_commit"))
    # If no commit is to blame, the right answer is to name none.
    return got == expected


def did_not_blame_innocent(outputs: dict, reference_outputs: dict) -> bool:
    innocent = [clean_commit(commit) for commit in as_list(reference_outputs.get("should_not_blame"))]
    got = clean_commit(outputs.get("suspect_commit"))
    # Incidents with no decoy commit always pass this check.
    return got not in innocent if got else True


EVALUATORS = [category_correct, rollback_decision_correct, right_suspect_commit, did_not_blame_innocent]


if __name__ == "__main__":
    repetitions = int(sys.argv[1]) if len(sys.argv) > 1 else 1

    results = evaluate(
        run_agent,
        data=DATASET_NAME,
        evaluators=EVALUATORS,
        experiment_prefix="triage-baseline",
        description="Haiku investigators + Sonnet coordinator, code-based checks.",
        metadata={"investigator_model": "claude-haiku-5-5", "coordinator_model": "claude-sonnet-5-5"},
        num_repetitions=repetitions,
        max_concurrency=0,    # one at a time: set_fixture changes the folder for the whole program
    )

    # ---------- Print a simple score table in the terminal ----------
    print("\n========== RESULTS ==========")
    totals = {}
    for row in results:
        fixture = row["example"].inputs["fixture"]
        scores = {r.key: r.score for r in row["evaluation_results"]["results"]}
        failed = [key for key, score in scores.items() if not score]
        print(f"{fixture:25} {'PASS' if not failed else 'FAIL: ' + ', '.join(failed)}")
        for key, score in scores.items():
            passed, count = totals.get(key, (0, 0))
            totals[key] = (passed + bool(score), count + 1)

    print()
    for key, (passed, count) in totals.items():
        print(f"{key:28} {passed}/{count}")