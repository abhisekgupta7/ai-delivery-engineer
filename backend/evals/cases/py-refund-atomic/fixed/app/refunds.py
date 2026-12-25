import sqlite3

from app.orders import get_order
from app.products import change_stock


class RefundError(ValueError):
    pass


def refund_order(
    db: sqlite3.Connection,
    customer_id: int,
    order_id: int,
) -> int:
    """Refund a paid order, return its items to stock, and give the amount."""
    order = get_order(db, customer_id, order_id)
    if order["status"] != "paid":
        raise RefundError("Only paid orders can be refunded.")
    with db:
        db.execute(
            "UPDATE orders SET status = 'refunded' WHERE id = ?",
            (order_id,),
        )
        change_stock(db, order["product_id"], order["quantity"])
    return order["total_cents"]
