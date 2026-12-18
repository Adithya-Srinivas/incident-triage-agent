# slack_test.py
# Posts one test message to the incidents channel.
# If this works, the bot token and channel ID are correct.

import os
from pathlib import Path

from dotenv import load_dotenv
from slack_sdk import WebClient

# Load SLACK_BOT_TOKEN and SLACK_CHANNEL_ID from agent/.env
load_dotenv(Path(__file__).parent / ".env", override=True)

# WebClient talks to Slack's web API using the bot token (xoxb-)
client = WebClient(token=os.getenv("SLACK_BOT_TOKEN"))

# chat_postMessage = "post this text in this channel"
response = client.chat_postMessage(
    channel=os.getenv("SLACK_CHANNEL_ID"),
    text="Hello from the Incident Triage Agent :wave:",
)

# Slack replies with ok=True and a "ts" (the message's ID)
print("Posted:", response["ok"], "message id:", response["ts"])