# Inventory Purchasing Copilot

This repository demonstrates a bounded AI assistant for replenishment decisions at a UAE electronics retailer. It detects low stock, retrieves approved supplier quotes, prepares budget-constrained purchase plans, and waits for explicit human approval before creating an order.

All data is deterministic synthetic data. It is not production-ready and must not be connected to a live ERP or used for real purchasing without security, access control, auditing, and integration work.

## Architecture

```mermaid
flowchart LR
  UI[Streamlit frontend] --> Agent[Baseline or Optimised agent]
  Agent --> Tools[Typed ERP tools]
  Tools --> SQLite[(Synthetic SQLite ERP)]
  Agent --> LLM[OpenAI-compatible model]
  UI --> Approval[Application approval code]
  Approval --> SQLite
  Metrics[Metrics and benchmark CSVs] --> SQLite
```

The LLM interprets requests and selects read-only tools. Python owns SQL, policy enforcement, arithmetic, quote revalidation, idempotency, and approval. The model never receives `approve_purchase_plan`.

## Setup and run

1. Install dependencies: `pip install streamlit pydantic pytest openai`.
2. Copy `.env.example` to `.env` and set the provider key, base URL, and model.
3. Run tests: `python -m pytest -q`.
4. Run the benchmark: `python -m benchmark --repetitions 1`.
5. Launch the frontend: `streamlit run app.py`.

Reset the deterministic synthetic database after a seed-version warning with `python -m data.seed --reset`.

From the activated project venv, run the CLI from the project root with `python -m run_cli "your request"`. The former `python -m operai.run_cli` entry point remains only as a compatibility wrapper.

## Limitations

The benchmark is small and LLM results vary by model, provider, prompt, and repetition. SQLite is a local demonstration database, not an ERP. There is no authentication, authorization, supplier API, inventory reconciliation, concurrency service, or production audit pipeline. Approval is simulated by inserting a local purchase order. Benchmark results are meaningful only when the provider dependency and credentials are configured.

See [docs/architecture.md](docs/architecture.md) and [docs/proposal.md](docs/proposal.md).

## Optimisation design

BaselineAgent sends full conventional JSON tool results to the model. OptimisedAgent sends compact tool-specific JSON for every exposed tool and adds a single prompt instruction to use `get_restocking_context` first for full restocking or purchasing requests. The complete `PurchasePlan` remains server-side and is returned to the application from that store, not from the compact model-visible payload.

## ERP tool-call measurement

“ERP tool calls” means business-function invocations: one inventory retrieval or one batched supplier-quote retrieval counts as one call in either mode. Internal loops, cache lookups, and serialization steps do not count as additional ERP calls.

## Observations

Grouping reduced model round trips, but the grouped payload increases input per call, so token savings depend on payload size.
