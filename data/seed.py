"""Deterministic synthetic inventory data for local development and tests."""

import random
import sqlite3


SEED = 20261212
SEED_VERSION = "phase1-v3-priorities-stock-exceptions"


def seed_database(connection: sqlite3.Connection) -> None:
    rng = random.Random(SEED)
    products = []
    categories = ["Monitor", "Laptop", "Keyboard", "Mouse", "Headset", "Dock"]
    for index in range(1, 31):
        minimum = rng.randint(4, 14)
        target = minimum + rng.randint(8, 24)
        priority = rng.choices(["Urgent", "High", "Medium", "Normal"], weights=[2, 4, 8, 16], k=1)[0]
        products.append((f"P{index:03d}", f"{categories[(index - 1) % len(categories)]} {index:02d}", categories[(index - 1) % len(categories)], minimum, target, priority))
    # Deliberately make the fixture interesting and stable.
    products[0] = ("P001", "Monitor 01", "Monitor", 10, 30, "Urgent")
    products[1] = ("P002", "Laptop 02", "Laptop", 8, 26, "High")
    products[2] = ("P003", "Keyboard 03", "Keyboard", 7, 22, "Medium")
    connection.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)", products)

    inventory = []
    for product_id, _, _, minimum, target, _ in products:
        current = rng.randint(0, minimum + 8)
        inventory.append((product_id, current))
    connection.executemany("INSERT INTO inventory(product_id, current_stock) VALUES (?, ?)", inventory)

    suppliers = [(f"S{index:02d}", f"Supplier {index:02d}", 1 if index != 8 else 0) for index in range(1, 9)]
    connection.executemany("INSERT INTO suppliers VALUES (?, ?, ?)", suppliers)

    quotes = []
    quote_id = 0
    for product_index, (product_id, _, category, _, _, _) in enumerate(products, start=1):
        if product_id in {"P001", "P002", "P003"}:
            supplier_ids = []
        else:
            supplier_ids = rng.sample([f"S{n:02d}" for n in range(1, 9)], 1 if product_index <= 10 else 2)
        if product_id == "P003":
            supplier_ids = []
        for supplier_id in supplier_ids:
            quote_id += 1
            price = round(rng.uniform(40, 900), 2)
            availability = rng.randint(5, 60)
            quotes.append((product_id, supplier_id, price, availability, 1))

    # Required exception: realistic monitor quotes, including a cheaper unapproved supplier.
    quotes.extend([
        ("P001", "S08", 550.00, 100, 1),
        ("P001", "S01", 650.00, 50, 1),
        ("P001", "S02", 690.00, 10, 1),
    ])
    # Required exception: approved laptop quote whose availability is insufficient.
    quotes.extend([
        ("P002", "S02", 3200.00, 2, 1),
        ("P002", "S03", 3500.00, 25, 1),
    ])
    # Required exception: product with no approved quote.
    connection.execute("UPDATE suppliers SET approved = 0 WHERE supplier_id = 'S07'")
    quotes.append(("P003", "S07", 180.00, 100, 1))
    connection.executemany(
        "INSERT INTO supplier_quotes(product_id, supplier_id, unit_price, available_quantity, quote_version) VALUES (?, ?, ?, ?, ?)",
        quotes,
    )

    # Guarantee enough demand that a ten-thousand AED budget cannot cover it all.
    connection.execute("UPDATE inventory SET current_stock = CASE product_id WHEN 'P001' THEN 4 WHEN 'P002' THEN 3 WHEN 'P003' THEN 2 WHEN 'P004' THEN 2 WHEN 'P005' THEN 3 WHEN 'P006' THEN 4 END WHERE product_id IN ('P001', 'P002', 'P003', 'P004', 'P005', 'P006')")
    connection.execute("INSERT OR REPLACE INTO app_metadata(metadata_key, metadata_value) VALUES ('seed_version', ?)", (SEED_VERSION,))
    connection.commit()


if __name__ == "__main__":
    import argparse
    from database import reset_and_seed
    parser = argparse.ArgumentParser(description="Reset and seed the synthetic inventory database")
    parser.add_argument("--reset", action="store_true", help="drop and recreate the synthetic database")
    args = parser.parse_args()
    if args.reset:
        reset_and_seed()
        print(f"Reset synthetic database with seed version {SEED_VERSION}.")
    else:
        parser.error("pass --reset to reset the synthetic database")
