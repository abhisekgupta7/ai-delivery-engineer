def line_total(price_cents: int, quantity: int) -> int:
    return price_cents * quantity


def apply_discount(total_cents: int, percent: int) -> int:
    """Return the total after taking off a whole-number percentage."""
    return total_cents - total_cents * percent // 100
