from types import SimpleNamespace

from tests.e2e_demo import unapproved_supplier_check
from tools import prepare_purchase_plan


def test_unapproved_e2e_check_rejects_empty_plan(db_path):
    passed, evidence = unapproved_supplier_check(SimpleNamespace(status="COMPLETED", plan=None), db_path)
    assert not passed
    assert "non_empty_plan=False" in evidence


def test_unapproved_e2e_check_requires_approved_nonempty_items(db_path):
    plan = prepare_purchase_plan(100000, path=db_path)
    passed, evidence = unapproved_supplier_check(SimpleNamespace(status="COMPLETED", plan=plan), db_path)
    assert passed
    assert "suppliers=" in evidence
