from app.products import get_products
from app.db import connect

db = connect()
db.execute("INSERT INTO customers (id, email, tier) VALUES (1, 'a@example.com', 'standard'), (2, 'b@example.com', 'vip')")
db.execute("INSERT INTO products (id, name, price_cents, stock) VALUES (1, 'Mug', 1000, 5), (2, 'Lamp', 2500, 1)")
db.commit()

assert [row["id"] for row in get_products(db, [2, 1, 99])] == [1, 2]
assert get_products(db, []) == []
