from policies import cap_quantity, enforce_budget, priority_sort, restock_quantity, validate_plan


def item(product_id, priority="Normal", quantity=1, price=10, approved=True, available=10):
    return {"product_id": product_id, "priority": priority, "quantity": quantity, "unit_price": price, "supplier_approved": approved, "available_quantity": available}


def test_restock_quantity_and_availability_cap():
    assert restock_quantity(20, 7) == 13
    assert cap_quantity(13, 4) == 4


def test_priority_ordering_and_budget_deferral():
    selected, deferred = enforce_budget([item("normal", price=10), item("urgent", priority="Urgent", price=10)], 10)
    assert [x["product_id"] for x in selected] == ["urgent"]
    assert [x["product_id"] for x in deferred] == ["normal"]


def test_budget_never_exceeded_and_zero_budget():
    selected, _ = enforce_budget([item("a", quantity=2, price=7)], 10)
    assert sum(x["quantity"] * x["unit_price"] for x in selected) <= 10
    selected, _ = enforce_budget([item("a", price=1)], 0)
    assert selected == []


def test_unapproved_and_overavailability_are_violations():
    violations = validate_plan([item("x", approved=False), item("y", quantity=11, available=10)], 100)
    assert any("not approved" in violation for violation in violations)
    assert any("availability" in violation for violation in violations)
