# Amber Computer: an autonomous project engineer for construction

Give Amber a job in plain English. It plans the steps, pulls context from scattered project
sources, calls specialist agents, asks before anything irreversible, keeps the job open across
simulated days, and picks up after a crash without repeating itself. See [DESIGN.md](DESIGN.md)
for the architecture and the decisions behind it.

## Run it

1. Put your Groq key in `.env` at the project root:
   ```
   GROQ_API_KEY=gsk_...
   ```
2. Backend (FastAPI on :8000, under a supervisor that restarts it after crashes):
   ```bash
   bash scripts/run_backend.sh
   ```
3. Frontend (Next.js on :3000):
   ```bash
   npm --prefix frontend run build && npm --prefix frontend run start
   ```
4. Open http://localhost:3000

First-time setup, if `.venv` is missing (this machine has no `python3-venv`, so pip installs into a pip-less venv):
```bash
python3 -m venv --without-pip .venv && pip3 --python .venv/bin/python install fastapi "uvicorn[standard]" groq langgraph langgraph-checkpoint-sqlite openpyxl reportlab pypdf rank-bm25 fastembed python-dotenv pydantic
```
```bash
npm --prefix frontend install
```

Offline tests (no Groq calls; includes a real process kill mid-action):
```bash
.venv/bin/python -m tests.test_core
```

## Models (Groq free tier)

| Role | Default preference list | Used for |
|---|---|---|
| reason | `openai/gpt-oss-120b`, `llama-3.3-70b-versatile`, `openai/gpt-oss-20b` | planning, replanning, Technical Compliance agent, report |
| worker | `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `llama-3.3-70b-versatile` | per-step tool-calling loop |
| fast | `llama-3.1-8b-instant`, `openai/gpt-oss-20b` | reserved for cheap extraction |

At startup the list is filtered to the models Groq actually serves your key. On a 429 the
client cools that model down and falls through to the next one (each model has its own
per-minute token budget). Override with `AMBER_REASON_MODELS`, `AMBER_WORKER_MODELS` or `AMBER_FAST_MODELS`
(comma-separated). Responses are cached in SQLite, so replays after a restart cost nothing.

## Demo script

| # | Do this | What it shows |
|---|---|---|
| 1 | Hand over: *"Chase every submittal more than a week late, update the submittal log as vendors reply, and tell me which ones put the schedule at risk."* | Planning from the catalogue (no per-job workflow code); messy data: SUB-108's due date is only in the OAC minutes, SUB-109's vendor name is misspelled |
| 2 | Approvals tab: approve some emails, edit one, reject one with a note | The backend-enforced approval gate; a note on reject triggers a replan |
| 3 | `+1 day` a few times | Halden's reply (with a delivery slip) resolves a wait, then replan, register update (approval), schedule impact; silent vendors time out, then escalation |
| 4 | Resilience → *Crash right after the next external action*, then approve an email | The process dies after sending but before recording; on restart the ledger reconciles with the outbox, so the email is never sent twice |
| 5 | Hand over: *"Get the 480V switchgear package ordered by 2027-03-15 within a budget of $500,000."* | Conductor: vendor discovery, bid leveling, the real Technical Compliance agent (Voltline's 50 kA vs 65 kA spec), schedule check (Northstar must be ordered by 03-12). Specialists disagree, get reassessed with evidence, and the result is resolved or escalated; the PO waits for approval |
| 6 | Hand over: *"Investigate why ELEC-200 is delayed and prepare a recovery plan."* then advance to day 3 | Root cause from daily reports, PO-2041 and RFI-017; the RFI answer arriving later wakes the job |
| 7 | Hand over something new, e.g. the weekly owner progress report | Generalisation: same engine, new plan |
| 8 | Resilience → *Outage* / *Crash now* at any point | Retries, failed step, then replan/retry; restart, recovery banner, no repeated actions |

## Layout
```
backend/    FastAPI app, Amber core (amber/), tools, specialists, retrieval (context/)
frontend/   Next.js workspace (jobs, plan, approvals, world/events, context, audit)
data/       generated Project Alpha environment (xlsx / pdf / mailbox / scenario)
scripts/    generate_data.py, run_backend.sh
tests/      offline tests of approvals, dedup, crash reconciliation, waits, disagreements
state/      SQLite databases + embedding model cache (created at runtime)
```
