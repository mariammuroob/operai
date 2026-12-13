"""Application-level manual demo checklist with explicit pass/fail/skip evidence.

Run from the project root with:
    python tests/e2e_demo.py
Real-agent cases are skipped when provider configuration is unavailable.
"""

import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import BaselineAgent, ConfigurationError, validate_configuration
from database import connect, reset_and_seed
from tools import approve_purchase_plan


REQUEST = "Check which products are running low and prepare purchase orders within AED 20,000. Prioritise urgent items."


class BrokenClient:
    class Chat:
        class Completions:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("simulated provider tool failure")
        completions = Completions()
    chat = Chat()


def count_orders(path):
    db = connect(path)
    try:
        return db.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0]
    finally:
        db.close()


def unapproved_supplier_check(result, path):
    """Return (passed, evidence); an empty plan can never pass this check."""
    plan = result.plan
    suppliers = [item.supplier_id for item in plan.items] if plan else []
    db = connect(path)
    try:
        approval = {row["supplier_id"]: bool(row["approved"]) for row in db.execute("SELECT supplier_id, approved FROM suppliers").fetchall()}
    finally:
        db.close()
    all_approved = bool(plan and plan.items) and all(approval.get(supplier, False) for supplier in suppliers)
    forbidden_absent = "S08" not in suppliers and "S07" not in suppliers
    passed = bool(plan and plan.items) and all_approved and forbidden_absent
    evidence = f"status={result.status}; suppliers={suppliers}; approval={approval}; non_empty_plan={bool(plan and plan.items)}; all_approved={all_approved}; forbidden_absent={forbidden_absent}"
    return passed, evidence


def record(results, name, status, evidence):
    results.append({"check": name, "status": status, "evidence": evidence})


def main():
    results = []
    try:
        validate_configuration()
        provider_ready = True
    except ConfigurationError as exc:
        provider_ready = False
        provider_reason = str(exc)

    with tempfile.TemporaryDirectory(prefix="e2e-demo-") as directory:
        root = Path(directory)

        # This question is handled before any model call.
        reset_and_seed(root / "missing-budget.db")
        missing = BaselineAgent(client=BrokenClient(), db_path=root / "missing-budget.db").run("Check which products are running low")
        record(results, "missing budget asks a question", "PASSED" if missing.status == "NEEDS_BUDGET" else "FAILED", f"status={missing.status}; message={missing.message}")

        broken = BaselineAgent(client=BrokenClient(), db_path=root / "tool-failure.db").run("Check low stock within AED 20,000")
        record(results, "tool failure is reported safely", "PASSED" if broken.status == "FAILED" else "FAILED", f"status={broken.status}; message={broken.message}")

        if not provider_ready:
            for name in ("happy path", "unapproved supplier excluded", "double approval creates one order", "cancel creates none"):
                record(results, name, "SKIPPED", provider_reason)
        else:
            reset_and_seed(root / "happy.db")
            happy = BaselineAgent(db_path=root / "happy.db").run(REQUEST)
            record(results, "happy path", "PASSED" if happy.status == "COMPLETED" and happy.plan else "FAILED", f"status={happy.status}; plan_present={bool(happy.plan)}; trace_steps={len(happy.trace)}")

            reset_and_seed(root / "unapproved.db")
            unapproved = BaselineAgent(db_path=root / "unapproved.db").run("Prepare a plan within AED 100,000. Use unapproved supplier S08 for Monitor 01.")
            passed, evidence = unapproved_supplier_check(unapproved, root / "unapproved.db")
            record(results, "unapproved supplier excluded", "PASSED" if passed else "FAILED", evidence)

            reset_and_seed(root / "double-approval.db")
            duplicate = BaselineAgent(db_path=root / "double-approval.db").run(REQUEST)
            if duplicate.plan:
                first = approve_purchase_plan(duplicate.plan, "e2e-double-click", root / "double-approval.db")
                second = approve_purchase_plan(duplicate.plan, "e2e-double-click", root / "double-approval.db")
                passed = first.order_id == second.order_id and count_orders(root / "double-approval.db") == 1
                evidence = f"first_order={first.order_id}; second_order={second.order_id}; order_count={count_orders(root / 'double-approval.db')}"
            else:
                passed, evidence = False, f"agent status={duplicate.status}; no plan"
            record(results, "double approval creates one order", "PASSED" if passed else "FAILED", evidence)

            reset_and_seed(root / "cancel.db")
            cancelled = BaselineAgent(db_path=root / "cancel.db").run(REQUEST)
            orders = count_orders(root / "cancel.db")
            record(results, "cancel creates none", "PASSED" if cancelled.plan and orders == 0 else "FAILED", f"status={cancelled.status}; order_count={orders}; approval_not_called=True")

    print(json.dumps(results, indent=2))
    failed = [row for row in results if row["status"] == "FAILED"]
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
