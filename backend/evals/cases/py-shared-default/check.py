from app.reports import totals_by_status

rows = [{"status": "paid", "total_cents": 500}]
assert totals_by_status(rows) == {"paid": 500}
assert totals_by_status(rows) == {"paid": 500}, "totals leaked between calls"
assert totals_by_status(rows, {"paid": 100}) == {"paid": 600}
