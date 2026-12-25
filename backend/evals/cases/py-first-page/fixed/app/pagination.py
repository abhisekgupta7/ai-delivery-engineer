MAX_PER_PAGE = 100


def page_bounds(page: int, per_page: int) -> tuple[int, int]:
    """Return (limit, offset) for a page. Pages start at 1."""
    limit = min(max(per_page, 1), MAX_PER_PAGE)
    offset = (max(page, 1) - 1) * limit
    return limit, offset


def page_count(total: int, per_page: int) -> int:
    """Return how many pages are needed to show every item."""
    limit = min(max(per_page, 1), MAX_PER_PAGE)
    return (total + limit - 1) // limit
