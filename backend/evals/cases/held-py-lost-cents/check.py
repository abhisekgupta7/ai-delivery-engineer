from app.split import split_evenly

assert split_evenly(900, 3) == [300, 300, 300]
parts = split_evenly(1000, 3)
assert sum(parts) == 1000 and max(parts) - min(parts) <= 1
