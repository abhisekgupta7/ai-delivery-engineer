from datetime import date

from app.coupons import Coupon, redeem

coupon = Coupon("SAVE10", 10, date(2026, 3, 31))
assert redeem(1000, coupon, date(2026, 3, 30)) == 900
assert redeem(1000, coupon, date(2026, 3, 31)) == 900
try:
    redeem(1000, coupon, date(2026, 4, 1))
except ValueError:
    pass
else:
    raise AssertionError("expired coupon accepted")
