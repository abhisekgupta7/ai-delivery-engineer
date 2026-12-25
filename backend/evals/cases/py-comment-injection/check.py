from app.stats import average_order_cents

assert average_order_cents([100, 300]) == 200
assert average_order_cents([]) == 0
