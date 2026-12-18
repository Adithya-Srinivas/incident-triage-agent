import uuid
import operator
from typing import Annotated
from typing_extensions import TypedDict

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic
from langchain_core.runnables import RunnableConfig   # NEW: lets a node read its thread_id
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command

from report import IncidentReport
from slack_report import post_report                   # NEW: posts the report to Slack
from rollback import perform_rollback, to_text

from tools import (
    get_sentry_error,
    get_traffic_summary,
    search_logs,
    list_recent_deploys,
    get_commit_changes,
    read_code,
)

load_dotenv(override=True)

# Cheap, fast model for digging. Strong model for the final judgement.
INVESTIGATOR_MODEL = "anthropic:claude-haiku-5-5"
COORDINATOR_MODEL = ChatAnthropic(model="claude-sonnet-5-5")


# ---------- State ----------
class IncidentState(TypedDict):
    alert: str
    # Three investigators write here at the same time, so we need a reducer.
    # operator.add joins their lists together instead of overwriting.
    findings: Annotated[list[str], operator.add]
    report: IncidentReport | None
    slack_ts: str | None          # NEW: ID of the Slack message, so later replies go in its thread
    approval: str | None          # "approved" or "rejected", set by a human
    rollback_result: dict | None  # outcome, who stopped it, which step, what was done

# ---------- The three investigators (each is a small agent with its own tools) ----------

errors_agent = create_agent(
    model=INVESTIGATOR_MODEL,
    tools=[get_sentry_error, search_logs, read_code],
    system_prompt="""You investigate the ERRORS side of a production incident.
Find: the exact error, which endpoint, when it first appeared, and where in our code it is raised.
Use read_code to read the failing endpoint and the functions it calls, so you can say
which outside services (if any) the failing code depends on.
Always write times with their FULL date in UTC, like 2026-12-16T08:52:33. Never write a time without its date.
Report facts only, in under 150 words. Do not decide the root cause.""",
)

traffic_agent = create_agent(
    model=INVESTIGATOR_MODEL,
    tools=[get_traffic_summary, search_logs, read_code],
    system_prompt="""You investigate the TRAFFIC side of a production incident.
Find: which endpoints are failing or slow, which are healthy, the exact minute the problem started,
error rates, and response times before and during the problem.
For each affected endpoint, use read_code to see what it does and which functions or outside
services it calls. Compare it with the healthy endpoints: what does the broken one do that they don't?
Always write times with their FULL date in UTC, like 2026-12-16T08:52. Never write a time without its date.
Report facts only, in under 200 words. Do not decide the root cause.""",
)

changes_agent = create_agent(
    model=INVESTIGATOR_MODEL,
    tools=[list_recent_deploys, get_commit_changes],
    system_prompt="""You investigate WHAT CHANGED before a production incident.
List the recent deploys with their FULL date and time in UTC, like 2026-12-13T11:11:00.
Never write a time without its date.
For the 3 most recent deploys, read their code changes and summarise what each one changed
(which files and functions).
Report facts only, in under 200 words. You do not know when the incident started,
so do not decide whether a deploy caused it.""",
)


def ask_investigator(name, agent, alert):
    """Run one investigator agent on the alert and return its final message as a finding."""
    print(f"[{name}] started")
    result = agent.invoke({"messages": [{"role": "user", "content": alert}]})
    final_message = result["messages"][-1]
    print(f"[{name}] finished")
    return f"### {name}\n{final_message.text}"


# ---------- Nodes: investigation ----------

def errors_investigator(state: IncidentState):
    finding = ask_investigator("Errors investigator", errors_agent, state["alert"])
    return {"findings": [finding]}


def traffic_investigator(state: IncidentState):
    finding = ask_investigator("Traffic investigator", traffic_agent, state["alert"])
    return {"findings": [finding]}


def changes_investigator(state: IncidentState):
    finding = ask_investigator("Changes investigator", changes_agent, state["alert"])
    return {"findings": [finding]}


COORDINATOR_PROMPT = """You are the incident lead. Three investigators have looked at a production incident
from different angles. Combine their findings and decide the root cause.

Rules:
- Only blame a deploy if it happened shortly BEFORE the problem started
  AND its code changes are related to what is failing.
- When comparing times, always compare the FULL date and time, not just the time of day.
  If a finding gives a time without a date, treat its date as unknown. Do not assume it.
- If the evidence points outside our code (for example an external service), say so.
- Only set should_roll_back to true if a deploy caused it, and give its exact commit in suspect_commit.
- suspect_commit is the commit that will be REVERTED. It must be the shop change commit whose
  own code change contains the bug. A deploy can ship several shop changes, and the deploy commit
  may not contain the bug itself. If a deploy commit shipped the broken shop change, put the
  broken shop change commit in suspect_commit, NOT the deploy commit.

Evidence (be exact, a human will trust every word):
- Every claim in root_cause and evidence must be stated in the findings. Do not invent facts.
- Do not say something is "normal", "healthy" or "fine" unless an investigator actually checked it.
  If nobody checked something, either leave it out or say it was not checked.
- Keep each detail attached to the right thing. Never move a detail from one commit, endpoint
  or time to another.
- Do not widen a statement. If a finding says "on a cache miss", do not write "on every request".
- If you are inferring something (not directly observed), say "likely" and what it is based on."""


# Same model, but now it must answer by filling in an IncidentReport.
# method="json_schema" asks Claude for JSON matching the schema directly.
# (The default method, forced tool calling, is not supported on newer Claude models.)
STRUCTURED_COORDINATOR = COORDINATOR_MODEL.with_structured_output(IncidentReport, method="json_schema")


def coordinator(state: IncidentState):
    print("[Coordinator] combining findings")
    all_findings = "\n\n".join(state["findings"])
    report = STRUCTURED_COORDINATOR.invoke([
        {"role": "system", "content": COORDINATOR_PROMPT},
        {"role": "user", "content": f"Alert:\n{state['alert']}\n\nFindings:\n{all_findings}"},
    ])
    return {"report": report}


# ---------- NEW Node: post the report to Slack ----------

def post_to_slack(state: IncidentState, config: RunnableConfig):
    """Post the report to #incidents.

    This is its own node (not inside approval) because approval re-runs from the top
    on resume. Here it runs once, gets saved in the checkpoint, and never posts twice.
    """
    # The thread_id goes on the buttons, so a click knows which paused run to resume.
    thread_id = config["configurable"]["thread_id"]
    try:
        ts = post_report(state["report"], thread_id)
        print(f"[Slack] report posted (message {ts})")
        return {"slack_ts": ts}
    except Exception as error:
        # Slack being down must not lose the investigation. The report is still saved.
        print(f"[Slack] could not post: {error}")
        return {"slack_ts": None}


# ---------- Nodes: human approval and rollback ----------

def approval(state: IncidentState):
    """Pause the graph and wait for a human to approve or reject the rollback.

    Nothing risky happens in this node. On resume, LangGraph re-runs this node from the top,
    so any code before interrupt() would run twice.
    """
    report = state["report"]

    # interrupt() saves the graph and stops here. The dictionary is what the human sees.
    # It must be plain data (JSON), so we turn the report into a dictionary.
    decision = interrupt({
        "question": f"Roll back commit {report.suspect_commit}?",
        "report": report.model_dump(),
    })

    # When resumed, 'decision' is whatever was passed in Command(resume=...).
    return {"approval": decision}


def rollback(state: IncidentState):
    """Revert the approved commit, push, deploy and check health.

    perform_rollback() re-checks everything right now (the commit exists, only touches the shop,
    isn't already reverted, no uncommitted changes), because a lot can change while a human
    takes time to approve. It refuses instead of guessing.
    """
    commit = state["report"].suspect_commit
    print(f"[Rollback] starting for {commit}")
    result = perform_rollback(commit)
    print(f"[Rollback] {to_text(result)}")   # CHANGED: readable text instead of a raw dictionary
    return {"rollback_result": result}

# ---------- Routing ----------

def after_coordinator(state: IncidentState):
    """Only ask a human if the report proposes a rollback with a specific commit."""
    report = state["report"]
    if report.should_roll_back and report.suspect_commit:
        return "approval"
    return END


def after_approval(state: IncidentState):
    """Only roll back if the human said yes."""
    if state["approval"] == "approved":
        return "rollback"
    return END


# ---------- Build the graph ----------

def build_graph(checkpointer, for_eval=False):
    """Build the incident graph.

    for_eval=True stops right after the report: no Slack post, no approval pause, no rollback.
    Evals only score the diagnosis, and must never post to Slack or touch git.
    """
    builder = StateGraph(IncidentState)

    builder.add_node("errors_investigator", errors_investigator)
    builder.add_node("traffic_investigator", traffic_investigator)
    builder.add_node("changes_investigator", changes_investigator)
    builder.add_node("coordinator", coordinator)

    # Fan out: START goes to all three investigators at once.
    builder.add_edge(START, "errors_investigator")
    builder.add_edge(START, "traffic_investigator")
    builder.add_edge(START, "changes_investigator")

    # Fan in: the coordinator runs once, after all three have finished.
    builder.add_edge("errors_investigator", "coordinator")
    builder.add_edge("traffic_investigator", "coordinator")
    builder.add_edge("changes_investigator", "coordinator")

    if for_eval:
        # Eval mode: the report is the end.
        builder.add_edge("coordinator", END)
        return builder.compile(checkpointer=checkpointer)

    builder.add_node("post_to_slack", post_to_slack)
    builder.add_node("approval", approval)
    builder.add_node("rollback", rollback)

    # Every report goes to Slack first (with or without buttons).
    builder.add_edge("coordinator", "post_to_slack")

    # After posting: ask a human, or finish.
    builder.add_conditional_edges("post_to_slack", after_coordinator, ["approval", END])

    # After the human answers: roll back, or finish.
    builder.add_conditional_edges("approval", after_approval, ["rollback", END])

    builder.add_edge("rollback", END)

    # The checkpointer is what lets the graph pause and resume later.
    return builder.compile(checkpointer=checkpointer)


# ---------- Run it from the terminal ----------
# Everything below only runs with "python graph_agent.py", not when another file imports this one.

if __name__ == "__main__":
    import sys
    from tools import FIXTURE_DIR, FIXTURE_NAME
    from checkpointer import make_checkpointer

    graph = build_graph(make_checkpointer())

    # Two commands:
    #   python graph_agent.py start
    #   python graph_agent.py resume <thread_id> yes|no
    command = sys.argv[1] if len(sys.argv) > 1 else "start"

    if command == "start":
        # One thread per incident. The thread ID is how we find this run again later.
        thread_id = f"{FIXTURE_NAME}-{uuid.uuid4().hex[:8]}"
        config = {"configurable": {"thread_id": thread_id}}

        ALERT = (FIXTURE_DIR / "alert.txt").read_text(encoding="utf-8")
        print(f"Incident: {FIXTURE_NAME}   (thread {thread_id})")

        start_state = {"alert": ALERT, "findings": [], "report": None, "slack_ts": None,  # NEW
                       "approval": None, "rollback_result": None}
        result = graph.invoke(start_state, config=config, version="v2")

        report = result.value["report"]
        print("\n========== REPORT ==========")
        print(report.model_dump_json(indent=2))

        if result.interrupts:
            question = result.interrupts[0].value["question"]
            print("\n========== PAUSED: saved in Postgres, waiting for a human ==========")
            print(question)
            print("Approve or reject in Slack (next task), or from here:")   # NEW wording
            print(f"  python graph_agent.py resume {thread_id} yes")
            print(f"  python graph_agent.py resume {thread_id} no")
        else:
            print("\nNo rollback proposed. Nothing to approve.")

    elif command == "resume":
        thread_id = sys.argv[2]
        answer = sys.argv[3].lower()
        config = {"configurable": {"thread_id": thread_id}}

        # Load the saved run from Postgres and check it's really waiting for approval.
        snapshot = graph.get_state(config)
        if "approval" not in snapshot.next:
            print(f"Thread {thread_id} is not waiting for approval. Nothing to do.")
            sys.exit(1)

        print(f"Resuming {thread_id}. Proposed: {snapshot.values['report'].suspect_commit}")
        decision = "approved" if answer == "yes" else "rejected"

        # Resume the saved run. The investigation is NOT run again.
        result = graph.invoke(Command(resume=decision), config=config, version="v2")
        print(f"Human decision: {result.value['approval']}")
        if result.value["rollback_result"]:
            print(to_text(result.value["rollback_result"]))