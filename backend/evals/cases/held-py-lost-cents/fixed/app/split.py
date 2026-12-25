def split_evenly(total_cents: int, people: int) -> list[int]:
    """Split a bill. The parts differ by at most a cent and add up to it."""
    if people < 1:
        raise ValueError("At least one person must pay.")
    share, extra = divmod(total_cents, people)
    return [share + (index < extra) for index in range(people)]
