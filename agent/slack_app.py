# slack_app.py
# Listens for Approve / Reject clicks in Slack and resumes the paused graph.
# Run it and leave it running:  python slack_app.py

import os
import threading
from pathlib import Path

from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from langgraph.types import Command

from graph_agent import build_graph
from checkpointer import make_checkpointer

load_dotenv(Path(__file__).parent / ".env", override=True)

# Bolt app, using the bot token (xoxb-) to post and edit messages
app = App(token=os.environ["SLACK_BOT_TOKEN"])

# Same graph + same Postgres checkpointer as graph_agent.py,
# so it can load runs that were paused by "python graph_agent.py start".
graph = build_graph(make_checkpointer())

# Only one decision at a time. Stops two fast clicks from both resuming the same run,
# and means only one rollback can run at once.
decision_lock = threading.Lock()


def remove_buttons(blocks, note):
    """Return the message blocks without the buttons, plus a note saying who decided."""
    kept = [block for block in blocks if block["type"] != "actions"]
    kept.append({"type": "context", "elements": [{"type": "mrkdwn", "text": note}]})
    return kept


def format_rollback(result):
    """Turn the rollback result into a Slack message that says clearly who stopped it."""
    # Slack rejects very long messages, so keep git/deploy output short
    reason = (result["reason"] or "")[:1500]
    done_lines = "\n".join(f"• {step}" for step in result["done"])

    if result["outcome"] == "done":
        return f":white_check_mark: *Rolled back*\n{done_lines}"

    if result["outcome"] == "blocked":
        return (
            f":shield: *Blocked by the agent's safety check* ({result['step']})\n"
            f"```{reason}```\n"
            f"_Nothing was changed._"
        )

    # outcome == "failed"
    text = f":x: *Failed at: {result['step']}* (stopped by {result['stopped_by']})\n```{reason}```"
    if done_lines:
        text += f"\n*Already done before it failed:*\n{done_lines}"
    else:
        text += "\n_Nothing was changed._"
    return text


def handle_decision(body, client, decision):
    """Shared code for both buttons. decision is "approved" or "rejected"."""
    thread_id = body["actions"][0]["value"]     # we put the thread_id on the button
    user_id = body["user"]["id"]                # who clicked
    channel_id = body["channel"]["id"]
    message = body["message"]                   # the report message the button is on
    message_ts = message["ts"]

    with decision_lock:
        config = {"configurable": {"thread_id": thread_id}}

        # Is this run still waiting for a human? (It might already be decided.)
        snapshot = graph.get_state(config)
        if "approval" not in snapshot.next:
            # Remove the stale buttons so nobody clicks them again.
            client.chat_update(
                channel=channel_id,
                ts=message_ts,
                blocks=remove_buttons(message["blocks"], ":information_source: No longer waiting for a decision"),
                text="No longer waiting for a decision",
            )
            client.chat_postMessage(
                channel=channel_id,
                thread_ts=message_ts,
                text=f"<@{user_id}> this incident was already decided. Nothing to do.",
            )
            return

        # Replace the buttons first, so nobody else can click while we work.
        icon = ":white_check_mark:" if decision == "approved" else ":x:"
        client.chat_update(
            channel=channel_id,
            ts=message_ts,
            blocks=remove_buttons(message["blocks"], f"{icon} {decision.capitalize()} by <@{user_id}>"),
            text=f"Rollback {decision}",
        )

        if decision == "approved":
            client.chat_postMessage(
                channel=channel_id,
                thread_ts=message_ts,
                text=":hourglass_flowing_sand: Running safety checks, then rolling back. This can take a minute…",
            )

        # Resume the paused graph. The investigation is NOT run again.
        result = graph.invoke(Command(resume=decision), config=config, version="v2")

        # Reply under the report with what happened.
        if decision == "approved":
            text = format_rollback(result.value["rollback_result"])
        else:
            text = f"Rollback rejected by <@{user_id}>. No changes were made."
        client.chat_postMessage(channel=channel_id, thread_ts=message_ts, text=text)


# action_id must match the button's "action_id" in slack_report.py
@app.action("approve_rollback")
def on_approve(ack, body, client):
    ack()   # tell Slack "got it" within 3 seconds; the slow work happens after
    handle_decision(body, client, "approved")


@app.action("reject_rollback")
def on_reject(ack, body, client):
    ack()
    handle_decision(body, client, "rejected")


if __name__ == "__main__":
    import time

    handler = SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])

    # ---------- Watchdog ----------
    # If the Slack connection keeps failing, exit on purpose. ECS then starts a fresh listener.
    errors = {"count": 0, "first": None}

    def count_error(error):
        if errors["count"] == 0:
            errors["first"] = time.time()
        errors["count"] += 1

    def reset_errors(message):
        errors["count"] = 0          # any message from Slack = the connection works

    handler.client.on_error_listeners.append(count_error)
    handler.client.on_message_listeners.append(reset_errors)

    handler.connect()                # connect without blocking, so the loop below can watch it
    print("Listening for Slack button clicks… (Ctrl+C to stop)")

    while True:
        time.sleep(30)
        broken_for = time.time() - errors["first"] if errors["count"] else 0
        if errors["count"] >= 5 and broken_for > 120:
            print(f"Slack connection broken for {int(broken_for)}s ({errors['count']} errors). "
                  "Exiting so ECS starts a fresh listener.")
            os._exit(1)              # stop the whole process, including Slack's background threads