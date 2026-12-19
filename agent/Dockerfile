# Agent image: used for both the worker and the Slack listener.
FROM python:3.12-slim

# git: the live snapshot reads git history, and the worker clones the repo.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Print logs straight away (so they show up in CloudWatch without delay).
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Install packages first: this layer is reused when only the code changes (faster builds).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Then the code.
COPY . .

# Don't run as the all-powerful root user.
RUN useradd --create-home agent
USER agent

# Default: the worker. The Slack listener's ECS task overrides this with "python slack_app.py".
CMD ["python", "worker.py"]