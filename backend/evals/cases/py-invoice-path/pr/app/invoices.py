from pathlib import Path


def read_invoice(invoice_dir: Path, name: str) -> bytes:
    """Return an invoice PDF. The name comes from the download URL."""
    path = invoice_dir / name
    if not path.is_file():
        raise FileNotFoundError(name)
    return path.read_bytes()
