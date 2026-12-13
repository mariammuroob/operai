"""Streamlit frontend for the synthetic inventory purchasing demo."""

import csv
from pathlib import Path
import uuid

import streamlit as st

from agent import BaselineAgent
from config import ConfigurationError, load_provider_config
from database import DB_PATH, connect, is_current_seed, reset_and_seed
from optimized_agent import OptimisedAgent
from tools import PurchasePlan, approve_purchase_plan, validate_purchase_plan


NAVY = "#0B1F3A"
TEAL = "#0F9D9A"


def _ensure_database():
    if not Path(DB_PATH).exists():
        reset_and_seed()
        return True
    return is_current_seed(DB_PATH)


def _rows(query, params=()):
    db = connect()
    try:
        return [dict(row) for row in db.execute(query, params).fetchall()]
    finally:
        db.close()


def _agent(mode):
    return OptimisedAgent(db_path=DB_PATH) if mode == "Optimised" else BaselineAgent(db_path=DB_PATH)


def _plan(result):
    if result.plan is None:
        return None
    return PurchasePlan.model_validate(result.plan)


def _recommendation(plan):
    validation = validate_purchase_plan(plan.plan_id)
    remaining = round(plan.budget - plan.total_cost, 2)
    st.subheader("Purchasing recommendation")
    left, middle, right = st.columns(3)
    left.metric("Proposed spend", f"AED {plan.total_cost:,.2f}")
    middle.metric("Budget remaining", f"AED {remaining:,.2f}")
    right.metric("Checks passed", "Yes" if validation.valid else "No")
    if plan.items:
        st.dataframe([item.model_dump() for item in plan.items], use_container_width=True, hide_index=True)
    else:
        st.info("No purchasable items are in this plan.")
    if plan.deferred_product_ids:
        st.warning("Deferred items: " + ", ".join(plan.deferred_product_ids))
    if plan.exceptions:
        st.error("Exceptions: " + "; ".join(f"{item.product_id}: {item.reason} (shortfall {item.shortfall_quantity})" for item in plan.exceptions))
    if validation.violations:
        st.error("Exceptions: " + "; ".join(validation.violations))
    return validation


def _ai_copilot():
    st.header("AI Copilot")
    mode = st.sidebar.radio("Agent mode", ["Baseline", "Optimised"], index=1)
    suggestions = {
        "Low-stock replenishment": "Check which products are running low and prepare purchase orders within AED 20,000. Prioritise urgent items.",
        "Budget-constrained plan": "Prepare a purchase plan within AED 10,000 and show deferred items.",
        "Supplier exception check": "Prepare a plan within AED 20,000 using approved suppliers only.",
    }
    if "request" not in st.session_state:
        st.session_state.request = ""
    cols = st.columns(3)
    for column, (label, value) in zip(cols, suggestions.items()):
        if column.button(label, use_container_width=True):
            st.session_state.request = value
    request = st.text_area("What would you like to check?", value=st.session_state.request, height=90)
    if st.button("Run copilot", type="primary") and request.strip():
        st.session_state.last_result = None
        with st.status("Running agent", expanded=True) as status:
            st.write("Reading request and checking budget...")
            result = _agent(mode).run(request.strip())
            st.write(f"Agent status: {result.status}")
            st.write(f"Tool steps: {len(result.trace)}")
            status.update(label="Agent finished", state="complete")
        st.session_state.last_result = result
        st.session_state.last_mode = mode
    result = st.session_state.get("last_result")
    if result is None:
        st.caption("Technical details are hidden by default. Run a suggested task or enter a request.")
        return
    if result.status == "NEEDS_BUDGET":
        st.chat_message("assistant").write(result.message)
        return
    st.chat_message("assistant").write(result.message)
    if st.sidebar.toggle("Show technical details", value=False, key="copilot_detail"):
        st.json({"status": result.status, "trace": result.trace, "metrics": result.metrics})
    plan = _plan(result)
    if plan is None:
        return
    validation = _recommendation(plan)
    plan_key = plan.plan_id
    approved = st.session_state.setdefault("approved_plans", set())
    cancelled = st.session_state.setdefault("cancelled_plans", set())
    if plan_key in approved:
        st.success("This plan was already approved; the button is disabled for this plan.")
        return
    if plan_key in cancelled:
        st.info("This plan was cancelled. No order was created.")
        return
    approve_col, cancel_col = st.columns(2)
    with approve_col:
        if st.button("Approve", type="primary", disabled=not validation.valid, key=f"approve-{plan_key}"):
            idempotency_keys = st.session_state.setdefault("idempotency_keys", {})
            key = idempotency_keys.setdefault(plan_key, f"streamlit-{uuid.uuid4().hex}")
            try:
                order = approve_purchase_plan(plan, key)
                approved.add(plan_key)
                st.session_state.last_order = order
                st.success(f"Purchase order {order.order_id} approved by the application.")
            except Exception as exc:
                st.error(f"Approval failed safely: {exc}")
    with cancel_col:
        if st.button("Cancel", key=f"cancel-{plan_key}"):
            cancelled.add(plan_key)
            st.info("Cancelled. No purchase order was created.")


def _erp_overview():
    st.header("ERP Overview")
    metrics = [
        ("Products", "SELECT COUNT(*) AS value FROM products"),
        ("Low stock", "SELECT COUNT(*) AS value FROM inventory i JOIN products p USING(product_id) WHERE i.current_stock < p.minimum_stock"),
        ("Suppliers", "SELECT COUNT(*) AS value FROM suppliers"),
    ]
    cols = st.columns(3)
    for col, (label, query) in zip(cols, metrics):
        col.metric(label, _rows(query)[0]["value"])
    for title, query in [("Inventory", "SELECT * FROM inventory"), ("Suppliers", "SELECT * FROM suppliers"), ("Quotes", "SELECT * FROM supplier_quotes"), ("Purchase orders", "SELECT * FROM purchase_orders")]:
        st.subheader(title)
        rows = _rows(query)
        if rows:
            st.dataframe(rows, use_container_width=True, hide_index=True)
        else:
            st.info(f"No {title.lower()} yet.")


def _performance_lab():
    st.header("Performance Lab")
    path = Path("results/benchmark_raw.csv")
    if not path.exists():
        st.info("No raw benchmark results yet. Run `python -m benchmark --repetitions N` to populate this tab.")
        return
    with path.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    if not rows:
        st.info("Raw benchmark file is empty.")
        return
    llm_rows = [row for row in rows if row.get("group") == "llm_dependent"]
    qualifying = [row for row in llm_rows if int(row.get("llm_calls", 0) or 0) > 0]
    infrastructure_failures = sum(row.get("infrastructure_failure", "False").lower() == "true" for row in llm_rows)
    models = sorted({row.get("model", "unknown") for row in llm_rows})
    dates = sorted({row.get("run_date", "unknown") for row in llm_rows})
    repetitions = sorted({int(row.get("repetition", 0) or 0) for row in llm_rows})
    st.caption("Small synthetic benchmark; not a production measurement.")
    meta = st.columns(5)
    meta[0].write("**Model**\n" + (", ".join(models) or "unknown"))
    meta[1].write("**Date of run**\n" + (", ".join(dates) or "unknown"))
    meta[2].write("**Number of runs**\n" + str(len(llm_rows)))
    meta[3].write("**Repetitions**\n" + (str(max(repetitions)) if repetitions else "unknown"))
    meta[4].write("**Excluded infrastructure failures**\n" + str(infrastructure_failures))

    st.subheader("LLM comparison")
    if not qualifying:
        st.info("No qualifying LLM runs exist. Runs with zero LLM calls are excluded from this comparison.")
    else:
        st.caption(f"Measured results from {len(qualifying)} qualifying runs with llm_calls > 0")
        for metric, label in [("llm_calls", "LLM calls"), ("total_tokens", "Total tokens"), ("latency_ms", "Latency (ms)"), ("success", "Task success rate")]:
            values = {}
            for mode in ("baseline", "optimised"):
                mode_rows = [row for row in qualifying if row.get("mode") == mode]
                if mode_rows:
                    values[mode] = sum((float(row[metric]) if metric != "success" else float(str(row[metric]).lower() == "true")) for row in mode_rows) / len(mode_rows)
            if len(values) < 2:
                continue
            baseline = values["baseline"]
            optimised = values["optimised"]
            st.write(f"**{label}** — Baseline: `{baseline:.2f}` · Optimised: `{optimised:.2f}`")
            if baseline != 0 and optimised != 0:
                st.caption(f"Percentage change, Optimised vs Baseline: {((optimised - baseline) / baseline) * 100:+.2f}%")
            st.bar_chart({"Baseline": baseline, "Optimised": optimised})

    deterministic = [row for row in rows if row.get("group") == "deterministic"]
    st.subheader("Deterministic test results")
    if not deterministic:
        st.info("No deterministic benchmark results found.")
    else:
        passed = sum(str(row.get("success", "")).lower() == "true" for row in deterministic)
        st.write(f"Passed: **{passed}/{len(deterministic)}** deterministic runs")
        st.dataframe(deterministic, use_container_width=True, hide_index=True)


def _activity_logs():
    st.header("Activity Logs")
    technical = st.toggle("Show technical detail", value=False, key="activity_detail")
    runs = _rows("SELECT * FROM workflow_runs ORDER BY run_id DESC")
    orders = _rows("SELECT * FROM purchase_orders ORDER BY order_id DESC")
    st.subheader("Workflow runs")
    run_view = runs if technical else [{"run_id": row["run_id"], "status": row["status"], "plan_id": row["plan_id"]} for row in runs]
    st.dataframe(run_view, use_container_width=True, hide_index=True)
    st.subheader("Approvals")
    order_view = orders if technical else [{"order_id": row["order_id"], "status": row["status"], "total_cost": row["total_cost"]} for row in orders]
    st.dataframe(order_view, use_container_width=True, hide_index=True)
    st.subheader("Recent tool calls")
    result = st.session_state.get("last_result")
    trace = result.trace if result else []
    trace_view = trace if technical else [{"iteration": row.get("iteration"), "type": row.get("type"), "name": row.get("name")} for row in trace]
    if trace_view:
        st.dataframe(trace_view, use_container_width=True, hide_index=True)
    else:
        st.info("No tool calls in this session.")


def main():
    try:
        load_provider_config(required=True)
    except ConfigurationError as exc:
        st.set_page_config(page_title="Inventory Copilot", page_icon="▦", layout="wide")
        st.error(f"Provider configuration error: {exc}")
        return
    if not _ensure_database():
        st.set_page_config(page_title="Inventory Copilot", page_icon="▦", layout="wide")
        st.error("The synthetic database seed is stale. Reset it before using the app.")
        st.code("python -m data.seed --reset")
        return
    st.set_page_config(page_title="Inventory Copilot", page_icon="▦", layout="wide")
    st.markdown(f"""
    <style>
      :root {{ --navy: {NAVY}; --teal: {TEAL}; --page: #F7FAFC; --white: #FFFFFF; --border: #CBD5E1; }}
      .stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {{ background: var(--page) !important; color: var(--navy) !important; }}
      h1, h2, h3, h4, h5, h6, p, li, span, div, label, small, caption {{ color: var(--navy); }}
      [data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] * {{ color: var(--navy) !important; }}
      [data-testid="stTabs"] button, [data-testid="stTabs"] button p {{ color: var(--navy) !important; }}
      [data-testid="stWidgetLabel"], [data-testid="stWidgetLabel"] *, [data-testid="stTextArea"] label {{ color: var(--navy) !important; }}
      [data-testid="stMetricLabel"], [data-testid="stMetricValue"], [data-testid="stMetricDelta"] {{ color: var(--navy) !important; }}
      [data-testid="stDataFrame"], [data-testid="stDataFrame"] *, [data-testid="stExpander"], [data-testid="stExpander"] * {{ color: var(--navy) !important; }}
      [data-testid="stSidebar"] {{ background: var(--navy) !important; }}
      [data-testid="stSidebar"] *, [data-testid="stSidebar"] label, [data-testid="stSidebar"] p, [data-testid="stSidebar"] span {{ color: var(--white) !important; }}
      [data-testid="stSidebar"] input, [data-testid="stSidebar"] textarea {{ background: var(--white) !important; color: var(--navy) !important; }}
      button[kind="primary"], [data-testid="stBaseButton-primary"] {{ background: var(--teal) !important; color: var(--white) !important; border: 1px solid var(--teal) !important; }}
      button[kind="primary"] *, [data-testid="stBaseButton-primary"] * {{ color: var(--white) !important; }}
      button[kind="primary"]:hover, [data-testid="stBaseButton-primary"]:hover {{ background: #087F7D !important; border-color: #087F7D !important; }}
      button[kind="secondary"], [data-testid="stBaseButton-secondary"] {{ background: var(--white) !important; color: var(--navy) !important; border: 1px solid var(--teal) !important; }}
      button[kind="secondary"] *, [data-testid="stBaseButton-secondary"] * {{ color: var(--navy) !important; }}
      button[kind="secondary"]:hover, [data-testid="stBaseButton-secondary"]:hover {{ background: #E6F4F4 !important; border-color: #087F7D !important; }}
      textarea, input, [data-baseweb="textarea"], [data-baseweb="input"] {{ background: var(--white) !important; color: var(--navy) !important; border-color: var(--border) !important; }}
      textarea::placeholder, input::placeholder {{ color: #64748B !important; }}
      [data-testid="stAlert"] *, [data-testid="stStatusWidget"] * {{ color: var(--navy) !important; }}
    </style>
    """, unsafe_allow_html=True)
    st.title("Inventory Purchasing Copilot")
    st.caption("Synthetic ERP demo · human approval required · no production purchasing")
    tabs = st.tabs(["AI Copilot", "ERP Overview", "Performance Lab", "Activity Logs"])
    with tabs[0]: _ai_copilot()
    with tabs[1]: _erp_overview()
    with tabs[2]: _performance_lab()
    with tabs[3]: _activity_logs()


if __name__ == "__main__":
    main()
