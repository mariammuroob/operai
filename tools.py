"""Application tools for the Phase 1 purchasing workflow."""

from hashlib import sha256
import json
import sqlite3
from contextlib import contextmanager
from typing import List, Optional, Literal

from pydantic import BaseModel, Field

from database import DB_PATH, connect, initialize
from policies import approved_supplier_quotes, cap_quantity, enforce_budget, restock_quantity, validate_plan

Priority = Literal["Urgent", "High", "Medium", "Normal"]


class LowStockProduct(BaseModel):
    product_id: str
    name: str
    minimum_stock: int
    target_stock: int
    current_stock: int
    restock_quantity: int
    priority: str


class Quote(BaseModel):
    quote_id: int
    product_id: str
    supplier_id: str
    unit_price: float
    available_quantity: int
    quote_version: int
    supplier_approved: bool


class PlanItem(BaseModel):
    product_id: str
    supplier_id: str
    quantity: int = Field(gt=0)
    unit_price: float = Field(ge=0)
    available_quantity: int
    quote_version: int
    supplier_approved: bool
    priority: str


class PlanException(BaseModel):
    product_id: str
    reason: Literal["budget_deferred", "no_approved_supplier", "partial_availability"]
    shortfall_quantity: int


class PurchasePlan(BaseModel):
    plan_id: str
    budget: float = Field(ge=0)
    items: List[PlanItem]
    deferred_product_ids: List[str] = []
    exceptions: List[PlanException] = []
    total_cost: float = 0


class ValidationResult(BaseModel):
    valid: bool
    violations: List[str]


class OrderStatus(BaseModel):
    order_id: int
    plan_id: str
    idempotency_key: str
    status: str
    total_cost: float
    items: List[PlanItem]


@contextmanager
def _connection(path=None):
    initialize(path or DB_PATH)
    connection = connect(path or DB_PATH)
    try:
        yield connection
    finally:
        connection.close()


def get_low_stock_products(path=None) -> List[LowStockProduct]:
    with _connection(path) as db:
        rows = db.execute("""SELECT p.*, i.current_stock FROM products p JOIN inventory i USING(product_id)
                             WHERE i.current_stock < p.minimum_stock ORDER BY p.product_id""").fetchall()
    return [LowStockProduct(**dict(row), restock_quantity=restock_quantity(row["target_stock"], row["current_stock"])) for row in rows]


def get_supplier_quotes(product_ids: List[str], path=None) -> List[Quote]:
    if not product_ids:
        return []
    marks = ",".join("?" for _ in product_ids)
    with _connection(path) as db:
        rows = db.execute(f"""SELECT q.*, s.approved AS supplier_approved FROM supplier_quotes q
                              JOIN suppliers s USING(supplier_id) WHERE q.product_id IN ({marks})
                              ORDER BY q.product_id, q.unit_price""", product_ids).fetchall()
    return [Quote(**dict(row)) for row in rows]


def _build_purchase_plan(budget: float, low_stock, quotes, path=None) -> PurchasePlan:
    by_product = {}
    for quote in approved_supplier_quotes([quote.model_dump() for quote in quotes]):
        by_product.setdefault(quote["product_id"], []).append(quote)
    candidates = []
    for product in low_stock:
        product_priority = product.priority
        choices = by_product.get(product.product_id, [])
        if not choices:
            continue
        quote = min(choices, key=lambda item: item["unit_price"])
        quantity = cap_quantity(product.restock_quantity, quote["available_quantity"])
        if quantity:
            candidates.append({**quote, "quantity": quantity, "priority": product_priority})
    selected, deferred = enforce_budget(candidates, budget)
    selected_ids = {item["product_id"] for item in selected}
    deferred_ids = {item["product_id"] for item in deferred}
    exceptions = []
    for product in low_stock:
        choices = by_product.get(product.product_id, [])
        if not choices:
            exceptions.append(PlanException(product_id=product.product_id, reason="no_approved_supplier", shortfall_quantity=product.restock_quantity))
            continue
        if product.product_id in deferred_ids:
            exceptions.append(PlanException(product_id=product.product_id, reason="budget_deferred", shortfall_quantity=product.restock_quantity))
            continue
        if product.product_id not in selected_ids:
            exceptions.append(PlanException(product_id=product.product_id, reason="partial_availability", shortfall_quantity=product.restock_quantity))
            continue
        ordered = next(item["quantity"] for item in selected if item["product_id"] == product.product_id)
        if ordered < product.restock_quantity:
            exceptions.append(PlanException(product_id=product.product_id, reason="partial_availability", shortfall_quantity=product.restock_quantity - ordered))
    total = sum(item["quantity"] * item["unit_price"] for item in selected)
    payload = [{key: item[key] for key in ("product_id", "supplier_id", "quantity", "unit_price", "quote_version", "priority")} for item in selected]
    plan_id = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    plan = PurchasePlan(plan_id=plan_id, budget=budget, items=[PlanItem(**item) for item in selected], deferred_product_ids=[item["product_id"] for item in deferred], exceptions=exceptions, total_cost=round(total, 2))
    with _connection(path) as db:
        db.execute("INSERT OR REPLACE INTO prepared_plans(plan_id, plan_json) VALUES (?, ?)", (plan.plan_id, plan.model_dump_json()))
        db.commit()
    return plan


def prepare_purchase_plan(budget: float, path=None) -> PurchasePlan:
    low_stock = get_low_stock_products(path)
    quotes = get_supplier_quotes([item.product_id for item in low_stock], path)
    return _build_purchase_plan(budget, low_stock, quotes, path)


def validate_purchase_plan(plan_id, path=None) -> ValidationResult:
    """Validate the server-side prepared plan identified by plan_id.

    A dict is accepted only as a compatibility boundary: it is parsed into a
    Pydantic model and only its plan_id is used to retrieve the stored plan.
    Echoed prices and quantities are never trusted.
    """
    if isinstance(plan_id, (dict, PurchasePlan)):
        echoed = PurchasePlan.model_validate(plan_id)
        plan_id = echoed.plan_id
    with _connection(path) as db:
        row = db.execute("SELECT plan_json FROM prepared_plans WHERE plan_id = ?", (plan_id,)).fetchone()
    if not row:
        return ValidationResult(valid=False, violations=[f"prepared plan not found: {plan_id}"])
    stored_plan = PurchasePlan.model_validate_json(row["plan_json"])
    violations = validate_plan([item.model_dump() for item in stored_plan.items], stored_plan.budget)
    return ValidationResult(valid=not violations, violations=violations)


def _existing_order(db, idempotency_key):
    return db.execute("SELECT * FROM purchase_orders WHERE idempotency_key = ?", (idempotency_key,)).fetchone()


def get_order_status(order_id: int, path=None) -> Optional[OrderStatus]:
    with _connection(path) as db:
        order = db.execute("SELECT * FROM purchase_orders WHERE order_id = ?", (order_id,)).fetchone()
        if not order:
            return None
        items = db.execute("""SELECT i.*, s.approved AS supplier_approved FROM purchase_order_items i
                             JOIN suppliers s USING(supplier_id) WHERE order_id = ?""", (order_id,)).fetchall()
    return OrderStatus(**dict(order), items=[PlanItem(**dict(item), available_quantity=item["quantity"], priority="Normal") for item in items])


def approve_purchase_plan(plan: PurchasePlan, idempotency_key: str, path=None) -> OrderStatus:
    with _connection(path) as db:
        existing = _existing_order(db, idempotency_key)
        if existing:
            result = get_order_status(existing["order_id"], path)
            assert result is not None
            return result
        violations = validate_plan([item.model_dump() for item in plan.items], plan.budget)
        for item in plan.items:
            current = db.execute("""SELECT q.*, s.approved AS supplier_approved FROM supplier_quotes q
                                   JOIN suppliers s USING(supplier_id) WHERE q.product_id = ? AND q.supplier_id = ?
                                   ORDER BY q.quote_id DESC LIMIT 1""", (item.product_id, item.supplier_id)).fetchone()
            if not current:
                violations.append(f"quote missing for {item.product_id}")
            else:
                if current["quote_version"] != item.quote_version or current["unit_price"] != item.unit_price:
                    violations.append(f"quote changed for {item.product_id}")
                if not current["supplier_approved"]:
                    violations.append(f"supplier is no longer approved for {item.product_id}")
                if item.quantity > current["available_quantity"]:
                    violations.append(f"quantity exceeds current availability for {item.product_id}")
        if violations:
            raise ValueError("purchase plan revalidation failed: " + "; ".join(sorted(set(violations))))
        cursor = db.execute("INSERT INTO purchase_orders(idempotency_key, plan_id, status, total_cost) VALUES (?, ?, 'APPROVED', ?)", (idempotency_key, plan.plan_id, plan.total_cost))
        order_id = cursor.lastrowid
        db.executemany("INSERT INTO purchase_order_items(order_id, product_id, supplier_id, quantity, unit_price, quote_version) VALUES (?, ?, ?, ?, ?, ?)", [(order_id, item.product_id, item.supplier_id, item.quantity, item.unit_price, item.quote_version) for item in plan.items])
        db.commit()
    result = get_order_status(order_id, path)
    assert result is not None
    return result
