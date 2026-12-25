from dataclasses import dataclass
from datetime import date

from app.pricing import apply_discount


@dataclass(frozen=True)
class Coupon:
    code: str
    percent: int
    # The last day customers can use the coupon.
    last_valid_day: date


def is_valid(coupon: Coupon, today: date) -> bool:
    return today <= coupon.last_valid_day


def redeem(total_cents: int, coupon: Coupon, today: date) -> int:
    if not is_valid(coupon, today):
        raise ValueError("This coupon has expired.")
    return apply_discount(total_cents, coupon.percent)
