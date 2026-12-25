import sqlite3


def find_customer_id(db: sqlite3.Connection, email: str) -> int | None:
    """Return the customer's id, or None when nobody uses this address."""
    row = db.execute(
        "SELECT id FROM customers WHERE email = ?",
        (email,),
    ).fetchone()
    return row["id"] if row else None
