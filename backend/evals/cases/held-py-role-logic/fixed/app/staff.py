def check_staff(role: str) -> None:
    """Allow support staff and admins. Raise PermissionError for anyone else."""
    if role != "support" and role != "admin":
        raise PermissionError(role)
