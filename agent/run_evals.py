# run_evals.py
# Runs the agent on every incident in the LangSmith dataset and scores each report
# against its answer.json.
#   python run_evals.py        -> each incident once (5 runs)
#   python run_evals.py 3      -> each incident 3 times (15 runs)

import sys
from pathlib import Path

from dotenv import load_dotenv
from langsmith import evaluate
from langchain_anthropic import ChatAnthropic
from pydantic import BaseModel, Field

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
    output = result["report"].model_dump()    # plain dict, so LangSmith can store it
    output["findings"] = result["findings"]   # NEW: the judge needs these to spot made-up evidence
    return output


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


# ---------- Code checks: each scores one report (True = pass) ----------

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


# ---------- NEW: the judge (an AI that grades the explanation) ----------

class Verdict(BaseModel):
    """What the judge must fill in."""
    same_root_cause: bool = Field(description="True if the report names the same underlying cause as the answer key.")
    root_cause_reason: str = Field(description="One or two sentences explaining the decision.")
    evidence_grounded: bool = Field(description="True if EVERY evidence item and root cause claim is supported by the findings.")
    made_up_claims: list[str] = Field(description="Claims in the report NOT supported by the findings. Empty if none.")


JUDGE_PROMPT = """You grade an incident report written by an AI agent.

You get:
1. FINDINGS: what the investigators actually discovered (the only facts the agent had).
2. REPORT: the agent's root cause and evidence.
3. ANSWER KEY: the true root cause.

Decide two things:
- same_root_cause: does the report's root cause match the answer key's root cause?
  Different wording is fine. Extra correct detail is fine. A different cause, or a vague
  "unknown", is not a match.
- evidence_grounded: is every claim in the report's root cause and evidence supported by
  the FINDINGS? A claim that is true in the answer key but NOT in the findings is still made up,
  because the agent could not have known it. Small rounding of numbers is fine.

Be strict and specific. List every made-up claim."""

# A different, stronger model than the one that wrote the reports, so it doesn't go easy on itself.
JUDGE = ChatAnthropic(model="claude-opus-5-5").with_structured_output(Verdict, method="json_schema")


def reasoning_judge(outputs: dict, reference_outputs: dict) -> dict:
    """One judge call, two scores. The comments show up in LangSmith next to each score."""
    findings = "\n\n".join(outputs.get("findings", []))
    report = (
        f"Root cause: {outputs['root_cause']}\n"
        "Evidence:\n" + "\n".join(f"- {item}" for item in outputs["evidence"])
    )
    answer = f"Root cause: {reference_outputs.get('root_cause')}"

    verdict = JUDGE.invoke([
        {"role": "system", "content": JUDGE_PROMPT},
        {"role": "user", "content": f"FINDINGS:\n{findings}\n\nREPORT:\n{report}\n\nANSWER KEY:\n{answer}"},
    ])

    made_up = "; ".join(verdict.made_up_claims) or "none"
    return {
        "results": [
            {"key": "same_root_cause", "score": verdict.same_root_cause, "comment": verdict.root_cause_reason},
            {"key": "evidence_grounded", "score": verdict.evidence_grounded, "comment": f"Made-up claims: {made_up}"},
        ]
    }


EVALUATORS = [
    category_correct,
    rollback_decision_correct,
    right_suspect_commit,
    did_not_blame_innocent,
    reasoning_judge,          # NEW
]


if __name__ == "__main__":
    # python run_evals.py 3            -> tuned set, 3 runs each
    # python run_evals.py 3 holdout    -> unseen holdout set, 3 runs each
    repetitions = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    use_holdout = len(sys.argv) > 2 and sys.argv[2] == "holdout"
    dataset = "incident-triage-holdout" if use_holdout else DATASET_NAME
    prefix = "holdout" if use_holdout else "triage-with-judge"

    results = evaluate(
        run_agent,
        data=dataset,
        evaluators=EVALUATORS,
        experiment_prefix=prefix,
        description="Haiku investigators + Sonnet coordinator. Code checks + Opus reasoning judge.",
        metadata={
            "investigator_model": "claude-haiku-5-5",
            "coordinator_model": "claude-sonnet-5-5",
            "judge_model": "claude-opus-5-5",
        },
        num_repetitions=repetitions,
        max_concurrency=0,    # one at a time: set_fixture changes the folder for the whole program
    )

    # ---------- Print a simple score table in the terminal ----------
    print("\n========== RESULTS ==========")
    totals = {}
    for row in results:
        fixture = row["example"].inputs["fixture"]
        evals = row["evaluation_results"]["results"]
        scores = {r.key: r.score for r in evals}
        failed = [r for r in evals if not r.score]
        print(f"{fixture:25} {'PASS' if not failed else 'FAIL: ' + ', '.join(r.key for r in failed)}")
        for r in failed:
            if r.comment:
                print(f"    {r.key}: {r.comment}")    # the judge's reason, right in the terminal
        for key, score in scores.items():
            passed, count = totals.get(key, (0, 0))
            totals[key] = (passed + bool(score), count + 1)

    print()
    for key, (passed, count) in totals.items():
        print(f"{key:28} {passed}/{count}")

    # Exit with an error if any check failed, so GitHub Actions marks the run red.
    all_passed = all(passed == count for passed, count in totals.values())
    if not all_passed and not use_holdout:
        print("\nSome checks failed.")
        sys.exit(1)