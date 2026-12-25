def line_total(price_cents: int, quantity: int) -> int:
    return price_cents * quantity


def apply_discount(total_cents: int, rate: float) -> int:
    """Return the total after taking off a rate, such as 0.125 for 12.5%."""
    return total_cents - round(total_cents * rate)
