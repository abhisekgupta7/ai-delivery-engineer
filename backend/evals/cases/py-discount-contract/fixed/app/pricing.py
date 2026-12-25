def line_total(price_cents: int, quantity: int) -> int:
    return price_cents * quantity


def apply_discount(total_cents: int, percent: float) -> int:
    """Return the total after taking off a percentage, such as 12.5."""
    return total_cents - round(total_cents * percent / 100)
