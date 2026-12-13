import json

from cache import QuoteCache
from database import connect
from optimized_agent import OptimisedAgent
from agent import BaselineAgent
from tools import get_low_stock_products, get_supplier_quotes, prepare_purchase_plan, PurchasePlan


def test_context_is_compact_and_cache_invalidates(db_path):
    cache = QuoteCache()
    agent = OptimisedAgent(client=object(), db_path=db_path, quote_cache=cache)
    context = agent.get_restocking_context(20000)
    assert context.products
    assert set(context.products[0].model_dump()) == {"id", "name", "required_qty", "priority", "top_quote"}
    assert hasattr(context, "exceptions")
    before = cache.stats()
    agent.get_restocking_context(20000)
    assert cache.stats()["cache_hits"] > before["cache_hits"]
    product_id = context.products[0].id
    with connect(db_path) as db:
        db.execute("UPDATE supplier_quotes SET unit_price = unit_price + 1 WHERE product_id = ?", (product_id,))
        db.commit()
    agent.get_restocking_context(20000)
    assert cache.stats()["cache_misses"] > before["cache_misses"]


def test_approval_remains_unexposed(db_path):
    agent = OptimisedAgent(client=object(), db_path=db_path)
    names = [item["function"]["name"] for item in agent.tool_definitions()]
    assert "get_restocking_context" in names
    assert "approve_purchase_plan" not in names


def test_compact_tool_outputs_are_filtered_and_shorter(db_path):
    baseline = BaselineAgent(client=object(), db_path=db_path)
    optimized = OptimisedAgent(client=object(), db_path=db_path)
    low_stock = get_low_stock_products(db_path)
    quotes = get_supplier_quotes([item.product_id for item in low_stock], db_path)
    plan = prepare_purchase_plan(10000, path=db_path)

    compact_low = json.loads(optimized._serialize_tool_result("get_low_stock_products", low_stock))
    assert all(set(item) == {"id", "name", "qty", "priority"} for item in compact_low)

    compact_quotes = json.loads(optimized._serialize_tool_result("get_supplier_quotes", quotes))
    assert all(set(item) == {"product", "supplier", "price", "avail"} for item in compact_quotes["quotes"])
    assert all(item["supplier"] != "S08" for item in compact_quotes["quotes"])
    assert "excluded_unapproved_count" in compact_quotes

    full_plan = baseline._serialize_tool_result("prepare_purchase_plan", plan)
    compact_plan = optimized._serialize_tool_result("prepare_purchase_plan", plan)
    assert len(compact_plan) < len(full_plan)
    compact_plan_obj = json.loads(compact_plan)
    assert set(compact_plan_obj) == {"plan_id", "total_cost", "items", "exceptions"}
    assert all(set(item) == {"id", "supplier", "qty", "price"} for item in compact_plan_obj["items"])


def test_compact_prepare_does_not_change_server_plan(db_path):
    optimized = OptimisedAgent(client=object(), db_path=db_path)
    plan = prepare_purchase_plan(10000, path=db_path)
    before = plan.model_dump_json()
    optimized._serialize_tool_result("prepare_purchase_plan", plan)
    with connect(db_path) as db:
        stored = db.execute("SELECT plan_json FROM prepared_plans WHERE plan_id = ?", (plan.plan_id,)).fetchone()[0]
    assert PurchasePlan.model_validate_json(stored).model_dump_json() == before
    assert PurchasePlan.model_validate_json(stored) == plan


def test_grouped_context_uses_one_batched_quote_retrieval(db_path, monkeypatch):
    import optimized_agent as optimized_module

    original_low = optimized_module.get_low_stock_products
    original_quotes = optimized_module.get_supplier_quotes
    quote_calls = []

    def tracked_low(path=None):
        return original_low(path)

    def tracked_quotes(product_ids, path=None):
        quote_calls.append(list(product_ids))
        return original_quotes(product_ids, path)

    monkeypatch.setattr(optimized_module, "get_low_stock_products", tracked_low)
    monkeypatch.setattr(optimized_module, "get_supplier_quotes", tracked_quotes)
    agent = OptimisedAgent(client=object(), db_path=db_path)
    context = agent.get_restocking_context(10000)
    assert context.products
    assert len(quote_calls) == 1
    assert set(quote_calls[0]) == {product.id for product in context.products}


def test_baseline_serializes_model_lists_as_json(db_path):
    baseline = BaselineAgent(client=object(), db_path=db_path)
    low_stock = get_low_stock_products(db_path)
    payload = json.loads(baseline._serialize_tool_result("get_low_stock_products", low_stock))
    assert isinstance(payload, list)
    assert isinstance(payload[0], dict)
    assert "LowStockProduct(" not in baseline._serialize_tool_result("get_low_stock_products", low_stock)
