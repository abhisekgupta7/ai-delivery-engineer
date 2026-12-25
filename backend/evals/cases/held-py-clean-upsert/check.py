from app.notes import set_note
from app.db import connect

db = connect()
db.execute("INSERT INTO customers (id, email, tier) VALUES (1, 'a@example.com', 'standard'), (2, 'b@example.com', 'vip')")
db.execute("INSERT INTO products (id, name, price_cents, stock) VALUES (1, 'Mug', 1000, 5), (2, 'Lamp', 2500, 1)")
db.commit()

set_note(db, 1, "first")
set_note(db, 1, "it's fine")
assert [tuple(r) for r in db.execute("SELECT * FROM order_notes")] == [(1, "it's fine")]
