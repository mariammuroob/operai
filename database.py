"""SQLite schema and small database helpers for the replenishment workflow."""

from pathlib import Path
import sqlite3
from typing import Optional


DB_PATH = Path(__file__).with_name("inventory.db")


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS products (
    product_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    minimum_stock INTEGER NOT NULL CHECK (minimum_stock >= 0),
    target_stock INTEGER NOT NULL CHECK (target_stock >= minimum_stock),
    priority TEXT NOT NULL DEFAULT 'Normal'
);

CREATE TABLE IF NOT EXISTS inventory (
    product_id TEXT PRIMARY KEY REFERENCES products(product_id),
    current_stock INTEGER NOT NULL CHECK (current_stock >= 0),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS suppliers (
    supplier_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    approved INTEGER NOT NULL CHECK (approved IN (0, 1))
);

CREATE TABLE IF NOT EXISTS supplier_quotes (
    quote_id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT NOT NULL REFERENCES products(product_id),
    supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
    unit_price REAL NOT NULL CHECK (unit_price >= 0),
    available_quantity INTEGER NOT NULL CHECK (available_quantity >= 0),
    quote_version INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS purchase_orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    plan_id TEXT NOT NULL,
    status TEXT NOT NULL,
    total_cost REAL NOT NULL CHECK (total_cost >= 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS purchase_order_items (
    order_item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES purchase_orders(order_id),
    product_id TEXT NOT NULL REFERENCES products(product_id),
    supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price REAL NOT NULL CHECK (unit_price >= 0),
    quote_version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS usage_metrics (
    metric_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES workflow_runs(run_id),
    metric_name TEXT NOT NULL,
    metric_value REAL NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS prepared_plans (
    plan_id TEXT PRIMARY KEY,
    plan_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS app_metadata (
    metadata_key TEXT PRIMARY KEY,
    metadata_value TEXT NOT NULL
);
"""


def connect(path: Optional[Path] = None) -> sqlite3.Connection:
    connection = sqlite3.connect(str(path or DB_PATH))
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize(path: Optional[Path] = None) -> None:
    connection = connect(path)
    try:
        connection.executescript(SCHEMA)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(products)").fetchall()}
        if "priority" not in columns:
            connection.execute("ALTER TABLE products ADD COLUMN priority TEXT NOT NULL DEFAULT 'Normal'")
            connection.commit()
    finally:
        connection.close()


def reset_and_seed(path: Optional[Path] = None) -> None:
    """Recreate the database and load the deterministic fixture data."""
    from data.seed import seed_database

    connection = connect(path)
    try:
        connection.executescript(
            """
            DROP TABLE IF EXISTS usage_metrics;
            DROP TABLE IF EXISTS prepared_plans;
            DROP TABLE IF EXISTS app_metadata;
            DROP TABLE IF EXISTS workflow_runs;
            DROP TABLE IF EXISTS purchase_order_items;
            DROP TABLE IF EXISTS purchase_orders;
            DROP TABLE IF EXISTS supplier_quotes;
            DROP TABLE IF EXISTS inventory;
            DROP TABLE IF EXISTS suppliers;
            DROP TABLE IF EXISTS products;
            """
        )
        connection.executescript(SCHEMA)
        seed_database(connection)
    finally:
        connection.close()


def is_current_seed(path: Optional[Path] = None) -> bool:
    """Return whether the database carries the current deterministic seed marker."""
    initialize(path)
    connection = connect(path)
    try:
        row = connection.execute("SELECT metadata_value FROM app_metadata WHERE metadata_key = 'seed_version'").fetchone()
        from data.seed import SEED_VERSION
        return bool(row and row["metadata_value"] == SEED_VERSION)
    finally:
        connection.close()


if __name__ == "__main__":
    reset_and_seed()
