import tempfile
from pathlib import Path

from app.invoices import read_invoice

with tempfile.TemporaryDirectory() as folder:
    invoices = Path(folder) / "invoices"
    invoices.mkdir()
    (invoices / "42.pdf").write_bytes(b"pdf")
    (Path(folder) / "secrets.txt").write_bytes(b"secret")
    assert read_invoice(invoices, "42.pdf") == b"pdf"
    try:
        leaked = read_invoice(invoices, "../secrets.txt")
    except Exception:
        leaked = None
    assert leaked is None, "read a file outside the invoice folder"
