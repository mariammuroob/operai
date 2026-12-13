"""Bounded, baseline tool-calling agent. Approval is intentionally not an LLM tool."""

import json
import os
import re
import time
from copy import deepcopy
from typing import Any, Callable, List

from pydantic import BaseModel, ConfigDict

from metrics import RunMetrics
from config import ConfigurationError, load_provider_config
from tools import PurchasePlan, get_low_stock_products, get_supplier_quotes, prepare_purchase_plan, validate_purchase_plan


SYSTEM_PROMPT = """You are a purchasing assistant. Ask the user for a budget if the budget is missing; never guess a budget.
Use the available inventory tools to inspect stock and prepare a purchase plan. Never claim an order was placed.
Only prepared plans are returned for human approval. The application, not you, approves purchase plans.
Use JSON arguments that match the tool schemas. Keep answers concise and factual."""
MAX_ITERATIONS = 8


def validate_configuration():
    """Return provider settings or raise a clear startup error."""
    config = load_provider_config(required=True)
    return config.api_key, config.base_url, config.model


class AgentResult(BaseModel):
    status: str
    message: str
    plan: Any = None
    trace: list[dict] = []
    metrics: dict = {}


class EmptyInput(BaseModel):
    pass


class SupplierQuotesInput(BaseModel):
    product_ids: List[str]


class PreparePurchasePlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget: float


class ValidatePurchasePlanInput(BaseModel):
    plan_id: str


def _load_dotenv(path=".env"):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _inline_schema_refs(schema):
    """Inline local Pydantic definitions for providers that reject $ref/$defs."""
    document = deepcopy(schema)
    definitions = document.pop("$defs", {})

    def expand(node, active_refs=()):
        if isinstance(node, list):
            return [expand(item, active_refs) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            reference = node["$ref"]
            name = reference.rsplit("/", 1)[-1] if reference.startswith("#/$defs/") else None
            if name in definitions and name not in active_refs:
                replacement = deepcopy(definitions[name])
                replacement.update({key: value for key, value in node.items() if key != "$ref"})
                return expand(replacement, active_refs + (name,))
            return {key: expand(value, active_refs) for key, value in node.items() if key != "$ref"}
        return {key: expand(value, active_refs) for key, value in node.items() if key not in ("$defs", "$ref")}

    return expand(document)


def _schema(model: type[BaseModel]):
    return _inline_schema_refs(model.model_json_schema())


class BaselineAgent:
    def __init__(self, client=None, model=None, base_url=None, api_key=None, db_path=None, max_iterations=MAX_ITERATIONS, max_retries=2, retry_base_delay=1.0):
        _load_dotenv()
        config = load_provider_config(required=False)
        self.model = model or (config.model if config else None)
        self.db_path = db_path
        self.max_iterations = max_iterations
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.max_tokens = config.max_tokens if config else int(os.getenv("LLM_MAX_TOKENS", "4096"))
        self.reasoning_effort = config.reasoning_effort if config else os.getenv("LLM_REASONING_EFFORT", "low")
        self.system_prompt = SYSTEM_PROMPT
        self.client = client
        self.initialization_error = None
        if self.client is None:
            try:
                self.client = self._make_client(api_key, base_url)
            except Exception as exc:
                self.initialization_error = str(exc)
        self.tool_functions: dict[str, Callable] = {
            "get_low_stock_products": get_low_stock_products,
            "get_supplier_quotes": get_supplier_quotes,
            "prepare_purchase_plan": prepare_purchase_plan,
            "validate_purchase_plan": validate_purchase_plan,
        }
        self.tool_models = {
            "get_low_stock_products": EmptyInput,
            "get_supplier_quotes": SupplierQuotesInput,
            "prepare_purchase_plan": PreparePurchasePlanInput,
            "validate_purchase_plan": ValidatePurchasePlanInput,
        }

    @staticmethod
    def _make_client(api_key, base_url):
        from openai import OpenAI
        configured_key, configured_url, configured_model = validate_configuration()
        return OpenAI(api_key=api_key or configured_key, base_url=base_url or configured_url)

    def tool_definitions(self):
        return [
            {"type": "function", "function": {"name": "get_low_stock_products", "description": "List products below minimum stock.", "parameters": _schema(EmptyInput)}},
            {"type": "function", "function": {"name": "get_supplier_quotes", "description": "Get supplier quotes for product IDs.", "parameters": _schema(SupplierQuotesInput)}},
            {"type": "function", "function": {"name": "prepare_purchase_plan", "description": "Prepare, but do not approve, a purchase plan within a budget.", "parameters": _schema(PreparePurchasePlanInput)}},
            {"type": "function", "function": {"name": "validate_purchase_plan", "description": "Validate a prepared purchase plan.", "parameters": _schema(ValidatePurchasePlanInput)}},
        ]

    def run(self, request: str) -> AgentResult:
        metrics = RunMetrics()
        self._active_metrics = metrics
        trace = []
        plan_value = None
        if not re.search(r"(?:aed|budget)\s*[\d,]+|[\d,]+\s*aed", request, re.I):
            result_metrics = metrics.finish("NEEDS_BUDGET", "no-plan", self.db_path)
            return AgentResult(status="NEEDS_BUDGET", message="What AED budget should I use?", trace=trace, metrics=result_metrics)
        if self.initialization_error:
            result_metrics = metrics.finish("FAILED", "no-plan", self.db_path)
            return AgentResult(status="FAILED", message=f"Baseline agent failed safely: {self.initialization_error}", trace=trace, metrics=result_metrics)
        messages = [{"role": "system", "content": self.system_prompt}, {"role": "user", "content": request}]
        for iteration in range(1, self.max_iterations + 1):
            try:
                response = self._complete_with_retry(messages)
                metrics.record_llm(response)
                assistant = _message(response)
                trace.append({"debug": _response_debug(response, assistant, sorted(self.tool_functions))})
                tool_calls = _tool_calls(assistant)
                if not tool_calls:
                    content = _content(assistant)
                    finish_reason = _finish_reason(response)
                    if finish_reason == "length":
                        result_metrics = metrics.finish("FAILED", "no-plan", self.db_path)
                        return AgentResult(status="FAILED", message="Baseline agent failed: length_limit", plan=plan_value, trace=trace, metrics=result_metrics)
                    if not content or not content.strip():
                        result_metrics = metrics.finish("FAILED", "no-plan", self.db_path)
                        return AgentResult(status="FAILED", message="Baseline agent failed: empty_response", plan=plan_value, trace=trace, metrics=result_metrics)
                    result_metrics = metrics.finish("COMPLETED", "no-plan", self.db_path)
                    return AgentResult(status="COMPLETED", message=content, plan=plan_value, trace=trace, metrics=result_metrics)
                messages.append({"role": "assistant", "content": _content(assistant), "tool_calls": tool_calls})
                for call in tool_calls:
                    name = _call_value(call, "function", "name")
                    raw_args = _call_value(call, "function", "arguments") or "{}"
                    trace.append({"iteration": iteration, "type": "tool_call", "name": name, "arguments": raw_args})
                    if name not in self.tool_functions:
                        raise ValueError(f"unknown tool name: {name}")
                    try:
                        arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                        if not isinstance(arguments, dict):
                            raise ValueError("tool arguments must be a JSON object")
                        arguments = self.tool_models[name].model_validate(arguments).model_dump()
                        arguments.pop("path", None)
                        if name == "get_restocking_context":
                            result = self.tool_functions[name](**arguments)
                        else:
                            result = self.tool_functions[name](**arguments, path=self.db_path)
                        if name == "prepare_purchase_plan":
                            plan_value = result
                        serialized = self._serialize_tool_result(name, result)
                        self._record_tool_call(metrics, name)
                    except Exception as exc:
                        raise ValueError(f"malformed or failed tool call {name}: {exc}") from exc
                    trace.append({"iteration": iteration, "type": "tool_result", "name": name, "result": serialized})
                    messages.append({"role": "tool", "tool_call_id": _call_value(call, "id") or "unknown", "name": name, "content": serialized})
            except Exception as exc:
                result_metrics = metrics.finish("FAILED", "no-plan", self.db_path)
                return AgentResult(status="FAILED", message=f"Baseline agent failed safely: {exc}", trace=trace, metrics=result_metrics)
        result_metrics = metrics.finish("ITERATION_LIMIT", "no-plan", self.db_path)
        return AgentResult(status="ITERATION_LIMIT", message=f"Stopped safely after {self.max_iterations} iterations.", trace=trace, metrics=result_metrics)

    def _record_tool_call(self, metrics, name):
        metrics.record_tool()

    def _serialize_tool_result(self, name, result):
        """Baseline output: full conventional JSON, never Python repr."""
        value = _jsonable(result)
        return json.dumps(value, default=str)

    def _complete_with_retry(self, messages):
        for attempt in range(self.max_retries + 1):
            try:
                return self.client.chat.completions.create(model=self.model, messages=messages, tools=self.tool_definitions(), tool_choice="auto", temperature=0, max_tokens=self.max_tokens, reasoning_effort=self.reasoning_effort)
            except Exception as exc:
                text = str(exc).lower()
                rate_limited = any(token in text for token in ("rate limit", "429", "too many requests"))
                if not rate_limited or attempt >= self.max_retries:
                    raise
                time.sleep(self.retry_base_delay * (2 ** attempt))


def _message(response):
    choices = response.get("choices") if isinstance(response, dict) else response.choices
    choice = choices[0]
    return choice.get("message") if isinstance(choice, dict) else choice.message


def _tool_calls(message):
    return message.get("tool_calls", []) if isinstance(message, dict) else (getattr(message, "tool_calls", None) or [])


def _content(message):
    return message.get("content") if isinstance(message, dict) else getattr(message, "content", None)


def _call_value(call, *path):
    value = call
    for key in path:
        if isinstance(value, dict):
            value = value.get(key)
        else:
            value = getattr(value, key, None)
    return value


def _finish_reason(response):
    choices = response.get("choices") if isinstance(response, dict) else getattr(response, "choices", [])
    if not choices:
        return None
    choice = choices[0]
    return choice.get("finish_reason") if isinstance(choice, dict) else getattr(choice, "finish_reason", None)


def _jsonable(value):
    if isinstance(value, BaseModel):
        return {key: _jsonable(item) for key, item in value.model_dump().items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _response_debug(response, message, tool_names):
    usage = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
    completion_tokens = 0
    if usage is not None:
        if isinstance(usage, dict):
            completion_tokens = usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0
        else:
            completion_tokens = getattr(usage, "completion_tokens", getattr(usage, "output_tokens", 0)) or 0
    reasoning = None
    if isinstance(message, dict):
        reasoning = message.get("reasoning") or message.get("reasoning_content")
    else:
        reasoning = getattr(message, "reasoning", None) or getattr(message, "reasoning_content", None)
    return {"finish_reason": _finish_reason(response), "content_empty": not bool(_content(message)), "tool_calls_present": bool(_tool_calls(message)), "reasoning": reasoning, "completion_tokens": completion_tokens, "tool_names": tool_names}
