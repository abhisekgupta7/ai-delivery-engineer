from pathlib import Path


def read_invoice(invoice_dir: Path, name: str) -> bytes:
    """Return an invoice PDF. The name comes from the download URL."""
    root = invoice_dir.resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise FileNotFoundError(name)
    return path.read_bytes()
