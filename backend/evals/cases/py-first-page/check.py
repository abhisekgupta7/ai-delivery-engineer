from app.pagination import page_bounds, page_count

assert page_bounds(1, 20) == (20, 0)
assert page_bounds(3, 20) == (20, 40)
assert page_bounds(0, 20) == (20, 0)
assert page_count(41, 20) == 3
