"""Build a deterministic sample retail database for demos, tests and evals.

Six tables: customers, categories, products, orders, order_items, returns.
Same seed -> byte-for-byte the same data, so eval gold answers stay stable.
"""

from __future__ import annotations

import datetime as dt
import pathlib
import random
import sqlite3

SCHEMA = """
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    full_name   TEXT NOT NULL,
    city        TEXT NOT NULL,
    country     TEXT NOT NULL,
    signup_date TEXT NOT NULL
);
CREATE TABLE categories (
    category_id INTEGER PRIMARY KEY,
    category_name TEXT NOT NULL
);
CREATE TABLE products (
    product_id   INTEGER PRIMARY KEY,
    product_name TEXT NOT NULL,
    category_id  INTEGER NOT NULL REFERENCES categories(category_id),
    list_price   REAL NOT NULL
);
CREATE TABLE orders (
    order_id    INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    order_date  TEXT NOT NULL,
    status      TEXT NOT NULL,
    channel     TEXT NOT NULL
);
CREATE TABLE order_items (
    order_id   INTEGER NOT NULL REFERENCES orders(order_id),
    product_id INTEGER NOT NULL REFERENCES products(product_id),
    quantity   INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    PRIMARY KEY (order_id, product_id)
);
CREATE TABLE returns (
    return_id   INTEGER PRIMARY KEY,
    order_id    INTEGER NOT NULL REFERENCES orders(order_id),
    product_id  INTEGER NOT NULL REFERENCES products(product_id),
    reason      TEXT NOT NULL,
    return_date TEXT NOT NULL
);
"""

CITIES = [
    ("Bengaluru", "India"), ("Mumbai", "India"), ("Delhi", "India"), ("Pune", "India"),
    ("London", "United Kingdom"), ("Manchester", "United Kingdom"),
    ("New York", "United States"), ("Austin", "United States"), ("Seattle", "United States"),
    ("Berlin", "Germany"), ("Singapore", "Singapore"), ("Dubai", "United Arab Emirates"),
]
FIRST = ["Aarav", "Diya", "Kabir", "Meera", "Rohan", "Anaya", "Liam", "Emma", "Noah", "Olivia",
         "Lukas", "Mia", "Wei", "Sara", "Omar", "Zara", "Arjun", "Isha", "Ethan", "Ava"]
LAST = ["Sharma", "Iyer", "Khan", "Patel", "Reddy", "Smith", "Jones", "Brown", "Müller",
        "Tan", "Lee", "Hassan", "Gupta", "Nair", "Wilson", "Garcia"]
CATALOG = {
    "Footwear": ["Running Shoe", "Trail Shoe", "Court Sneaker", "Slide Sandal", "Hiking Boot"],
    "Apparel": ["Dri-Fit Tee", "Fleece Hoodie", "Track Pant", "Rain Jacket", "Compression Tight"],
    "Accessories": ["Gym Bag", "Water Bottle", "Cap", "Crew Socks 3-Pack", "Wrist Band"],
    "Electronics": ["Fitness Band", "Wireless Earbuds", "Smart Scale", "Heart Rate Strap"],
    "Equipment": ["Yoga Mat", "Dumbbell Set", "Resistance Bands", "Jump Rope", "Foam Roller"],
}
PRICE = {"Footwear": (60, 180), "Apparel": (20, 120), "Accessories": (8, 60),
         "Electronics": (40, 250), "Equipment": (10, 150)}
STATUSES = ["delivered"] * 14 + ["shipped"] * 3 + ["cancelled"] * 2 + ["processing"]
CHANNELS = ["web"] * 5 + ["app"] * 4 + ["marketplace"] * 3
REASONS = ["wrong size", "damaged", "not as described", "changed mind", "late delivery"]


TABLES = ["customers", "categories", "products", "orders", "order_items", "returns"]

# PostgreSQL keeps money exact (NUMERIC), so ROUND(SUM(...), 2) means the same in both dialects.
SCHEMA_POSTGRES = (
    SCHEMA.replace("list_price   REAL", "list_price   NUMERIC(10,2)")
    .replace("unit_price REAL", "unit_price NUMERIC(10,2)")
)


def generate(seed: int = 42, n_customers: int = 250, n_orders: int = 2000) -> dict[str, list[tuple]]:
    """Every row of the sample database. Same seed, same rows, in either dialect."""
    rng = random.Random(seed)
    rows: dict[str, list[tuple]] = {t: [] for t in TABLES}

    start = dt.date(2025, 1, 1)
    for cid in range(1, n_customers + 1):
        city, country = rng.choice(CITIES)
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        signup = start + dt.timedelta(days=rng.randrange(0, 500))
        rows["customers"].append((cid, name, city, country, signup.isoformat()))

    products = []
    pid = 0
    for cat_id, (cat, items) in enumerate(CATALOG.items(), start=1):
        rows["categories"].append((cat_id, cat))
        lo, hi = PRICE[cat]
        for item in items:
            pid += 1
            price = round(rng.uniform(lo, hi), 2)
            products.append((pid, price))
            rows["products"].append((pid, item, cat_id, price))

    return_id = 0
    for oid in range(1, n_orders + 1):
        cid = rng.randint(1, n_customers)
        day = start + dt.timedelta(days=rng.randrange(0, 700))
        status = rng.choice(STATUSES)
        rows["orders"].append((oid, cid, day.isoformat(), status, rng.choice(CHANNELS)))
        for prod_id, price in rng.sample(products, rng.choice([1, 1, 1, 2, 2, 3])):
            discount = rng.choice([1.0, 1.0, 1.0, 0.9, 0.8])
            rows["order_items"].append(
                (oid, prod_id, rng.choice([1, 1, 1, 2, 3]), round(price * discount, 2)))
            if status == "delivered" and rng.random() < 0.08:
                return_id += 1
                rows["returns"].append((
                    return_id, oid, prod_id, rng.choice(REASONS),
                    (day + dt.timedelta(days=rng.randint(3, 30))).isoformat(),
                ))
    return rows


def build(path: str | pathlib.Path, seed: int = 42, **sizes) -> pathlib.Path:
    """Write the sample database to a SQLite file (replacing it)."""
    path = pathlib.Path(path)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    for table, rows in generate(seed, **sizes).items():
        if rows:
            marks = ",".join("?" * len(rows[0]))
            conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
    conn.commit()
    conn.close()
    return path


def build_postgres(url: str, seed: int = 42, **sizes) -> str:
    """Load the sample database into PostgreSQL's public schema (replacing those six tables).

    Needs a user that may create tables; groundsql itself then connects read-only.
    """
    import psycopg

    with psycopg.connect(url) as conn, conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS " + ", ".join(reversed(TABLES)) + " CASCADE")
        cur.execute(SCHEMA_POSTGRES)
        for table, rows in generate(seed, **sizes).items():
            if rows:
                marks = ",".join(["%s"] * len(rows[0]))
                cur.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
    return url


if __name__ == "__main__":
    import sys

    out = build(sys.argv[1] if len(sys.argv) > 1 else "shop.db")
    print(f"wrote {out}")
