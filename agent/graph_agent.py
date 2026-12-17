import operator
from typing import Annotated
from typing_extensions import TypedDict

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic
from langgraph.graph import StateGraph, START, END

from tools import (
    get_sentry_error,
    get_traffic_summary,
    search_logs,
    list_recent_deploys,
    get_commit_changes,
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
    report: str


# ---------- The three investigators (each is a small agent with its own tools) ----------

errors_agent = create_agent(
    model=INVESTIGATOR_MODEL,
    tools=[get_sentry_error, search_logs],
    system_prompt="""You investigate the ERRORS side of a production incident.
Find: the exact error, which endpoint, when it first appeared (UTC), and where in our code it is raised.
Report facts only, in under 150 words. Do not decide the root cause.""",
)

traffic_agent = create_agent(
    model=INVESTIGATOR_MODEL,
    tools=[get_traffic_summary, search_logs],
    system_prompt="""You investigate the TRAFFIC side of a production incident.
Find: which endpoints are failing or slow, which are healthy, the exact minute the problem started (UTC),
error rates, and response times before and during the problem.
Report facts only, in under 150 words. Do not decide the root cause.""",
)

changes_agent = create_agent(
    model=INVESTIGATOR_MODEL,
    tools=[list_recent_deploys, get_commit_changes],
    system_prompt="""You investigate WHAT CHANGED before a production incident.
List the recent deploys with their times (UTC). For the 3 most recent deploys, read their code changes
and summarise what each one changed (which files and functions).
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
- If the evidence points outside our code (for example an external service), say so.
- Every claim must come from the findings. Do not invent facts.

Write the report with these headings:
Summary, Root cause, Evidence, Recommended action, Confidence (low, medium or high).
Only suggest a rollback if a deploy caused the problem, and name the exact commit."""


def coordinator(state: IncidentState):
    print("[Coordinator] combining findings")
    all_findings = "\n\n".join(state["findings"])
    response = COORDINATOR_MODEL.invoke([
        {"role": "system", "content": COORDINATOR_PROMPT},
        {"role": "user", "content": f"Alert:\n{state['alert']}\n\nFindings:\n{all_findings}"},
    ])
    return {"report": response.text}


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
ALERT = """ALERT: The shop's error rate is high. Customers say checkout is failing.
Investigate and find the root cause."""

result = graph.invoke({"alert": ALERT, "findings": [], "report": ""})

print("\n========== FINDINGS ==========")
for finding in result["findings"]:
    print(finding, "\n")

print("========== REPORT ==========")
print(result["report"])