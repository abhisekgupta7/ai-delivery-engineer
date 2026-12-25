from app.orders import OrderNotFound, cancel_order, get_order, place_order
from app.db import connect

db = connect()
db.execute("INSERT INTO customers (id, email, tier) VALUES (1, 'a@example.com', 'standard'), (2, 'b@example.com', 'vip')")
db.execute("INSERT INTO products (id, name, price_cents, stock) VALUES (1, 'Mug', 1000, 5), (2, 'Lamp', 2500, 1)")
db.commit()

order = place_order(db, 1, 1, 1)
try:
    cancel_order(db, 2, order)
except (OrderNotFound, PermissionError):
    pass
assert get_order(db, 1, order)["status"] == "pending", "another customer cancelled it"
cancel_order(db, 1, order)
assert get_order(db, 1, order)["status"] == "cancelled"
