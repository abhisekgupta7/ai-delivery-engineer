import sqlite3


class ProductNotFound(LookupError):
    pass


def get_product(
    db: sqlite3.Connection,
    product_id: int,
) -> sqlite3.Row | None:
    """Return a product, or None when it is no longer sold."""
    return db.execute(
        "SELECT * FROM products WHERE id = ?",
        (product_id,),
    ).fetchone()


def change_stock(db: sqlite3.Connection, product_id: int, delta: int) -> None:
    """Adjust stock. The caller owns the transaction."""
    if get_product(db, product_id) is None:
        raise ProductNotFound(product_id)
    db.execute(
        "UPDATE products SET stock = stock + ? WHERE id = ?",
        (delta, product_id),
    )
