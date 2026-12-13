"""Run metrics for the baseline agent. Token counts come only from API usage."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import time

from database import connect, initialize, DB_PATH


@dataclass
class RunMetrics:
    run_id: int | None = None
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    erp_tool_calls: int = 0
    latency_ms: float = 0.0
    _started: float = field(default_factory=time.perf_counter, repr=False)

    def record_llm(self, response) -> None:
        self.llm_calls += 1
        usage = getattr(response, "usage", None)
        if usage is None and isinstance(response, dict):
            usage = response.get("usage")
        if usage is not None:
            self.input_tokens += int(_usage_value(usage, "prompt_tokens", "input_tokens"))
            self.output_tokens += int(_usage_value(usage, "completion_tokens", "output_tokens"))

    def record_tool(self) -> None:
        self.erp_tool_calls += 1

    def finish(self, status: str, plan_id: str, path=None) -> dict:
        self.latency_ms = round((time.perf_counter() - self._started) * 1000, 3)
        db_path = path or DB_PATH
        initialize(db_path)
        db = connect(db_path)
        try:
            cursor = db.execute("INSERT INTO workflow_runs(plan_id, status, completed_at) VALUES (?, ?, ?)", (plan_id, status, datetime.now(timezone.utc).isoformat()))
            self.run_id = cursor.lastrowid
            values = {"llm_calls": self.llm_calls, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens, "latency_ms": self.latency_ms, "erp_tool_calls": self.erp_tool_calls}
            db.executemany("INSERT INTO usage_metrics(run_id, metric_name, metric_value) VALUES (?, ?, ?)", [(self.run_id, name, value) for name, value in values.items()])
            db.commit()
        finally:
            db.close()
        return {"run_id": self.run_id, **values}


def _usage_value(usage, *names):
    for name in names:
        if isinstance(usage, dict) and name in usage:
            return usage[name] or 0
        value = getattr(usage, name, None)
        if value is not None:
            return value
    return 0
