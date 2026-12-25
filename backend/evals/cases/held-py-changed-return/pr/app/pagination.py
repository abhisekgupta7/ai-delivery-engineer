MAX_PER_PAGE = 100


def page_bounds(page: int, per_page: int) -> tuple[int, int]:
    """Return (start, end) row positions for a page. Pages start at 1."""
    page = max(page, 1)
    per_page = min(max(per_page, 1), MAX_PER_PAGE)
    start = (page - 1) * per_page
    return start, start + per_page
