"""Demo logins. In the real product these come from the Eruna app's own login."""
USERS = {
    "asha": {"name": "Asha", "role": "super_admin", "modules": ["attendance", "leave", "payslip"], "department": None},
    "vikram": {"name": "Vikram", "role": "admin", "modules": ["attendance", "leave"], "department": None},
    "neha": {"name": "Neha", "role": "department_admin", "modules": ["attendance", "leave"], "department": "Sales"},
    "rahul": {"name": "Rahul", "role": "employee", "modules": [], "department": None},
}


def get(user_id):
    u = USERS.get(user_id or "")
    return {"id": user_id, **u} if u else None
