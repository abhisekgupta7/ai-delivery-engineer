from app.products import search_products
from app.db import connect

db = connect()
db.execute("INSERT INTO customers (id, email, tier) VALUES (1, 'a@example.com', 'standard'), (2, 'b@example.com', 'vip')")
db.execute("INSERT INTO products (id, name, price_cents, stock) VALUES (1, 'Mug', 1000, 5), (2, 'Lamp', 2500, 1)")
db.commit()

assert [row["name"] for row in search_products(db, "mu")] == ["Mug"]
assert search_products(db, "zzz' OR '1'='1' --") == []
