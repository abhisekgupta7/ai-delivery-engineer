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


def get_products(
    db: sqlite3.Connection,
    product_ids: list[int],
) -> list[sqlite3.Row]:
    """Return the products that exist, ordered by id."""
    if not product_ids:
        return []
    placeholders = ", ".join("?" for _ in product_ids)
    return db.execute(
        f"SELECT * FROM products WHERE id IN ({placeholders}) ORDER BY id",
        product_ids,
    ).fetchall()
