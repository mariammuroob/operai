from types import SimpleNamespace

import benchmark
from config import ProviderConfig


def test_benchmark_uses_configured_model_and_records_llm_calls(tmp_path, monkeypatch):
    captured = {}

    class StubAgent:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.model = kwargs["model"]

        def run(self, request):
            return SimpleNamespace(status="COMPLETED", plan=None, message="ok", trace=[], metrics={"llm_calls": 1, "input_tokens": 4, "output_tokens": 2, "latency_ms": 1, "erp_tool_calls": 0})

    scenario = benchmark.Scenario("MOCK", "request", "ok", lambda result: True)
    config = ProviderConfig(api_key="mock-key", base_url="https://mock.invalid/v1", model="configured/provider-model")
    row = benchmark._run_llm(StubAgent, scenario, 1, "cold", None, 0, config)
    assert captured["model"] == "configured/provider-model"
    assert row["model"] == "configured/provider-model"
    assert row["llm_calls"] == 1
