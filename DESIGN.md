# Amber Computer — Design

An AI project engineer for construction: give it a job in plain English, it plans the work,
pulls context from scattered sources, calls specialists, asks before anything irreversible,
keeps going across simulated days, and survives restarts without repeating itself.

> **Core principle:** the LLM decides what *should* happen; the execution engine decides what is
> *allowed* to happen; the database remembers what *has* happened; the validator checks whether it
> *actually worked*.

## Decisions (agreed)

| Area | Decision |
|---|---|
| Orchestration | **LangGraph**: job graph with interrupts for approvals and event waits |
| State | **SQLite**: LangGraph `SqliteSaver` checkpoints + our own tables (jobs, tasks, actions, approvals, audit, events) |
| LLM | **Groq free tier**: `openai/gpt-oss-120b` for planning, replanning, validation and the compliance agent; `llama-3.1-8b-instant` for extraction and summaries (checked against Groq's live model list before coding) |
| Retrieval | Structured parsing for spreadsheets; **BM25 + local embeddings** (fastembed/ONNX, `bge-small`) for PDFs, minutes and email; every hit carries a source reference |
| Sample data | Generator script writes real `.xlsx` / `.pdf` files for "Project Alpha, 50 MW data center"; mailbox as JSON |
| Real vertical agent | **Technical Compliance**: spec vs vendor submittal, clause by clause, with evidence |
| Mock specialists | Vendor Discovery, Procurement, Schedule, Communication: deterministic and data-driven, same interface as the real one |
| Time | **Simulated project clock** + event injector (advance day, vendor reply, date slip, missing doc, tool failure, restart) |
| Approvals (backend enforced) | Sending email · placing orders / selecting vendor · editing trackers · any change to an already-approved action |
| Planning | Full task DAG upfront from the tool and specialist catalogue → **replan** after each task or event |
| Disagreement | Detect → re-run the specialist with the original evidence → still unresolved → escalate side by side to a human |
| UI | **Next.js + TypeScript**, live updates over **SSE**, actions over REST |
| Demo jobs | Late submittal chase · 480 V switchgear procurement · electrical delay investigation · an unseen job typed live |

## Architecture

```
Next.js workspace ──REST/SSE──► FastAPI
                                  │
                        ┌─────────┴──────────┐
                        │   Amber Conductor   │  LangGraph: plan → dispatch → validate → replan
                        └─────────┬──────────┘
        ┌──────────────┬──────────┼─────────────┬──────────────┐
     Planner     Context Engine  Tool Registry  Specialist     Approval Gate
   (gpt-oss)     (xlsx / BM25 /  (schema +      Registry       (policy in code,
                  embeddings)     permission)   (1 real + 4    not the LLM)
                                                 mock)
                        │
              Action Ledger (idempotency keys) ── Audit Log ── Event Bus + Sim Clock
                        │
                     SQLite
```

### Job lifecycle
1. **Understand**: the job text becomes a goal, constraints and the project it concerns.
2. **Plan**: the LLM gets the *catalogue* (tools + specialists with their input/output schemas) and returns a task DAG. No per-job workflow code.
3. **Execute**: tasks whose dependencies are done run. Each tool call is checked against its schema and permission level.
4. **Gate**: an `approval_required` action becomes an *approval request* and the graph interrupts. The exact approved payload is hashed; if the payload changes, it needs approval again.
5. **Wait**: tasks that depend on the outside world (vendor reply, document arrival) move to `WAITING` with a deadline on the simulated clock; a missed deadline triggers a replan (e.g. escalation).
6. **Validate**: specialist outputs must include evidence; the validator cross-checks them and detects conflicts.
7. **Replan**: after events or failures the planner patches the DAG, adding, cancelling or rewiring tasks.
8. **Report**: a final report where every claim links to its sources.

### Task states
`PENDING → READY → RUNNING → (WAITING | AWAITING_APPROVAL) → COMPLETED | FAILED | CANCELLED`

### Idempotency and recovery
- Every external action gets a deterministic key, e.g. `email:JOB-001:SUB-104:followup:1`.
- The ledger records `INTENDED`, then the action runs, then `DONE` is recorded. On restart, `INTENDED`-without-`DONE` is **reconciled** against the simulated outbox / PO system before any retry, so no double email or double order.
- On startup every non-terminal job resumes from its last LangGraph checkpoint, and the UI shows a "Recovered" summary (done / pending / waiting / duplicates prevented).

### Context and evidence
Each fact is stored as `{value, source, source_ref (sheet!range | page | email id), confidence}`.
Gaps are recorded explicitly as *missing* findings ("searched: register, mailbox, minutes; not found"),
never filled in by guessing.

## Layout
```
backend/
  app.py                 FastAPI: REST + SSE
  amber/graph.py         LangGraph conductor
  amber/planner.py       plan / replan (Groq)
  amber/validator.py     evidence and conflict checks
  amber/approvals.py     policy + approval requests
  amber/ledger.py        idempotent action ledger
  amber/clock.py         simulated clock + event bus
  amber/llm.py           Groq client, model routing, retry and rate-limit handling
  tools/                 registry + spreadsheet, docs, mail, schedule, tracker, PO tools
  specialists/           registry, technical_compliance (real), mocks
  context/               parsers, BM25 + embedding index
  db/                    SQLite schema + repository
data/project_alpha/      generated xlsx / pdf / mailbox + scenario event scripts
scripts/generate_data.py
frontend/                Next.js: Workspace, Jobs, Timeline, Approvals, Context, Event Injector
```

## Groq free-tier constraints
Rate limits are tight, so: few large structured calls rather than many chatty ones; JSON-mode
outputs; retries with backoff on 429; the 8B model for bulk extraction; cache LLM results per
(prompt hash) so restarts don't burn quota.
