"""The fixed, tested HRMS queries the agent may run. No real HRMS is connected yet, so they are switched off, and
run only on made-up data in the tests (SAMPLE_DATA=yes). Connect the real HRMS here: _query, DEPARTMENTS and allowed.

The AI only picks a query and its filters. The database does the counting, and
the role/department limits below are applied in code, not in the prompt.
"""
import random
import sqlite3
from datetime import date, timedelta

from . import config

DB = config.DATA / "hrms.db"
DEPARTMENTS = ["Engineering", "Sales", "HR", "Finance", "Support"]
FIRST = "Aarav Diya Kabir Meera Rohan Isha Arjun Priya Dev Ananya Karan Sneha Manish Pooja Nikhil Kavya Sameer Ritu Varun Tara".split()
LAST = ["Sharma", "Reddy"]
MAX_DAYS = 90


class ToolError(Exception):
    """A message that is safe to show to the AI and the admin."""


def seed():
    rnd = random.Random(7)
    con = sqlite3.connect(DB)
    con.executescript("""
    DROP TABLE IF EXISTS employees; DROP TABLE IF EXISTS attendance;
    DROP TABLE IF EXISTS leaves; DROP TABLE IF EXISTS payslips;
    CREATE TABLE employees(id TEXT PRIMARY KEY, name TEXT, email TEXT, department TEXT, manager_email TEXT);
    CREATE TABLE attendance(employee_id TEXT, day TEXT, status TEXT, check_in TEXT, PRIMARY KEY(employee_id, day));
    CREATE TABLE leaves(id INTEGER PRIMARY KEY, employee_id TEXT, start_day TEXT, days INTEGER, type TEXT, status TEXT);
    CREATE TABLE payslips(employee_id TEXT, month TEXT, gross INTEGER, deductions INTEGER, net INTEGER);
    """)
    today = date.today()
    for i in range(40):
        eid, first, last = f"EMP{i + 1:03}", FIRST[i % 20], LAST[i // 20]
        dept = DEPARTMENTS[i % 5]
        con.execute("INSERT INTO employees VALUES(?,?,?,?,?)", (
            eid, f"{first} {last}", f"{first}.{last}@demo-company.example".lower(), dept,
            f"{dept}.manager@demo-company.example".lower()))
        late, absent = rnd.choice([.02, .05, .1, .3]), rnd.choice([.01, .03, .12])
        for back in range(MAX_DAYS + 1):
            day = today - timedelta(days=back)
            if day.weekday() >= 5:
                continue
            r = rnd.random()
            status = "absent" if r < absent else "leave" if r < absent + .04 else "late" if r < absent + .04 + late else "present"
            time = {"present": f"09:{rnd.randint(0, 25):02}", "late": f"10:{rnd.randint(0, 59):02}"}.get(status)
            con.execute("INSERT INTO attendance VALUES(?,?,?,?)", (eid, day.isoformat(), status, time))
        for _ in range(rnd.randint(0, 3)):
            con.execute("INSERT INTO leaves(employee_id,start_day,days,type,status) VALUES(?,?,?,?,?)", (
                eid, (today + timedelta(days=rnd.randint(-60, 20))).isoformat(), rnd.randint(1, 4),
                rnd.choice(["casual", "sick", "earned"]), rnd.choice(["approved", "approved", "pending", "rejected"])))
        gross = rnd.randint(30, 120) * 1000
        cut = gross * 12 // 100
        month = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        con.execute("INSERT INTO payslips VALUES(?,?,?,?,?)", (eid, month, gross, cut, gross - cut))
    con.commit()
    con.close()


def _query(sql, params):
    con = sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True)  # read-only
    try:
        cur = con.execute(sql, params)
        return [c[0] for c in cur.description], [list(r) for r in cur.fetchall()]
    finally:
        con.close()


def _day(value, default):
    if not value:
        return default
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ToolError(f"'{value}' is not a date in YYYY-MM-DD form.")


def _range(a):
    end = _day(a.get("end_date"), date.today())
    start = _day(a.get("start_date"), end - timedelta(days=29))
    if start > end:
        raise ToolError("The start date is after the end date.")
    return start.isoformat(), end.isoformat()


def _department(user, a):
    asked = a.get("department") or None
    if asked:
        asked = next((d for d in DEPARTMENTS if d.lower() == str(asked).lower()), None)
        if not asked:
            raise ToolError(f"Unknown department. Choose from: {', '.join(DEPARTMENTS)}.")
    own = user["department"]
    if own and asked and asked != own:
        raise ToolError(f"This login can only see the {own} department.")
    return own or asked


def _one_of(value, allowed, default):
    value = value or default
    if value not in allowed:
        raise ToolError(f"Choose one of: {', '.join(allowed)}.")
    return value


def _limit(a):
    try:
        return max(1, min(int(a.get("limit") or 500), 500))
    except (ValueError, TypeError):
        raise ToolError("limit must be a number.")


def attendance_summary(user, a):
    start, end = _range(a)
    dept = _department(user, a)
    order = {"most_regular": "attendance_percent DESC, late_days ASC", "most_late": "late_days DESC",
             "most_absent": "absent_days DESC", "name": "employee"}
    sort = _one_of(a.get("sort_by"), list(order), "name")
    try:
        min_late, min_absent = int(a.get("min_late_days") or 0), int(a.get("min_absent_days") or 0)
    except (ValueError, TypeError):
        raise ToolError("Minimum days must be numbers.")
    # In the title, so the admin can see which limit was really used.
    limits = "".join(f" - {what} {n} or more days" for what, n in (("late", min_late), ("absent", min_absent)) if n > 0)
    cols, rows = _query(f"""
      SELECT e.id employee_id, e.name employee, e.department,
        SUM(a.status IN ('present','late')) days_marked, SUM(a.status='late') late_days,
        SUM(a.status='absent') absent_days, SUM(a.status='leave') leave_days, COUNT(*) working_days,
        ROUND(100.0*SUM(a.status IN ('present','late'))/COUNT(*),1) attendance_percent, e.manager_email
      FROM attendance a JOIN employees e ON e.id=a.employee_id
      WHERE a.day BETWEEN ? AND ? AND (? IS NULL OR e.department=?)
      GROUP BY e.id HAVING late_days>=? AND absent_days>=?
      ORDER BY {order[sort]}, e.name LIMIT ?""", (start, end, dept, dept, min_late, min_absent, _limit(a)))
    return f"Attendance {start} to {end}" + (f" - {dept}" if dept else "") + limits, cols, rows


def attendance_on_day(user, a):
    day = _day(a.get("day"), date.today()).isoformat()
    dept = _department(user, a)
    status = _one_of(a.get("status"), ["all", "present", "late", "absent", "leave"], "all")
    cols, rows = _query("""
      SELECT e.id employee_id, e.name employee, e.department, a.status, a.check_in
      FROM attendance a JOIN employees e ON e.id=a.employee_id
      WHERE a.day=? AND (? IS NULL OR e.department=?) AND (?='all' OR a.status=?)
      ORDER BY e.name""", (day, dept, dept, status, status))
    return f"Attendance on {day}" + ("" if status == "all" else f" - {status}"), cols, rows


def leave_requests(user, a):
    start = _day(a.get("start_date"), date.today() - timedelta(days=60)).isoformat()
    end = _day(a.get("end_date"), date.today() + timedelta(days=30)).isoformat()
    dept = _department(user, a)
    status = _one_of(a.get("status"), ["all", "pending", "approved", "rejected"], "all")
    cols, rows = _query("""
      SELECT e.id employee_id, e.name employee, e.department, l.type, l.start_day, l.days, l.status, e.manager_email
      FROM leaves l JOIN employees e ON e.id=l.employee_id
      WHERE l.start_day BETWEEN ? AND ? AND (? IS NULL OR e.department=?) AND (?='all' OR l.status=?)
      ORDER BY l.start_day DESC""", (start, end, dept, dept, status, status))
    return f"Leave requests {start} to {end}" + ("" if status == "all" else f" - {status}"), cols, rows


def payslip_summary(user, a):
    dept = _department(user, a)
    cols, rows = _query("""
      SELECT p.month, e.department, COUNT(*) employees, SUM(p.gross) total_gross,
        SUM(p.deductions) total_deductions, SUM(p.net) total_net
      FROM payslips p JOIN employees e ON e.id=p.employee_id
      WHERE (? IS NULL OR e.department=?) GROUP BY p.month, e.department ORDER BY e.department""", (dept, dept))
    return "Payslip totals by department", cols, rows


_D = {"type": "string", "description": "YYYY-MM-DD"}
_DEPT = {"type": "string", "enum": DEPARTMENTS}


def _spec(module, fn, description, props, sensitive=False):
    return {"module": module, "fn": fn, "sensitive": sensitive, "schema": {"type": "function", "function": {
        "name": fn.__name__, "description": description,
        "parameters": {"type": "object", "properties": props}}}}


_AT_LEAST = {"type": "integer", "description": "Includes this number. '5 or more' or 'at least 5' is 5, but 'more than 5' or 'over 5' is 6"}

QUERIES = {s["fn"].__name__: s for s in [
    _spec("attendance", attendance_summary,
          "Per-employee attendance totals for a period (default last 30 days, data covers 90): days marked, late, "
          "absent, leave, attendance percent. Use most_regular for who marks attendance most often.",
          {"start_date": _D, "end_date": _D, "department": _DEPT,
           "sort_by": {"type": "string", "enum": ["name", "most_regular", "most_late", "most_absent"]},
           "min_late_days": _AT_LEAST, "min_absent_days": _AT_LEAST,
           "limit": {"type": "integer", "description": "Only for 'top N' questions"}}),
    _spec("attendance", attendance_on_day, "Who was present, late, absent or on leave on one day (default today).",
          {"day": _D, "department": _DEPT,
           "status": {"type": "string", "enum": ["all", "present", "late", "absent", "leave"]}}),
    _spec("leave", leave_requests, "Leave requests by start date and status.",
          {"start_date": _D, "end_date": _D, "department": _DEPT,
           "status": {"type": "string", "enum": ["all", "pending", "approved", "rejected"]}}),
    _spec("payslip", payslip_summary, "Last month's payslip totals per department.", {"department": _DEPT}, True),
]}


def allowed(user):
    if not config.SAMPLE_DATA:
        return {}
    return {n: q for n, q in QUERIES.items() if q["module"] in user["modules"]}


def run(user, name, args):
    q = allowed(user).get(name)  # checked again here, not only when listing tools
    if not q:
        raise ToolError("This login does not have access to that data.")
    title, cols, rows = q["fn"](user, args)
    return title, cols, rows, q["sensitive"]
