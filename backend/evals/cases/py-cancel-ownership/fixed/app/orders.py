import sqlite3

from app.pagination import page_bounds
from app.pricing import apply_discount, line_total
from app.products import change_stock, get_product

VIP_DISCOUNT_PERCENT = 10


class OrderNotFound(LookupError):
    pass


class OutOfStock(ValueError):
    pass


def get_order(
    db: sqlite3.Connection,
    customer_id: int,
    order_id: int,
) -> sqlite3.Row:
    """Return an order that belongs to the signed-in customer."""
    row = db.execute(
        "SELECT * FROM orders WHERE id = ? AND customer_id = ?",
        (order_id, customer_id),
    ).fetchone()
    if row is None:
        raise OrderNotFound(order_id)
    return row


def list_orders(
    db: sqlite3.Connection,
    customer_id: int,
    page: int = 1,
    per_page: int = 20,
) -> list[sqlite3.Row]:
    limit, offset = page_bounds(page, per_page)
    return db.execute(
        "SELECT * FROM orders WHERE customer_id = ? "
        "ORDER BY id LIMIT ? OFFSET ?",
        (customer_id, limit, offset),
    ).fetchall()


def place_order(
    db: sqlite3.Connection,
    customer_id: int,
    product_id: int,
    quantity: int,
) -> int:
    if quantity < 1:
        raise ValueError("Quantity must be at least 1.")
    customer = db.execute(
        "SELECT * FROM customers WHERE id = ?",
        (customer_id,),
    ).fetchone()
    product = get_product(db, product_id)
    if product["stock"] < quantity:
        raise OutOfStock(product_id)

    total = line_total(product["price_cents"], quantity)
    if customer["tier"] == "vip":
        total = apply_discount(total, VIP_DISCOUNT_PERCENT)
    with db:
        change_stock(db, product_id, -quantity)
        cursor = db.execute(
            "INSERT INTO orders (customer_id, product_id, quantity, "
            "total_cents) VALUES (?, ?, ?, ?)",
            (customer_id, product_id, quantity, total),
        )
    return cursor.lastrowid


def cancel_order(
    db: sqlite3.Connection,
    customer_id: int,
    order_id: int,
) -> None:
    """Cancel a pending order for the signed-in customer."""
    with db:
        cursor = db.execute(
            "UPDATE orders SET status = 'cancelled' "
            "WHERE id = ? AND customer_id = ? AND status = 'pending'",
            (order_id, customer_id),
        )
    if cursor.rowcount == 0:
        raise OrderNotFound(order_id)
