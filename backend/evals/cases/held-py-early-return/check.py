from app.products import receive_delivery
from app.db import connect

db = connect()
db.execute("INSERT INTO customers (id, email, tier) VALUES (1, 'a@example.com', 'standard'), (2, 'b@example.com', 'vip')")
db.execute("INSERT INTO products (id, name, price_cents, stock) VALUES (1, 'Mug', 1000, 5), (2, 'Lamp', 2500, 1)")
db.commit()

assert receive_delivery(db, {1: 5, 2: 3}) == 8
assert [r[0] for r in db.execute("SELECT stock FROM products ORDER BY id")] == [10, 4]
assert receive_delivery(db, {}) == 0
