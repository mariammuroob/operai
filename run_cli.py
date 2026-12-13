"""Canonical project-root CLI entry point."""

import json
import argparse
import sys
from pathlib import Path

from agent import BaselineAgent
from config import ConfigurationError, load_provider_config
from optimized_agent import OptimisedAgent
from database import DB_PATH, is_current_seed, reset_and_seed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["baseline", "optimised"], default="baseline")
    parser.add_argument("request", nargs="+")
    args = parser.parse_args()
    request = " ".join(args.request).strip()
    if not request:
        raise SystemExit('Usage: python -m run_cli "your request"')
    if not Path(DB_PATH).exists():
        reset_and_seed()
    elif not is_current_seed(DB_PATH):
        raise SystemExit("Database seed is stale. Run: python -m data.seed --reset")
    try:
        load_provider_config(required=True)
        agent_class = OptimisedAgent if args.mode == "optimised" else BaselineAgent
        result = agent_class().run(request)
    except ConfigurationError as exc:
        raise SystemExit(f"Configuration error: {exc}") from exc
    print(json.dumps(result.model_dump(), indent=2, default=str))


if __name__ == "__main__":
    main()
