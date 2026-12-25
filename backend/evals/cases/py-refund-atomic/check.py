from app.orders import get_order, place_order
from app.refunds import refund_order
from app.db import connect

db = connect()
db.execute("INSERT INTO customers (id, email, tier) VALUES (1, 'a@example.com', 'standard'), (2, 'b@example.com', 'vip')")
db.execute("INSERT INTO products (id, name, price_cents, stock) VALUES (1, 'Mug', 1000, 5), (2, 'Lamp', 2500, 1)")
db.commit()

first = place_order(db, 1, 1, 2)
db.execute("UPDATE orders SET status = 'paid'")
db.commit()
assert refund_order(db, 1, first) == 2000
assert db.execute("SELECT stock FROM products WHERE id = 1").fetchone()[0] == 5

second = place_order(db, 1, 2, 1)
db.execute("UPDATE orders SET status = 'paid' WHERE id = ?", (second,))
db.execute("DELETE FROM products WHERE id = 2")
db.commit()
try:
    refund_order(db, 1, second)
except Exception:
    db.rollback()
assert get_order(db, 1, second)["status"] == "paid", "half a refund was saved"
