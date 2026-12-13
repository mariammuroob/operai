"""Pure purchasing policies. These functions do not access a database or an LLM."""


PRIORITY_ORDER = {"Urgent": 0, "High": 1, "Medium": 2, "Normal": 3}


def restock_quantity(target_stock, current_stock):
    return max(0, target_stock - current_stock)


def approved_supplier_quotes(quotes):
    return [quote for quote in quotes if quote["supplier_approved"]]


def cap_quantity(requested_quantity, supplier_availability):
    return max(0, min(requested_quantity, supplier_availability))


def priority_sort(items):
    return sorted(items, key=lambda item: PRIORITY_ORDER.get(item["priority"], 99))


def enforce_budget(items, budget):
    selected, deferred, remaining = [], [], max(0.0, budget)
    for item in priority_sort(items):
        cost = item["quantity"] * item["unit_price"]
        if cost <= remaining:
            selected.append(item)
            remaining -= cost
        else:
            deferred.append(item)
    return selected, deferred


def validate_plan(plan, budget):
    violations = []
    if budget < 0:
        violations.append("budget must not be negative")
    total = sum(item["quantity"] * item["unit_price"] for item in plan)
    if total > budget:
        violations.append("plan exceeds budget")
    seen_products = set()
    for item in plan:
        if item["quantity"] <= 0:
            violations.append(f"quantity must be positive for {item['product_id']}")
        if item["product_id"] in seen_products:
            violations.append(f"duplicate product {item['product_id']}")
        seen_products.add(item["product_id"])
        if not item.get("supplier_approved", False):
            violations.append(f"supplier is not approved for {item['product_id']}")
        if item["quantity"] > item.get("available_quantity", item["quantity"]):
            violations.append(f"quantity exceeds availability for {item['product_id']}")
    return violations
