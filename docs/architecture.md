# Architecture

## Components

- `app.py`: four-tab Streamlit interface and application-owned approval flow.
- `agent.py`: bounded baseline tool-calling loop.
- `optimized_agent.py`: compact context tool and optional quote cache.
- `tools.py`: Pydantic models and ERP-facing functions.
- `policies.py`: pure restocking, supplier, priority, budget, and validation rules.
- `database.py`: SQLite schema and deterministic seed/reset helpers.
- `metrics.py`: exact provider usage, latency, and tool-call recording.
- `benchmark.py`: T01–T15 structured scenarios and CSV reporting.

## Responsibility split

The LLM interprets natural language, selects read-only tools, and communicates a proposed plan. Python performs all SQL, quantity calculations, budget arithmetic, policy validation, quote-version checks, metrics, and order creation. No LLM response can approve a purchase.

## Approval and idempotency flow

```text
User request -> agent reads inventory and quotes -> Python returns PurchasePlan
  -> UI validates and displays it -> user clicks Approve
  -> application creates a per-plan idempotency key
  -> Python revalidates current quotes and supplier approval
  -> SQLite unique constraint accepts one purchase order
```

Cancel stops at the prepared-plan stage and creates no order. Repeated approval with the same idempotency key returns the existing order instead of inserting another one.
