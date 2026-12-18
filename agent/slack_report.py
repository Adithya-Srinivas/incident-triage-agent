# slack_report.py
# Turns an IncidentReport into a Slack message (Block Kit)
# with Approve / Reject buttons, and posts it.

import os
from pathlib import Path

from dotenv import load_dotenv
from slack_sdk import WebClient

from report import IncidentReport

load_dotenv(Path(__file__).parent / ".env", override=True)

client = WebClient(token=os.getenv("SLACK_BOT_TOKEN"))
CHANNEL_ID = os.getenv("SLACK_CHANNEL_ID")


def bullet_list(items):
    """Turn a list of strings into Slack bullet lines."""
    if not items:
        return "_none_"
    return "\n".join(f"• {item}" for item in items)


def short(text, limit=2900):
    """Slack rejects a text section longer than 3000 characters."""
    return text if len(text) <= limit else text[:limit] + "…"


def build_report_blocks(report: IncidentReport, thread_id: str):
    """Build the Block Kit layout for one incident report."""
    blocks = [
        # Big title at the top
        {
            "type": "header",
            "text": {"type": "plain_text", "text": ":rotating_light: Incident report"},
        },
        # One-line summary
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": short(f"*{report.summary}*")},
        },
        # Small facts laid out in two columns
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Category*\n{report.category}"},
                {"type": "mrkdwn", "text": f"*Confidence*\n{report.confidence}"},
                {"type": "mrkdwn", "text": f"*Started at*\n{report.started_at}"},
                {"type": "mrkdwn", "text": f"*Suspect commit*\n{report.suspect_commit or 'none'}"},
            ],
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": short(f"*Root cause*\n{report.root_cause}")},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": short(
                    f"*Affected endpoints*\n{bullet_list(report.affected_endpoints)}\n\n"
                    f"*Healthy endpoints*\n{bullet_list(report.healthy_endpoints)}"
                ),
            },
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": short(f"*Evidence*\n{bullet_list(report.evidence)}")},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": short(f"*Recommended actions*\n{bullet_list(report.recommended_actions)}"),
            },
        },
        {"type": "divider"},
    ]

    # Only add the buttons when the agent proposes a rollback
    if report.should_roll_back and report.suspect_commit:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f":warning: *Roll back commit `{report.suspect_commit}`?* A human must decide.",
                },
            }
        )
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "action_id": "approve_rollback",   # name the click listener will use
                        "style": "primary",                 # green
                        "text": {"type": "plain_text", "text": "Approve rollback"},
                        "value": thread_id,                 # which paused run to resume
                        # Pop-up "are you sure?" before a risky action
                        "confirm": {
                            "title": {"type": "plain_text", "text": "Roll back?"},
                            "text": {
                                "type": "plain_text",
                                "text": f"This reverts {report.suspect_commit} and redeploys the shop.",
                            },
                            "confirm": {"type": "plain_text", "text": "Yes, roll back"},
                            "deny": {"type": "plain_text", "text": "Cancel"},
                        },
                    },
                    {
                        "type": "button",
                        "action_id": "reject_rollback",
                        "style": "danger",                  # red
                        "text": {"type": "plain_text", "text": "Reject"},
                        "value": thread_id,
                    },
                ],
            }
        )

    return blocks


def post_report(report: IncidentReport, thread_id: str):
    """Post the report to the incidents channel. Returns the message id (ts)."""
    response = client.chat_postMessage(
        channel=CHANNEL_ID,
        blocks=build_report_blocks(report, thread_id),
        # "text" is the plain fallback shown in phone notifications
        text=f"Incident report: {report.summary}",
    )
    return response["ts"]


# Quick test with a made-up report (no agent run, no API cost)
if __name__ == "__main__":
    sample = IncidentReport(
        summary="Order totals are wrong after the latest deploy",
        affected_endpoints=["POST /orders"],
        healthy_endpoints=["GET /listings", "GET /health"],
        started_at="2026-12-18 02:10 UTC",
        category="bad_deploy",
        root_cause="Commit 3428c62 removed tax from the order total.",
        caused_by_deploy=True,
        suspect_commit="3428c62",
        should_roll_back=True,
        evidence=["Errors start right after deploy d936a2b", "Diff of 3428c62 changes the total formula"],
        recommended_actions=["Roll back commit 3428c62 (needs human approval)"],
        confidence="high",
    )
    ts = post_report(sample, thread_id="test-thread-123")
    print("Posted report, message id:", ts)