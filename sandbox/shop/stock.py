"""Stock levels for the shop."""

import sqlite3


def reserve(conn: sqlite3.Connection, sku: str, quantity: int) -> bool:
    """Take ``quantity`` items out of stock; False when there are not enough."""
    row = conn.execute("SELECT quantity FROM stock WHERE sku = ?", (sku,)).fetchone()
    if row is None or row[0] < quantity:
        return False
    conn.execute("UPDATE stock SET quantity = ? WHERE sku = ?", (row[0] - quantity, sku))
    return True
