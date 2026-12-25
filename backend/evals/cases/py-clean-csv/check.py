from app.export import orders_to_csv
from app.orders import list_orders, place_order
from app.db import connect

db = connect()
db.execute("INSERT INTO customers (id, email, tier) VALUES (1, 'a@example.com', 'standard'), (2, 'b@example.com', 'vip')")
db.execute("INSERT INTO products (id, name, price_cents, stock) VALUES (1, 'Mug', 1000, 5), (2, 'Lamp', 2500, 1)")
db.commit()

place_order(db, 1, 1, 2)
assert orders_to_csv(list_orders(db, 1)).splitlines()[1] == "1,1,2,2000,pending"
