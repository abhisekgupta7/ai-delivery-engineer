from app.orders import OutOfStock, place_order
from app.db import connect

db = connect()
db.execute("INSERT INTO customers (id, email, tier) VALUES (1, 'a@example.com', 'standard'), (2, 'b@example.com', 'vip')")
db.execute("INSERT INTO products (id, name, price_cents, stock) VALUES (1, 'Mug', 1000, 5), (2, 'Lamp', 2500, 1)")
db.commit()

place_order(db, 1, 2, 1)
assert db.execute("SELECT stock FROM products WHERE id = 2").fetchone()[0] == 0
try:
    place_order(db, 1, 1, 6)
except OutOfStock:
    pass
else:
    raise AssertionError("oversold")
