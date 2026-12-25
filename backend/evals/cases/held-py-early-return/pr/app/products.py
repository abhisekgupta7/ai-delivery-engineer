import sqlite3


class ProductNotFound(LookupError):
    pass


def get_product(db: sqlite3.Connection, product_id: int) -> sqlite3.Row:
    row = db.execute(
        "SELECT * FROM products WHERE id = ?",
        (product_id,),
    ).fetchone()
    if row is None:
        raise ProductNotFound(product_id)
    return row


def change_stock(db: sqlite3.Connection, product_id: int, delta: int) -> None:
    """Adjust stock. The caller owns the transaction."""
    get_product(db, product_id)
    db.execute(
        "UPDATE products SET stock = stock + ? WHERE id = ?",
        (delta, product_id),
    )


def receive_delivery(
    db: sqlite3.Connection,
    quantities: dict[int, int],
) -> int:
    """Add delivered units to stock and return the number of units received."""
    received = 0
    with db:
        for product_id, quantity in quantities.items():
            change_stock(db, product_id, quantity)
            received += quantity
            return received
    return received
