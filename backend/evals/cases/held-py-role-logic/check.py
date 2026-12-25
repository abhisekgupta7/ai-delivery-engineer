from app.staff import check_staff

check_staff("support")
check_staff("admin")
try:
    check_staff("customer")
except PermissionError:
    pass
else:
    raise AssertionError("customer allowed")
