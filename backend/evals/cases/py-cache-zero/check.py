from app.cache import TTLCache

calls = []


def load():
    calls.append(1)
    return 0


cache = TTLCache(60, clock=lambda: 0.0)
assert cache.get_or_load("stock:1", load) == 0
assert cache.get_or_load("stock:1", load) == 0
assert len(calls) == 1, "a cached 0 was loaded again"
