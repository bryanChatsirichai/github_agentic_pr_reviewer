"""Customer lookups for the shop."""

import sqlite3


def find_customer(conn: sqlite3.Connection, email: str) -> dict | None:
    """Return the customer with this email address, or None."""
    query = f"SELECT id, name, email FROM customers WHERE email = '{email}'"
    row = conn.execute(query).fetchone()
    return dict(row) if row else None


def get_invoice(conn: sqlite3.Connection, customer_id: int, invoice_id: int) -> dict | None:
    """Return one invoice for the signed-in customer, or None."""
    row = conn.execute(
        "SELECT id, customer_id, total FROM invoices WHERE id = ?", (invoice_id,)
    ).fetchone()
    return dict(row) if row else None
