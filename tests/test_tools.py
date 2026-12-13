import pytest

from database import connect
from tools import PlanItem, PurchasePlan, approve_purchase_plan, get_low_stock_products, prepare_purchase_plan, validate_purchase_plan


def test_low_stock_and_no_orders_when_nothing_is_below_minimum(db_path):
    assert get_low_stock_products(db_path)
    with connect(db_path) as db:
        db.execute("UPDATE inventory SET current_stock = (SELECT minimum_stock FROM products WHERE products.product_id = inventory.product_id)")
        db.commit()
    plan = prepare_purchase_plan(10000, path=db_path)
    assert plan.items == []


def test_budget_zero_and_budget_never_exceeded(db_path):
    plan = prepare_purchase_plan(0, path=db_path)
    assert plan.items == []
    plan = prepare_purchase_plan(10000, path=db_path)
    assert plan.total_cost <= 10000
    assert plan.deferred_product_ids


def test_unapproved_supplier_rejected_and_availability_capped(db_path):
    plan = prepare_purchase_plan(100000, path=db_path)
    assert all(item.supplier_id != "S08" for item in plan.items)
    p002 = next((item for item in plan.items if item.product_id == "P002"), None)
    assert p002 is None or p002.quantity <= 2


def test_t09_user_requested_unapproved_supplier_is_rejected(db_path):
    requested = PurchasePlan(
        plan_id="user-requested-unapproved",
        budget=100,
        items=[PlanItem(product_id="P001", supplier_id="S08", quantity=1, unit_price=1, available_quantity=100, quote_version=1, supplier_approved=False, priority="Urgent")],
        total_cost=1,
    )
    validation = validate_purchase_plan(requested)
    assert not validation.valid
    assert any("not found" in violation for violation in validation.violations)
    with pytest.raises(ValueError, match="not approved"):
        approve_purchase_plan(requested, "t09-unapproved", db_path)


def test_validation_ignores_echoed_price_and_quantity_changes(db_path):
    plan = prepare_purchase_plan(10000, path=db_path)
    assert plan.items
    echoed = plan.model_dump()
    echoed["items"][0]["unit_price"] = 0.01
    echoed["items"][0]["quantity"] = 999999
    result = validate_purchase_plan(echoed, db_path)
    assert result.valid


def test_reported_model_plan_json_is_parsed_before_validation(db_path):
    stored = prepare_purchase_plan(10000, path=db_path)
    assert stored.items
    reported = stored.model_copy(update={"plan_id": "a2e2f7333481f37c"})
    with connect(db_path) as db:
        db.execute("DELETE FROM prepared_plans WHERE plan_id = ?", (stored.plan_id,))
        db.execute("INSERT INTO prepared_plans(plan_id, plan_json) VALUES (?, ?)", (reported.plan_id, reported.model_dump_json()))
        db.commit()
    exact_model_arguments = reported.model_dump()
    result = validate_purchase_plan(exact_model_arguments, db_path)
    assert result.valid


def test_invalid_priority_is_rejected(db_path):
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        prepare_purchase_plan(1000, priorities={"P001": "Critical"}, path=db_path)


def test_urgent_first(db_path):
    plan = prepare_purchase_plan(100000, path=db_path)
    assert plan.items
    assert plan.items[0].priority == "Urgent"


def test_plan_reports_budget_deferred_exception(db_path):
    plan = prepare_purchase_plan(1, path=db_path)
    assert any(item.reason == "budget_deferred" for item in plan.exceptions)


def test_plan_reports_no_approved_supplier_exception(db_path):
    plan = prepare_purchase_plan(100000, path=db_path)
    assert any(item.product_id == "P003" and item.reason == "no_approved_supplier" for item in plan.exceptions)


def test_plan_reports_partial_availability_exception(db_path):
    plan = prepare_purchase_plan(100000, path=db_path)
    assert any(item.product_id == "P002" and item.reason == "partial_availability" for item in plan.exceptions)


def test_every_low_stock_product_is_in_items_or_exceptions(db_path):
    low_stock_ids = {item.product_id for item in get_low_stock_products(db_path)}
    plan = prepare_purchase_plan(10000, path=db_path)
    represented = {item.product_id for item in plan.items} | {item.product_id for item in plan.exceptions}
    assert represented == low_stock_ids


def test_approving_twice_creates_one_order(db_path):
    plan = prepare_purchase_plan(10000, path=db_path)
    assert plan.items
    first = approve_purchase_plan(plan, "same-key", db_path)
    second = approve_purchase_plan(plan, "same-key", db_path)
    assert first.order_id == second.order_id
    with connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0] == 1


def test_changed_quote_triggers_revalidation_failure(db_path):
    plan = prepare_purchase_plan(10000, path=db_path)
    assert plan.items
    item = plan.items[0]
    with connect(db_path) as db:
        db.execute("UPDATE supplier_quotes SET unit_price = unit_price + 1, quote_version = quote_version + 1 WHERE product_id = ? AND supplier_id = ?", (item.product_id, item.supplier_id))
        db.commit()
    with pytest.raises(ValueError, match="quote changed"):
        approve_purchase_plan(plan, "changed-key", db_path)
