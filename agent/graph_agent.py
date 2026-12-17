import operator
from typing import Annotated
from typing_extensions import TypedDict

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic
from langgraph.graph import StateGraph, START, END

from report import IncidentReport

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


# ---------- Nodes ----------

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
- Every claim must come from the findings. Do not invent facts.
- Only set should_roll_back to true if a deploy caused it, and give its exact commit in suspect_commit."""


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


# ---------- Build the graph ----------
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

builder.add_edge("coordinator", END)

graph = builder.compile()


# ---------- Run it ----------
from tools import FIXTURE_DIR, FIXTURE_NAME

# Each fixture has its own alert, like a real page from monitoring.
ALERT = (FIXTURE_DIR / "alert.txt").read_text(encoding="utf-8")
print(f"Incident: {FIXTURE_NAME}")
print(f"Alert: {ALERT}\n")

result = graph.invoke({"alert": ALERT, "findings": [], "report": None})
report = result["report"]

print("\n========== REPORT (as data) ==========")
print(report.model_dump_json(indent=2))

# Now CODE can make decisions from the report, no text searching needed.
print("\n========== WHAT CODE DECIDES ==========")
print(f"Category: {report.category}")
if report.should_roll_back:
    print(f"Proposed action: roll back commit {report.suspect_commit} (needs human approval)")
else:
    print("Proposed action: no rollback")