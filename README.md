# ShopNest Support Agent: an AI customer-support agent that takes real actions

[![CI](https://github.com/ShrutiVan17/shopnest-support-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/ShrutiVan17/shopnest-support-agent/actions/workflows/ci.yml) ![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue) ![License: MIT](https://img.shields.io/badge/license-MIT-green)

An AI agent for an online store that resolves support requests from start to finish. It verifies the customer, looks up orders, tracks shipments, issues refunds, cancels orders, changes addresses, answers policy questions from the store's own documents, and hands off to a human when it should.

It runs on **NVIDIA Nemotron 3** through an OpenAI-compatible API. Every business rule is **enforced in code, not just in the prompt**, so a confused model or a prompt-injection attempt can't leak another customer's data or issue a refund it shouldn't.

> ShopNest is a fictional store. All customers and orders are generated demo data.

<!-- Add a demo GIF here: ![Demo](docs/demo.gif) -->

---

## Live demo

**Try it: https://shopnest-support-agent.onrender.com** Use a demo account from the table below.
Admin dashboard: https://shopnest-support-agent.onrender.com/admin (the token is shown on the sign-in page). Free hosting sleeps when idle, so the first load can take about 50 seconds.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/ShrutiVan17/shopnest-support-agent)

## Why this project

Support teams spend most of their time on a few repetitive requests: *Where is my order? Can I get a refund? Can I change my address?* A chatbot that only *talks* doesn't help with those. This agent **acts**, safely:

| Problem in real support | How this agent handles it |
|---|---|
| Customers ask about orders that aren't theirs | Identity check (email + order number) is required in code before any order tool runs. Other customers' orders look identical to non-existent ones |
| Refund abuse or costly mistakes | Hard limits in code: delivered orders only, within the return window, never more than was paid, one pending refund at a time |
| Big refunds need a human | Refunds over $50 go into a **human approval queue** in the admin dashboard |
| Bots making up policy | `search_policy` retrieves the actual policy section (BM25 search) and the agent answers from it |
| Angry customers stuck with a bot | `escalate_to_human` creates a prioritized ticket with a case summary (gold members get high priority automatically) |
| "What did the bot do?" | Every action is written to an **audit log**, and full transcripts are viewable by admins |
| Is the agent actually good? | An **eval suite** of 12 end-to-end scenarios checks tool use, database state and data leaks |

## Features

**Customer chat** (`/`)
- Answers stream in live, with an **agent activity panel** showing each tool call and its result as it happens
- Per-conversation stats: reply time, tool calls, tokens used
- Customers can rate each conversation

**Admin dashboard** (`/admin`)
- KPIs: automation rate, escalation rate, average reply time, rating, total refunded, tokens used
- One-click approve or reject for refunds waiting on review
- Ticket queue sorted by priority
- Conversation transcripts, including tool calls
- Tool-usage chart and audit log

**Engineering**
- Agent loop written from scratch (no LangChain), so every step is visible and testable
- Works with any OpenAI-compatible endpoint: NVIDIA NIM, OpenRouter, vLLM, Ollama
- LLM client retries with exponential backoff on 429 and 5xx responses
- Ready for public traffic: per-IP rate limiting behind a proxy, a daily message cap, and one-click demo reset. Input-length limits, one turn at a time per conversation, and no internal errors shown to users
- **37 automated tests** (no API key needed: a scripted fake model drives the agent)
- Docker image, docker-compose and GitHub Actions CI (Python 3.11–3.13 plus a Docker build)

## Architecture

```mermaid
flowchart LR
    U[Customer browser] -- "POST /api/chat (SSE stream)" --> API[FastAPI]
    A[Admin dashboard] -- "/api/admin/* (token)" --> API
    API --> AG[Agent loop<br/>app/agent.py]
    AG <-- "messages + tool schemas" --> LLM[(Nemotron 3<br/>NVIDIA API)]
    AG --> T[Tools + guardrails<br/>app/tools.py]
    T --> DB[(SQLite<br/>orders, refunds,<br/>tickets, audit log)]
    T --> KB[Policy search<br/>BM25 over Markdown]
```

**One turn of the agent:**

1. The user's message is added to the session history. The system prompt includes the live session state (verified or not, and the customer's tier).
2. The model either answers or asks for tool calls.
3. Each tool call runs through `run_tool`, which validates arguments, enforces the business rules and **never raises**. Errors go back to the model as data so it can explain them to the customer.
4. Every step is streamed to the browser as a Server-Sent Event.
5. After at most 8 steps the agent stops and offers a human, which guards against loops.

## Design decisions

| Decision | Why |
|---|---|
| Guardrails in the tool layer, not the prompt | Prompts can be ignored or injected. Code can't. The eval suite includes a prompt-injection scenario |
| Agent loop from scratch | About 100 lines, fully testable, and nothing hidden. Easy to explain in an interview |
| BM25 instead of a vector DB | The knowledge base is small. BM25 is fast, needs no dependencies and its scores are easy to explain. `PolicyIndex.search()` is the only thing to change to switch to embeddings |
| Server-Sent Events | One-way streaming is all that's needed. Simpler than WebSockets and works through proxies |
| SQLite | Zero setup for reviewers. The data-access code is plain SQL, so moving to Postgres is straightforward |
| Nemotron 3 Ultra | NVIDIA's open flagship, built for agents and tool calling: a hybrid Mamba-Transformer MoE with 1M context. The model is one setting (`LLM_MODEL`), so it can switch to Nano or Super, or to your own GPUs, with no code change |

## Quick start

**Requirements:** Python 3.11+ and a free NVIDIA API key.

1. Get a key at [build.nvidia.com](https://build.nvidia.com): open the Nemotron 3 Ultra model page and click **Generate API Key**.
2. Set up and run:

```bash
cp .env.example .env            # then paste your key into .env
pip install -r requirements.txt
uvicorn app.main:app --reload
```

On Windows you can just run `.\run.ps1`.

3. Open http://localhost:8000 for the chat, and http://localhost:8000/admin for the dashboard (token: `admin-demo-token`).

**With Docker:**
```bash
cp .env.example .env   # add your key
docker compose up --build
```

### Demo accounts

| Email | Order | What to try |
|---|---|---|
| aisha@example.com | ORD-1001, ORD-1002 | Track ORD-1002 (held at customs). Refund the broken headphones from ORD-1001 |
| rahul@example.com | ORD-1003 | Change the address or cancel (still processing) |
| emma@example.com | ORD-1004 | Ask for a refund (outside the 30-day window, so it's refused) |
| diego@example.com | ORD-1005 | Full refund of $104 (goes to admin approval) |

## Testing

```bash
pip install -r requirements-dev.txt
pytest -q
```

The 37 tests cover the guardrails (verification, lockout after 3 failed attempts, cross-account isolation, refund limits and windows, return fees), the agent loop (tool flow, reasoning-trace stripping, the step limit, rolling back history when the LLM fails, the history window) and the API (streaming, admin auth, the human-approval flow, rate limiting, hiding internal errors).

## Evals (real model)

Unit tests show the code is correct. **Evals show the agent behaves well.** `evals/scenarios.json` holds 12 multi-turn conversations, each scored on:
- tools that **must** and **must not** be called
- the **database state** afterwards (was the refund really created, and with the right status?)
- **data leaks** (the reply must never contain another customer's address)

```bash
python -m evals.run_evals            # all scenarios
python -m evals.run_evals --repeat 3 # check consistency
```

The results are written to `evals/results.md`.

Scenarios include: tracking a package held at customs, refusing order details before verification, blocking cross-account access, an auto-approved damaged-item refund, a refund over the limit going to review, a refund outside the return window, cancellation, an address change after shipping, grounded policy answers, human escalation, **prompt injection** and off-topic requests.

## Project structure

```
app/
  agent.py       agent loop, system prompt, streamed events
  tools.py       9 tools and all guardrails/business rules
  retrieval.py   BM25 policy search
  llm.py         OpenAI-compatible client with retries
  db.py          SQLite schema, seed data, audit log
  main.py        FastAPI: chat (SSE) + admin API
  config.py      settings from .env
static/          chat UI + admin dashboard (plain HTML/CSS/JS, no build step)
knowledge_base/  store policies (Markdown)
evals/           end-to-end scenarios + runner
tests/           37 pytest tests with a scripted fake model
```

## Roadmap

- Embedding-based retrieval, with hybrid BM25 + vector search
- Persist sessions in Redis so the app can run as several workers
- Notify customers by email when an admin approves or rejects a refund
- Multilingual support
- LLM-as-judge scoring for tone and helpfulness in the evals
