"""SQLite data layer: schema, seed data and small query helpers."""

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    tier TEXT NOT NULL DEFAULT 'standard'
);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL,            -- processing | shipped | delivered | cancelled
    total REAL NOT NULL,
    refunded REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    carrier TEXT,
    tracking_number TEXT,
    shipping_address TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    qty INTEGER NOT NULL,
    price REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tracking_events (
    id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(id),
    at TEXT NOT NULL,
    location TEXT NOT NULL,
    description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(id),
    amount REAL NOT NULL,            -- paid out to the customer (after any return fee)
    gross REAL NOT NULL,             -- amount of the order being refunded
    reason TEXT NOT NULL,
    status TEXT NOT NULL,            -- approved | pending_review | rejected
    created_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by TEXT
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    customer_id INTEGER,
    category TEXT NOT NULL,
    priority TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    customer_id INTEGER,
    started_at TEXT NOT NULL,
    turns INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    escalated INTEGER NOT NULL DEFAULT 0,
    resolved INTEGER NOT NULL DEFAULT 0,
    total_latency_ms INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    rating INTEGER
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,              -- user | assistant | tool
    content TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    conversation_id TEXT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""

_lock = threading.Lock()


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


@contextmanager
def connect(db_path: Path | None = None):
    path = db_path or settings.db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with _lock:
            yield conn
            conn.commit()
    finally:
        conn.close()


def init_db(db_path: Path | None = None, reset: bool = False) -> None:
    path = db_path or settings.db_path
    if reset and path.exists():
        path.unlink()
    with connect(path) as conn:
        conn.executescript(_SCHEMA)
        if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
            _seed(conn)


def _seed(conn: sqlite3.Connection) -> None:
    t = now()
    customers = [
        (1, "Aisha Khan", "aisha@example.com", "gold"),
        (2, "Rahul Mehta", "rahul@example.com", "standard"),
        (3, "Emma Brown", "emma@example.com", "standard"),
        (4, "Diego Alvarez", "diego@example.com", "gold"),
    ]
    conn.executemany("INSERT INTO customers VALUES (?,?,?,?)", customers)

    def order(oid, cid, status, created_days_ago, delivered_days_ago, carrier, tracking, address, items):
        total = round(sum(q * p for _, _, q, p in items), 2)
        conn.execute(
            "INSERT INTO orders (id, customer_id, status, total, created_at, delivered_at, carrier,"
            " tracking_number, shipping_address) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                oid, cid, status, total,
                iso(t - timedelta(days=created_days_ago)),
                iso(t - timedelta(days=delivered_days_ago)) if delivered_days_ago is not None else None,
                carrier, tracking, address,
            ),
        )
        conn.executemany(
            "INSERT INTO order_items (order_id, sku, name, qty, price) VALUES (?,?,?,?,?)",
            [(oid, sku, name, q, p) for sku, name, q, p in items],
        )

    order("ORD-1001", 1, "delivered", 12, 7, "BlueDart", "BD123456789", "12 MG Road, Bengaluru 560001",
          [("HP-200", "Wireless Headphones", 1, 39.99), ("CB-USB", "USB-C Cable", 2, 7.50)])
    order("ORD-1002", 1, "shipped", 3, None, "DHL", "DHL55501234", "12 MG Road, Bengaluru 560001",
          [("SW-400", "Smart Watch Series 4", 1, 189.00)])
    order("ORD-1003", 2, "processing", 1, None, None, None, "44 Park Street, Kolkata 700016",
          [("BP-10", "Laptop Backpack", 1, 49.00), ("MS-01", "Wireless Mouse", 1, 19.99)])
    order("ORD-1004", 3, "delivered", 60, 55, "UPS", "1Z999AA10123456784", "8 King St, London EC2V 8EY",
          [("KB-77", "Mechanical Keyboard", 1, 129.00)])
    order("ORD-1005", 4, "delivered", 9, 4, "FedEx", "FX7788990011", "230 Calle Mayor, Madrid 28013",
          [("CM-HD", "4K Webcam", 1, 89.00), ("TR-01", "Mini Tripod", 1, 15.00)])
    order("ORD-1006", 2, "cancelled", 20, None, None, None, "44 Park Street, Kolkata 700016",
          [("PB-20", "Power Bank 20000mAh", 1, 35.00)])

    events = [
        ("ORD-1001", 11, "Mumbai Hub", "Picked up by carrier"),
        ("ORD-1001", 9, "Bengaluru Hub", "Arrived at destination hub"),
        ("ORD-1001", 7, "Bengaluru", "Delivered - left with security"),
        ("ORD-1002", 2, "Singapore", "Picked up by carrier"),
        ("ORD-1002", 1, "Delhi Customs", "Held at customs - awaiting clearance"),
        ("ORD-1004", 58, "Manchester", "Picked up by carrier"),
        ("ORD-1004", 55, "London", "Delivered - signed by E. Brown"),
        ("ORD-1005", 7, "Barcelona", "Picked up by carrier"),
        ("ORD-1005", 4, "Madrid", "Delivered to front door"),
    ]
    conn.executemany(
        "INSERT INTO tracking_events (order_id, at, location, description) VALUES (?,?,?,?)",
        [(o, iso(t - timedelta(days=d)), loc, desc) for o, d, loc, desc in events],
    )


def audit(conn: sqlite3.Connection, conversation_id: str | None, actor: str, action: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO audit_log (conversation_id, at, actor, action, detail) VALUES (?,?,?,?,?)",
        (conversation_id, iso(now()), actor, action, detail),
    )
