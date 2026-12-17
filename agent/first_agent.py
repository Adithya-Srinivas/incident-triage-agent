from dotenv import load_dotenv
from langchain.agents import create_agent

from tools import (
    get_sentry_error,
    get_traffic_summary,
    search_logs,
    list_recent_deploys,
    get_commit_changes,
)

load_dotenv(override=True)

# ---------- The agent's instructions ----------
SYSTEM_PROMPT = """You are an on-call engineer investigating a production incident
for an online shop (a FastAPI app with Postgres and Redis).

How to investigate:
1. Find out WHAT is failing and WHEN it started (Sentry error, traffic summary).
2. Find out WHERE: which endpoints are affected, and which are still fine.
3. Check WHAT CHANGED: compare the start time with recent deploys.
   Only blame a deploy if it happened shortly before the problem started
   AND its code changes are related to what is failing.
4. Back every claim with evidence from the tools. Do not guess.

When you are done, write your report with these headings:
Summary, Root cause, Evidence, Recommended action, Confidence (low, medium or high).
In Recommended action, only suggest a rollback if a deploy caused the problem."""

# ---------- The alert that wakes the agent up ----------
ALERT = """ALERT: The shop's error rate is high. Customers say checkout is failing.
Investigate and find the root cause."""

# ---------- Build the agent ----------
agent = create_agent(
    model="anthropic:claude-sonnet-5-5",
    tools=[
        get_sentry_error,
        get_traffic_summary,
        search_logs,
        list_recent_deploys,
        get_commit_changes,
    ],
    system_prompt=SYSTEM_PROMPT,
)

# ---------- Run it, and print each step as it happens ----------
inputs = {"messages": [{"role": "user", "content": ALERT}]}

for step in agent.stream(inputs, stream_mode="updates"):
    for node_name, update in step.items():
        if not update:
            continue
        for message in update["messages"]:
            if message.type == "ai":
                # The agent decided to call one or more tools.
                for tool_call in message.tool_calls:
                    print(f"\n[agent calls] {tool_call['name']} {tool_call['args']}")
                # The agent wrote text (thinking out loud, or the final report).
                if message.text:
                    print(f"\n[agent says]\n{message.text}")
            elif message.type == "tool":
                # A short preview of what the tool returned.
                print(f"[tool result] {message.text[:200]}...")