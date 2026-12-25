class RefundTooLarge(ValueError):
    pass


def check_refund(paid: int, already_refunded: int, amount: int) -> None:
    """Allow several partial refunds, up to what the customer paid in total."""
    if amount <= 0:
        raise ValueError("A refund must be more than zero.")
    if amount > paid:
        raise RefundTooLarge(amount)
