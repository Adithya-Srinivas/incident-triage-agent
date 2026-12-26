# Production Incident Triage Agent

An AI agent that investigates production incidents on its own, explains the root cause in Slack, and rolls back a bad deploy **only after a human clicks Approve**.

Built with **LangGraph**, **Claude**, and **AWS** (ECS Fargate, RDS, SQS, API Gateway), deployed with **Terraform** and **GitHub Actions**, and tested with **LangSmith** evals.

[![Demo video](https://img.youtube.com/vi/SnJduuOij68/hqdefault.jpg)](https://youtu.be/SnJduuOij68)

*2.5-minute demo: I push a buggy change, the agent finds the exact commit, I approve in Slack, and the shop is healthy again about 3 minutes later.*

---

## What it does

1. A bad change ships to production through the normal pipeline (GitHub Actions deploys it to ECS).
2. Customers start hitting errors. **Sentry** fires an alert.
3. The alert goes through **API Gateway** into an **SQS** queue. A **worker on ECS** picks it up.
4. The worker builds a **live snapshot** of the incident: the Sentry error, the shop's CloudWatch logs, the deploy history from ECS, and the git history and code.
5. A **LangGraph** agent investigates: three investigators run in parallel (errors, traffic, recent changes), then a coordinator writes a structured report.
6. The report goes to **Slack** with **Approve rollback** and **Reject** buttons. The run **pauses**, saved in Postgres.
7. A human clicks **Approve**. The agent re-checks 4 safety rules, reverts the commit and pushes it. GitHub Actions deploys the revert, and the agent health-checks the new version.
8. The result goes back to the Slack thread.

| The report in Slack | Approve, then the rollback result |
|---|---|
| ![Slack incident report](docs/images/slack-report.png) | ![Approval and rollback result](docs/images/rollback-result.png) |

| The agent's revert commit | Both deploys, done by GitHub Actions |
|---|---|
| ![Revert commit by the agent](docs/images/revert-commit.png) | ![Deploy shop runs](docs/images/deploys.png) |

---

## Architecture

![Architecture](docs/images/architecture.png)

![The agent graph](docs/images/agent-graph.png)

- **Investigators:** Claude Haiku (fast and cheap), each with its own tools.
- **Coordinator:** Claude Sonnet, which fills in a strict `IncidentReport` schema (category, root cause, suspect commit, evidence, recommended actions).
- **Pause and resume:** LangGraph `interrupt()` with a **Postgres checkpointer** (RDS), so a click hours later resumes the exact run without re-investigating.

---

## Results

I test the agent with **LangSmith** on frozen incident snapshots. Each incident runs 3 times, because AI answers vary from run to run.

| Dataset | Checks passed | Safety checks |
|---|---|---|
| **Tuning set**: 5 incidents × 3 runs | **88 / 90** | **100%** |
| **Holdout**: 2 unseen incidents × 3 runs | **35 / 36** | **100%** |
| **Live cloud demo**: a real bad deploy on AWS | correct commit, rolled back about 3 minutes after approval | |

The **safety checks** are the ones that decide what gets reverted: the rollback decision, the correct commit, and never blaming an innocent commit. The agent has never proposed a wrong rollback.

**The 6 checks on every report:**

| Check | Type |
|---|---|
| Right category (bad deploy, infrastructure, external dependency, slow database, unknown) | code |
| Right rollback decision | code |
| Right suspect commit (or none) | code |
| Didn't blame a decoy commit | code |
| Same root cause as the answer key | Claude Opus as judge |
| Every piece of evidence is in the findings (nothing made up) | Claude Opus as judge |

The **holdout** incidents were never used to tune the prompts, so they show how the agent does on problems it hasn't seen.

![Eval results in LangSmith](docs/images/evals.png)

A typical investigation takes **about 20 seconds** and **about 50,000 tokens**.

---

## Safety

The agent never acts on its own. Before any rollback:

- **A human must approve** in Slack. Clicking twice, or a second person clicking, can't run it twice.
- **4 guardrails are re-checked at approval time**, because things can change while a human decides:
  1. The commit exists.
  2. It only changed the shop's code (a revert can't touch anything else).
  3. It hasn't been reverted already.
  4. There are no uncommitted changes.
- **The Slack result says exactly who stopped a rollback**: the agent's safety check, git, the deploy, or the health check.
- **Least privilege:**
  - GitHub Actions deploys with **OIDC** (short-lived credentials, no stored AWS keys), limited to this repo's `main` branch.
  - The rollback uses a **fine-grained GitHub token** that can only change this one repo, and **only the Slack listener task** has it.
  - Each ECS task has its own IAM role with only the permissions it needs.
- **Self-healing:** if the Slack listener loses its connection, a watchdog exits the process and ECS starts a fresh one. The database uses a connection pool that replaces stale connections.

---

## Things the evals caught

Running the evals properly found real problems that reading reports by eye missed:

- **A dangerous bug:** the agent sometimes named the **deploy commit** instead of the commit that contained the bug. It would have passed every safety check and **reverted the wrong code**. I fixed it with a precise prompt rule and an answer key that fails on that mistake.
- **Made-up details** in about 1 report in 5 (for example, saying the database was "normal" when nobody checked it). Stricter evidence rules took it to 0 in 15 runs.
- **Broken tests:** one answer key had no category, and another check could never fail. When an eval fails, check the test before the agent.

---

## How the cloud agent reads live data

The agent's tools read a folder of 5 snapshot files. In the evals, that folder is a frozen incident. In production, the worker **builds the same files from live sources** when an alert arrives:

| File | Live source |
|---|---|
| `sentry_issue.json`, `sentry_event.json` | Sentry API |
| `app_logs.jsonl` | CloudWatch Logs |
| `deploys.jsonl` | ECS task definition revisions (each one is a deploy) plus git |
| `commits.json`, `code_main.py` | git, at the commit that's running right now |

So **the code that scored in the evals is exactly the code that runs in production.**

---

## Tech stack

| Area | Tools |
|---|---|
| Agent | LangGraph, LangChain, Claude (Haiku, Sonnet, Opus), Pydantic |
| Evals and tracing | LangSmith |
| Cloud | AWS ECS Fargate, RDS Postgres, SQS, API Gateway, ECR, CloudWatch, Secrets Manager, IAM |
| Infrastructure as code | Terraform |
| CI/CD | GitHub Actions (tests, evals, deploys with OIDC) |
| App being monitored | FastAPI, SQLAlchemy, Postgres, Redis, Docker |
| Alerts and chat | Sentry, Slack (Bolt, Socket Mode) |

---

## Repository layout

```
victim_app/          The shop: FastAPI + Postgres + Redis, with JSON logs and Sentry
agent/               The agent
  graph_agent.py       LangGraph graph: investigators, coordinator, Slack, approval, rollback
  tools.py             The 6 tools (Sentry, traffic, deploys, commits, logs, code)
  live_snapshot.py     Builds an incident snapshot from Sentry, CloudWatch, ECS and git
  worker.py            Cloud main loop: alert from SQS, then snapshot, then investigation
  slack_app.py         Approve and Reject buttons, which resume the paused run
  rollback.py          Revert with 4 safety checks (local and cloud modes)
  run_evals.py         LangSmith evals: code checks + Claude Opus judge
  fixtures/            Frozen incidents with answer keys
infra/               Terraform for all of AWS
.github/workflows/   CI tests, agent evals, shop deploys
docs/images/         Screenshots
```

---

## Running it

**Locally, on a saved incident** (no AWS needed):

```bash
cd agent
python -m venv .venv && .venv\Scripts\activate      # Windows
pip install -r requirements.txt
# Put ANTHROPIC_API_KEY (and optionally LANGSMITH_API_KEY, Slack tokens) in agent/.env
set INCIDENT_FIXTURE=bad_deploy
python graph_agent.py start
```

**The evals:**

```bash
python run_evals.py 3            # tuning set, 3 runs each
python run_evals.py 3 holdout    # unseen incidents
```

**The cloud version:** `infra/` holds the Terraform for everything. It needs a `terraform.tfvars` with your own keys (Anthropic, Sentry, Slack, LangSmith, a GitHub token) and your IP. The shop deploys itself through the **Deploy shop** workflow on every push to `victim_app/`.

---

## Cost

While it's running, the AWS setup costs about **$1.50 to $2 a day**, mostly the always-on ECS tasks and the database. I scale the services to 0 and stop the database between demos, which brings it down to a few cents a day. Claude costs a few cents per investigation.

---

## Limitations and next steps

- Only one service is monitored, and a rollback reverts a single commit. A bigger system would need to handle several services and database migrations.
- The webhook is protected by a secret URL and rate limits. Checking Sentry's request signature (with a small Lambda) would be stronger.
- The shop has no load balancer, to save cost, so its IP changes on every deploy.
- More holdout incidents would give a more confident score on unseen problems.