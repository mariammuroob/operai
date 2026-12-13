# Magure inventory purchasing copilot

I built this as a small portfolio proof of concept for Magure, the company behind MagOneAI. It uses synthetic inventory, supplier, quote, and purchasing data to test a bounded agentic workflow and compare a baseline agent with an optimised agent. It is not production-ready, was not built for or requested by any specific Magure customer, and has no real ERP integration.

## Why I built this for Magure

Before preparing this project, I spoke with two engineers from Magure's team. I treated their advice as requirements and used the implementation and tests below to make each one visible.

| Advice I received | What I built | Where to see it | Evidence |
|---|---|---|---|
| Engineer 1: autonomous agentic AI | The LLM selects and executes business tools inside a bounded tool-calling loop. | `agent.py`, `optimized_agent.py` | Tool calls are schema-validated and the loop has a maximum iteration count. |
| Engineer 1: multi-step ERP tasks | A workflow that reads inventory, selects suppliers, prepares a purchase plan, and validates it before approval. | `tools.py`, `policies.py`, `tests/` | Deterministic tests cover planning, supplier rules, validation, approval, and idempotency. |
| Engineer 1: easy for non-technical users | A plain-English Streamlit copilot with technical details hidden by default. | `app.py` | The UI exposes suggested requests and a â€œShow technical detailsâ€ toggle. |
| Engineer 1: MagOneAI is the current focus | I mapped the project to MagOneAI concepts in section 5. | Section 5 | This is a mapping only; I did not integrate with MagOneAI. |
| Engineer 2: optimisation matters in real applications | Baseline and optimised agents use the same model, synthetic data, and benchmark scenarios. | `benchmark.py`, `results/benchmark_summary.csv` | The checked-in summary reports both modes on the same pilot. |
| Engineer 2: reduce API calls | A grouped `get_restocking_context` tool combines the main restocking reads. | `optimized_agent.py` | The raw benchmark trace shows the grouped tool on the main restocking scenario. |
| Engineer 2: reduce token usage | Optimised mode returns compact tool payloads rather than the baseline's full JSON payloads. | `optimized_agent.py`, `agent.py` | The pilot reports lower aggregate input tokens for optimised mode. |
| Engineer 2: cache hits | A supplier-quote cache is implemented with invalidation tests. | `cache.py`, `tests/test_optimized.py` | The checked-in pilot was cold-cache, so cache-hit performance was not benchmarked. |
| Engineer 2: backend and frontend experience | Python backend, SQLite ERP fixture, and Streamlit UI. | `database.py`, `tools.py`, `app.py` | The application, CLI, tests, and database seed are all in this repository. |

## How I think about the design

### The model interprets; Python enforces

The LLM understands the request and chooses from a small set of tools. Python decides what is allowed: budget, approved suppliers, quote availability, priority, quantities, and validation. Customers need this separation because a fluent model response is not an acceptable control for money, inventory, or supplier policy.

### Approval belongs to the application

Human approval is application-only and is never exposed as an LLM tool. A prepared plan is stored server-side; approval is idempotent and revalidates current quotes and supplier approval before creating one purchase order.

### Tools are deliberately narrow

The model never supplies database paths or arbitrary SQL. The agent can call only the explicit allowlist in `agent.py`, while the Python functions in `tools.py` own database access and policy checks.

### The UI reads the stored plan

The UI displays amounts and line items from the stored `PurchasePlan`, not from the model's chat text. That keeps the proposed spend, remaining budget, validation result, and approval action tied to the same structured object.

## What I measured

This is a small pilot: one repetition of 10 LLM-dependent scenarios, using `openai/gpt-oss-120b` on 2026-12-13, with cold-cache runs. The figures below are the checked-in contents of `results/benchmark_summary.csv`.

| Mode | Success | LLM calls | Input tokens | Output tokens | Total tokens | ERP calls | Policy violations |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline | 0.7 | 30 | 51,076 | 5,631 | 56,707 | 20 | 0 |
| Optimised | 0.8 | 29 | 40,801 | 3,374 | 44,175 | 27 | 0 |

The pilot shows comparable success, a modest reduction in input tokens, and roughly unchanged overall LLM round trips. Grouping saved a call on the main restocking task, while ERP calls were higher for optimised mode in this run. The supplier-quote cache exists, but cache-hit behaviour was not benchmarked here because these were cold-cache runs. I do not report latency as a result: the recorded latency includes rate-limit waiting.

## How this maps to MagOneAI

I used Magure's public documentation as the reference for this mapping: [platform architecture](https://helpcenter.magure.ai/docs/reference/architecture/platform-architecture), [key concepts](https://helpcenter.magure.ai/docs/key-concepts), [MCP protocol](https://helpcenter.magure.ai/docs/reference/mcp/mcp-protocol), [human tasks](https://helpcenter.magure.ai/docs/reference/nodes/human-task), and [execution logs and monitoring](https://helpcenter.magure.ai/docs/reference/security/audit-logging).

| MagOneAI concept | My corresponding component | Boundary |
|---|---|---|
| Structured autonomy | The agent handles interpretation and tool selection; Python owns deterministic policy and workflow boundaries. | My loop is local Python, not a MagOneAI workflow. |
| Scoped tools through MCP | The explicit tool allowlist and typed tool inputs model the narrow tool boundary I would expose. | I have not exposed these tools through MCP. |
| Human approval gates | Streamlit owns Approve/Cancel; approval revalidates the stored plan and current quotes. | The current approval is application code, not a MagOneAI Human Task node. |
| Token tracking and execution analytics | `metrics.py`, benchmark CSVs, traces, and the Streamlit Performance Lab record calls, tokens, tool calls, and outcomes. | These are local measurements, not MagOneAI analytics. |

I did not integrate with MagOneAI. I have not verified Community Edition capabilities. This section is a conceptual mapping, not a claim of compatibility.

## What went wrong and what I learned

- The benchmark initially recorded 0 LLM calls because of a hardcoded model default. My zero-calls guard caught it and stopped the results being treated as reliable.
- Plans were saved to one SQLite database and looked up in another because of a tool path bug. This reinforced that server-side state needs one explicit database path throughout a run.
- The daily token quota of 200k/day invalidated one run. Those files are in `results/invalid/` and must not be used as benchmark evidence.
- The violation detector missed a model-written plan in one baseline run. Trace-based checks need to inspect structured outcomes and policy state, not only model text.
- The optimised agent initially ignored the grouped tool. I fixed its tool description and prompt so the intended first step was explicit.

## Limitations

- One repetition, one model, and a free-tier provider.
- Warm-cache runs were not completed.
- Approval does not change inventory; stock increases on goods receipt, which is not implemented.
- Purchasing is greedy and defers whole items, so an urgent item can be deferred while cheaper items are bought.
- There is no real ERP integration, authentication, or concurrency control.

## How I would contribute at Magure

I would contribute through customer discovery, technical demos and presales, rapid prototyping of customer workflows, agent evaluation and optimisation, and implementation support. The current `docs/proposal.md` does not contain a six-question discovery list, so I have not invented one here.

### What I would do next

I would reduce the grouped payload, run more repetitions with a larger model, add caching against a real ERP API, expose the tools through MCP, and rebuild the workflow in MagOneAI Studio.

## Run it yourself

From Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Set these values in `.env` and never commit that file:

```dotenv
LLM_API_KEY=your-provider-api-key
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_MODEL=openai/gpt-oss-120b
```

Seed the synthetic ERP fixture and run either agent:

```powershell
python -m data.seed --reset
python -m run_cli --mode baseline "Check low stock and prepare a purchase plan within AED 20,000"
python -m run_cli --mode optimised "Check low stock and prepare a purchase plan within AED 20,000"
streamlit run app.py
```

Run the tests:

```powershell
python -m pytest -q
```

Run the benchmark command used for a comparable cold-cache pilot:

```powershell
python -m benchmark --repetitions 1 --llm-only --cache cold --agents baseline,optimised
```

## Repository structure

`agent.py` â€” bounded baseline tool-calling agent.

`optimized_agent.py` â€” grouped-context agent and quote-cache integration.

`tools.py` â€” typed ERP-facing tools and purchase-plan operations.

`policies.py` â€” deterministic restocking, supplier, priority, budget, and validation rules.

`database.py` â€” SQLite schema, connection, and seed/reset helpers.

`data/seed.py` â€” deterministic synthetic ERP fixture.

`metrics.py` â€” provider usage, latency, and tool-call metrics.

`cache.py` â€” supplier-quote cache and invalidation behaviour.

`benchmark.py` â€” deterministic and LLM-dependent benchmark scenarios and CSV reporting.

`app.py` â€” Streamlit copilot, ERP overview, performance lab, and activity logs.

`run_cli.py` â€” command-line entry point.

`config.py` â€” provider configuration loading.

`docs/architecture.md` â€” component and approval-flow notes.

`docs/proposal.md` â€” synthetic customer-solution proposal and next steps.

`results/benchmark_summary.csv` â€” checked-in summary used in this README.

`results/benchmark_raw.csv` â€” scenario-level benchmark traces.

`results/invalid/` â€” quota-invalidated files retained for audit, not evidence.

`tests/` â€” policy, tool, agent, optimisation, benchmark, and end-to-end tests.

`requirements.txt` â€” Python dependencies.

`.env.example` â€” provider configuration template.

