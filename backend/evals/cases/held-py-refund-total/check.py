from app.partial_refunds import check_refund

check_refund(1000, 0, 1000)
check_refund(1000, 400, 600)
try:
    check_refund(1000, 600, 600)
except ValueError:
    pass
else:
    raise AssertionError("refunded more than was paid")
