"""Optimized agent: one compact context tool plus the baseline tools."""

from typing import List

from pydantic import BaseModel

import json

from agent import BaselineAgent, EmptyInput, PreparePurchasePlanInput, SupplierQuotesInput, ValidatePurchasePlanInput, _schema
from cache import QuoteCache
from tools import _build_purchase_plan, get_low_stock_products, get_supplier_quotes


class RestockingContextInput(BaseModel):
    budget: float


class CompactQuote(BaseModel):
    supplier: str
    unit_price: float
    available_qty: int


class CompactProduct(BaseModel):
    id: str
    name: str
    required_qty: int
    priority: str
    top_quote: CompactQuote | None = None


class CompactException(BaseModel):
    product_id: str
    reason: str
    shortfall_quantity: int


class RestockingContext(BaseModel):
    budget: float
    products: List[CompactProduct]
    exceptions: List[CompactException]


class OptimisedAgent(BaselineAgent):
    def __init__(self, *args, cache_enabled=True, quote_cache=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.system_prompt = self.system_prompt + "\nFor any full restocking or purchasing request, use get_restocking_context first."
        self.quote_cache = quote_cache or QuoteCache(enabled=cache_enabled)
        self.tool_functions["get_restocking_context"] = self.get_restocking_context
        self.tool_models["get_restocking_context"] = RestockingContextInput

    def tool_definitions(self):
        definitions = super().tool_definitions()
        definitions.insert(0, {"type": "function", "function": {"name": "get_restocking_context", "description": "Use first for any full restocking or purchasing request. Return compact low-stock products, approved quotes, and exceptions.", "parameters": _schema(RestockingContextInput)}})
        return definitions

    def get_restocking_context(self, budget: float):
        if getattr(self, "_active_metrics", None) is not None:
            self._active_metrics.record_tool()
        low_stock = get_low_stock_products(self.db_path)
        product_ids = [product.product_id for product in low_stock]
        all_quotes = get_supplier_quotes(product_ids, self.db_path)
        if getattr(self, "_active_metrics", None) is not None:
            self._active_metrics.record_tool()
        quotes_by_product = {}
        for quote in all_quotes:
            quotes_by_product.setdefault(quote.product_id, []).append(quote)
        products = []
        for product in low_stock:
            quotes = self.quote_cache.get_quotes(product.product_id, lambda product_id: quotes_by_product.get(product_id, []))
            valid = [quote for quote in quotes if quote.supplier_approved and quote.available_quantity > 0]
            top = min(valid, key=lambda quote: quote.unit_price, default=None)
            products.append(CompactProduct(
                id=product.product_id,
                name=product.name,
                required_qty=product.restock_quantity,
                priority=product.priority,
                top_quote=CompactQuote(supplier=top.supplier_id, unit_price=top.unit_price, available_qty=top.available_quantity) if top else None,
            ))
        plan = _build_purchase_plan(budget, low_stock, all_quotes, self.db_path)
        exceptions = [CompactException(**exception.model_dump()) for exception in plan.exceptions]
        return RestockingContext(budget=budget, products=products, exceptions=exceptions)

    def _record_tool_call(self, metrics, name):
        if name != "get_restocking_context":
            metrics.record_tool()

    def _serialize_tool_result(self, name, result):
        if name == "get_low_stock_products":
            value = [{"id": item.product_id, "name": item.name, "qty": item.restock_quantity, "priority": item.priority} for item in result]
        elif name == "get_supplier_quotes":
            approved = [quote for quote in result if quote.supplier_approved]
            value = {"quotes": [{"product": quote.product_id, "supplier": quote.supplier_id, "price": quote.unit_price, "avail": quote.available_quantity} for quote in approved], "excluded_unapproved_count": len(result) - len(approved)}
        elif name == "prepare_purchase_plan":
            grouped = {}
            for exception in result.exceptions:
                grouped.setdefault(exception.reason, []).append({"product_id": exception.product_id, "shortfall_quantity": exception.shortfall_quantity})
            value = {"plan_id": result.plan_id, "total_cost": result.total_cost, "items": [{"id": item.product_id, "supplier": item.supplier_id, "qty": item.quantity, "price": item.unit_price} for item in result.items], "exceptions": grouped}
        elif name == "get_restocking_context":
            value = result.model_dump() if isinstance(result, BaseModel) else result
        elif name == "validate_purchase_plan":
            value = {"valid": result.valid, "violations": result.violations}
        else:
            value = result.model_dump() if isinstance(result, BaseModel) else result
        return json.dumps(value, default=str)


# American spelling is useful for imports while the requested class name remains available.
OptimizedAgent = OptimisedAgent
