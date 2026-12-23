"""Task management web app (Flask + SQLite)."""
import calendar
import io
import os
import secrets
import time
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo

import click
from flask import (Flask, abort, current_app, flash, g, redirect, render_template, request,
                   send_file, session, url_for)
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from werkzeug.security import check_password_hash, generate_password_hash

import db as database

BASE = Path(__file__).resolve().parent
TZ = ZoneInfo(os.environ.get("APP_TIMEZONE", "Asia/Kolkata"))
# Weekly days off (Monday=0 ... Sunday=6). No colour is shown for an empty day off.
DAYS_OFF = {int(x) for x in os.environ.get("APP_DAYS_OFF", "6").split(",") if x.strip()}

STATUSES = ("Pending", "In Progress", "Completed")
FILTERS = STATUSES + ("Overdue",)
PRIORITIES = ("Low", "Medium", "High")
DEPT_ROLES = ("User", "Manager")
REPORT_LIMIT = 200
REMINDER_HOUR = int(os.environ.get("APP_REMINDER_HOUR", "18"))


def now():
    return datetime.now(TZ)


def today():
    return now().date()


def stamp():
    return now().strftime("%Y-%m-%d %H:%M")


def parse_date(value):
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def create_app(config=None):
    app = Flask(__name__)
    data_dir = Path(os.environ.get("APP_DATA_DIR", BASE / "data"))
    app.config.update(
        DATABASE=os.environ.get("DATABASE_URL") or str(data_dir / "tasks.db"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("APP_HTTPS") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=1024 * 1024,
    )
    app.config.update(config or {})
    if not app.config["DATABASE"].startswith("postgres"):
        Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)

    if not app.config.get("SECRET_KEY"):
        key = os.environ.get("APP_SECRET")
        if not key:
            data_dir.mkdir(parents=True, exist_ok=True)
            key_file = data_dir / "secret.key"
            if not key_file.exists():
                key_file.write_text(secrets.token_hex(32))
                key_file.chmod(0o600)
            key = key_file.read_text()
        app.config["SECRET_KEY"] = key

    database.init(app.config["DATABASE"])
    register(app)
    return app


# ---------- database ----------
def db() -> database.Database:
    if "db" not in g:
        g.db = database.Database(current_app.config["DATABASE"])
    return g.db


def q(sql, args=()):
    return db().all(sql, args)


def one(sql, args=()):
    return db().one(sql, args)


def run(sql, args=()):
    db().run(sql, args)


def insert(sql, args=()):
    return db().insert(sql, args)


def add_user(username, full_name, password, admin=False, departments=None):
    """departments maps a department id to 'User' or 'Manager'."""
    user_id = insert("INSERT INTO users(username,full_name,password_hash,role,created_on)"
                     " VALUES (?,?,?,?,?)",
                     (username, full_name, generate_password_hash(password),
                      "Admin" if admin else "User", today().isoformat()))
    set_memberships(user_id, departments or {})
    return user_id


def set_memberships(user_id, departments):
    run("DELETE FROM memberships WHERE user_id=?", (user_id,))
    for department_id, role in departments.items():
        run("INSERT INTO memberships(user_id,department_id,role) VALUES (?,?,?)",
            (user_id, department_id, role))


# ---------- permissions ----------
# Admin is company-wide. Manager and User are set per department, so one person
# can manage Design while being a User in Software.
def is_admin():
    return g.user["role"] == "Admin"


def active_department():
    return g.get("active_department")


def effective_roles():
    department = active_department()
    if department is None:
        return g.roles
    role = g.roles.get(department["id"])
    return {department["id"]: role} if role else g.roles


def managed():
    return [d for d, role in effective_roles().items() if role == "Manager"]


def is_staff():
    """True when this person can see other people's work somewhere."""
    return is_admin() or bool(managed())


def is_reporter():
    """Anyone who is a User in at least one department sends a daily report."""
    return not is_admin() and "User" in effective_roles().values()


def can_manage(department_id):
    return is_admin() or department_id in managed()


def scope(owner_column, department_column):
    """SQL limiting rows to own work plus the departments this person manages."""
    if is_admin():
        return "1=1", []
    selected = active_department()
    if selected:
        role = effective_roles()[selected["id"]]
        if role == "Manager":
            return f"{department_column} = ?", [selected["id"]]
        return (f"{owner_column} = ? AND {department_column} = ?",
                [g.user["id"], selected["id"]])
    ids = managed()
    if not ids:
        return f"{owner_column} = ?", [g.user["id"]]
    marks = ",".join("?" * len(ids))
    return (f"({owner_column} = ? OR {department_column} IN ({marks}))",
            [g.user["id"], *ids])


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def admin_only(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not is_admin():
            abort(403)
        return view(*args, **kwargs)
    return wrapped


TASK_SELECT = """
SELECT t.*, u.full_name AS assignee, c.full_name AS creator, l.name AS location,
       d.name AS department
FROM tasks t
JOIN users u ON u.id = t.assigned_to
JOIN users c ON c.id = t.created_by
JOIN locations l ON l.id = t.location_id
LEFT JOIN departments d ON d.id = t.department_id
"""


def visible_tasks(where=(), args=()):
    limit, limit_args = scope("t.assigned_to", "t.department_id")
    sql = TASK_SELECT + " WHERE " + " AND ".join([limit, *where])
    return q(sql + " ORDER BY t.status = 'Completed', COALESCE(t.due_date,'9999'), t.id DESC",
             [*limit_args, *args])


def get_task(task_id):
    rows = visible_tasks(["t.id = ?"], [task_id])
    # 404 (not 403) so nobody can probe which task numbers exist.
    if not rows:
        abort(404)
    return rows[0]


def add_note(task_id, message):
    insert("INSERT INTO notes(task_id,message,created_at) VALUES (?,?,?)",
           (task_id, message, stamp()))


def departments(active_only=True):
    where = " WHERE active=1" if active_only else ""
    return q(f"SELECT * FROM departments{where} ORDER BY id")


def assignable_people():
    """People per department, limited to the departments the viewer may assign in."""
    people = {}
    for r in q("SELECT u.id, u.full_name, m.department_id FROM users u"
               " JOIN memberships m ON m.user_id=u.id"
               " WHERE u.active=1 AND u.role!='Admin' ORDER BY u.full_name"):
        if can_manage(r["department_id"]):
            entry = people.setdefault(r["id"], {"id": r["id"], "full_name": r["full_name"],
                                                "departments": []})
            entry["departments"].append(r["department_id"])
    return list(people.values())


def form_choices():
    return {"people": assignable_people(),
            "my_departments": [d for d in departments() if can_manage(d["id"])],
            "locations": q("SELECT * FROM locations WHERE active=1 ORDER BY id")}


# ---------- calendar ----------
def day_status(day, expected, submitted):
    """green = all submitted, yellow = some missing, red = none submitted."""
    if day > today() or not expected:
        return ""
    done = len(expected & submitted)
    if day.weekday() in DAYS_OFF and done == 0:
        return ""
    if done == len(expected):
        return "green"
    return "red" if done == 0 else "yellow"


def expected_and_submitted(start, end):
    """Who should report on each day (within the viewer's view), and who did."""
    sql = ("SELECT u.id, u.full_name, u.created_on FROM users u WHERE u.role!='Admin'"
           " AND u.active=1 AND EXISTS (SELECT 1 FROM memberships m WHERE m.user_id=u.id"
           " AND m.role='User'{extra})")
    args = []
    extra = ""
    selected = active_department()
    if selected:
        args.append(selected["id"])
        extra = " AND m.department_id = ? AND m.role='User'"
        if effective_roles()[selected["id"]] != "Manager":
            extra += " AND m.user_id = ?"
            args.append(g.user["id"])
    elif not is_admin():
        ids = managed()
        own = "m.user_id = ?"
        args.append(g.user["id"])
        if ids:
            own += f" OR m.department_id IN ({','.join('?' * len(ids))})"
            args.extend(ids)
        extra = f" AND ({own})"
    people = q(sql.format(extra=extra) + " ORDER BY u.full_name", args)
    done = {}
    for r in q("SELECT DISTINCT report_date, user_id FROM reports"
               " WHERE report_date BETWEEN ? AND ?", (start.isoformat(), end.isoformat())):
        done.setdefault(r["report_date"], set()).add(r["user_id"])
    return people, done


def month_grid(year, month):
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(year, month)
    people, done = expected_and_submitted(weeks[0][0], weeks[-1][-1])
    grid = []
    for week in weeks:
        row = []
        for d in week:
            key = d.isoformat()
            expected = {p["id"] for p in people if p["created_on"] <= key}
            submitted = done.get(key, set()) & expected
            row.append({"date": d, "in_month": d.month == month,
                        "color": day_status(d, expected, submitted),
                        "done": len(submitted), "total": len(expected)})
        grid.append(row)
    return grid


# ---------- report filtering ----------
REPORT_SELECT = """SELECT r.*, u.full_name AS person, t.title AS task, l.name AS location,
       d.name AS department, t.start_date, t.target_date, t.due_date, t.assigned_date,
       t.assigned_to, t.department_id AS task_department
FROM reports r JOIN users u ON u.id = r.user_id
LEFT JOIN tasks t ON t.id = r.task_id
LEFT JOIN locations l ON l.id = t.location_id
LEFT JOIN departments d ON d.id = r.department_id
"""


def visible_reports(where=(), args=()):
    limit, limit_args = scope("r.user_id", "r.department_id")
    sql = REPORT_SELECT + " WHERE " + " AND ".join([limit, *where])
    return q(sql + " ORDER BY r.report_date DESC, u.full_name, r.id", [*limit_args, *args])


def report_filters():
    start = parse_date(request.args.get("from")) or today().replace(day=1)
    end = parse_date(request.args.get("to")) or today()
    f = {"from": start.isoformat(), "to": end.isoformat(),
         "user": request.args.get("user", type=int),
         "department": request.args.get("department", type=int),
         "location": request.args.get("location", type=int)}
    where, args = ["r.report_date BETWEEN ? AND ?"], [f["from"], f["to"]]
    for key, column in (("user", "r.user_id"), ("department", "r.department_id"),
                        ("location", "t.location_id")):
        if f[key]:
            where.append(f"{column} = ?")
            args.append(f[key])
    return f, visible_reports(where, args)


def save_report(task, department_id, work, hours, status):
    """Validate and store today's report. Returns an error message, or None."""
    work = (work or "").replace("\r\n", "\n").strip()
    if not work:
        return "Describe the work done."
    if len(work) > REPORT_LIMIT:
        return f"Keep the report to {REPORT_LIMIT} characters or fewer."
    if hours is not None and not 0 <= hours <= 24:
        return "Keep hours between 0 and 24."
    if status and status not in STATUSES:
        return "Pick a valid status."
    status = (status or task["status"]) if task else None
    # Reports are always dated today, so the calendar cannot be back-filled.
    insert("INSERT INTO reports(user_id,task_id,department_id,report_date,work_done,hours,"
           "status,submitted_at) VALUES (?,?,?,?,?,?,?,?)",
           (g.user["id"], task["id"] if task else None, department_id, today().isoformat(),
            work, hours, status, stamp()))
    if task:
        done_on = (task["completed_on"] or today().isoformat()) if status == "Completed" else None
        run("UPDATE tasks SET status=?, completed_on=? WHERE id=?", (status, done_on, task["id"]))
        add_note(task["id"], f"Report sent ({status}): {task['title']}")
    return None


def excel_safe(value):
    """Stop typed text being run as a formula when the file is opened."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def register(app):
    @app.teardown_appcontext
    def close(_):
        con = g.pop("db", None)
        if con is not None:
            con.close()

    @app.before_request
    def load_user_and_check_csrf():
        if request.endpoint == "static":
            return
        uid = session.get("uid")
        g.user = one("SELECT * FROM users WHERE id=? AND active=1", (uid,)) if uid else None
        g.roles = {}
        g.active_department = None
        if g.user and g.user["role"] != "Admin":
            g.roles = {r["department_id"]: r["role"] for r in q(
                "SELECT department_id, role FROM memberships WHERE user_id=?", (uid,))}
            department_id = session.get("active_department")
            if department_id not in g.roles:
                session.pop("active_department", None)
            else:
                g.active_department = one("SELECT * FROM departments WHERE id=?", (department_id,))
        if request.method == "POST":
            sent = request.form.get("csrf", "")
            if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
                abort(400, "Your form expired. Go back, refresh and try again.")

    @app.context_processor
    def inject():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        base = {"csrf": session["csrf"], "me": g.get("user"), "STATUSES": STATUSES,
                "FILTERS": FILTERS, "PRIORITIES": PRIORITIES, "DEPT_ROLES": DEPT_ROLES,
                "REPORT_LIMIT": REPORT_LIMIT, "today": today().isoformat()}
        if not g.get("user"):
            return base
        limit, args = scope("t.assigned_to", "t.department_id")
        notes = q("SELECT n.*, t.status, u.full_name AS assignee FROM notes n"
                  " JOIN tasks t ON t.id=n.task_id JOIN users u ON u.id=t.assigned_to"
                  f" WHERE {limit} ORDER BY n.id DESC LIMIT 15", args)
        open_tasks = visible_tasks(["t.status != 'Completed'"])
        badges = {"open": len(open_tasks),
                  "overdue": sum(bool(t["due_date"]) and t["due_date"] < today().isoformat()
                                 for t in open_tasks)}
        mine = [t for t in open_tasks if t["assigned_to"] == g.user["id"]]
        can_report = not is_admin() and (is_reporter() or bool(mine))
        roles_by_department = effective_roles()
        my_depts = [d for d in departments() if d["id"] in roles_by_department]
        roles = "Admin" if is_admin() else ", ".join(
            f"{roles_by_department[d['id']]}: {d['name']}" for d in my_depts) or "No department"
        # Seconds until the reminder is due; None means no reminder today.
        reminder = None
        if (is_reporter() and today().weekday() not in DAYS_OFF and not one(
                "SELECT 1 FROM reports WHERE user_id=? AND report_date=?",
                (g.user["id"], today().isoformat()))):
            due = now().replace(hour=REMINDER_HOUR, minute=0, second=0, microsecond=0)
            reminder = max(0, int((due - now()).total_seconds()))
        return {**base, "notes": notes, "badges": badges, "staff": is_staff(),
                "admin": is_admin(), "my_roles": roles, "can_report": can_report,
                "my_open": mine, "my_departments_all": my_depts, "reminder": reminder,
                "can_assign": is_admin() or bool(managed()),
                "active_department_id": (g.active_department["id"]
                                         if g.active_department else None),
                "department_choices": [d for d in departments(False) if d["id"] in g.roles],
                "department_roles": g.roles}

    @app.template_filter("dmy")
    def dmy(value):
        d = parse_date((value or "")[:10])
        return d.strftime("%d %b %Y") if d else "—"

    # ----- login -----
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            name = request.form.get("username", "").strip().lower()[:100]
            run("DELETE FROM login_failures WHERE at < ?", (int(time.time()) - 900,))
            if one("SELECT COUNT(*) AS n FROM login_failures WHERE username=?", (name,))["n"] >= 8:
                flash("Too many wrong attempts. Try again in 15 minutes.", "error")
                return render_template("login.html")
            user = one("SELECT * FROM users WHERE lower(username)=? AND active=1", (name,))
            if user and check_password_hash(user["password_hash"],
                                            request.form.get("password", "")):
                run("DELETE FROM login_failures WHERE username=?", (name,))
                session.clear()
                session.permanent = True
                session["uid"] = user["id"]
                return redirect(url_for("dashboard"))
            run("INSERT INTO login_failures(username,at) VALUES (?,?)", (name, int(time.time())))
            flash("Wrong username or password.", "error")
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/password", methods=["GET", "POST"])
    @login_required
    def password():
        if request.method == "POST":
            new = request.form.get("new", "")
            if not check_password_hash(g.user["password_hash"], request.form.get("current", "")):
                flash("Current password is wrong.", "error")
            elif len(new) < 8:
                flash("New password needs at least 8 characters.", "error")
            else:
                run("UPDATE users SET password_hash=? WHERE id=?",
                    (generate_password_hash(new), g.user["id"]))
                flash("Password changed.", "ok")
                return redirect(url_for("dashboard"))
        return render_template("password.html")

    # ----- dashboard -----
    @app.post("/department")
    @login_required
    def select_department():
        if is_admin():
            abort(403)
        department_id = request.form.get("department", "")
        if not department_id:
            session.pop("active_department", None)
        elif department_id.isdigit() and int(department_id) in g.roles:
            session["active_department"] = int(department_id)
        else:
            abort(400, "Choose one of your departments.")
        return redirect(url_for("dashboard"))

    @app.route("/")
    @login_required
    def dashboard():
        t = today()
        year = request.args.get("year", t.year, type=int)
        month = request.args.get("month", t.month, type=int)
        if not (1 <= month <= 12 and 2000 <= year <= 2100):
            year, month = t.year, t.month
        first = date(year, month, 1)
        prev, nxt = first - timedelta(days=1), first + timedelta(days=32)
        tasks = visible_tasks()
        soon = (t + timedelta(days=7)).isoformat()
        now_people, now_done = expected_and_submitted(t - timedelta(days=6), t)
        week = []
        for n in range(6, -1, -1):
            d = t - timedelta(days=n)
            ids = {p["id"] for p in now_people if p["created_on"] <= d.isoformat()}
            week.append({"label": d.strftime("%a"), "done": len(ids & now_done.get(d.isoformat(), set())),
                         "total": len(ids)})
        places = {}
        for x in tasks:
            entry = places.setdefault(x["location"], [0, 0])
            entry[0] += x["status"] == "Completed"
            entry[1] += 1
        team = {p["id"] for p in now_people}
        open_tasks = [x for x in tasks if x["status"] != "Completed"]
        return render_template(
            "dashboard.html", grid=month_grid(year, month), title_month=first.strftime("%B %Y"),
            year=year, month=month, prev=prev, nxt=nxt,
            total=len(tasks), completed=sum(x["status"] == "Completed" for x in tasks),
            week=week, places=sorted(places.items()), team=len(team),
            today_done=len(team & now_done.get(t.isoformat(), set())),
            in_progress=sum(x["status"] == "In Progress" for x in tasks),
            pending=sum(x["status"] == "Pending" for x in tasks),
            due_soon=sum(bool(x["due_date"]) and t.isoformat() <= x["due_date"] <= soon
                         for x in open_tasks))

    @app.route("/day/<day>")
    @login_required
    def day_report(day):
        chosen = parse_date(day) or abort(404)
        key = chosen.isoformat()
        people, done = expected_and_submitted(chosen, chosen)
        reports = visible_reports(["r.report_date = ?"], [key])
        by_person = {}
        for r in reports:
            by_person.setdefault(r["user_id"], {"name": r["person"], "rows": []})["rows"].append(r)
        rows = []
        for p in people:
            if p["created_on"] <= key or p["id"] in by_person:
                entry = by_person.pop(p["id"], {"rows": []})
                rows.append({"name": p["full_name"], "rows": entry["rows"],
                             "sent": p["id"] in done.get(key, set())})
        rows += [{"name": v["name"], "rows": v["rows"], "sent": True} for v in by_person.values()]
        partial = request.headers.get("X-Fragment") == "1"
        return render_template("_day.html" if partial else "day.html", day=key, rows=rows,
                               future=chosen > today())

    # ----- tasks -----
    @app.route("/tasks")
    @login_required
    def tasks():
        f = {"status": request.args.get("status", ""),
             "user": request.args.get("user", type=int),
             "department": request.args.get("department", type=int),
             "location": request.args.get("location", type=int)}
        where, args = [], []
        if f["status"] in STATUSES:
            where.append("t.status=?")
            args.append(f["status"])
        elif f["status"] == "Overdue":
            where.append("t.status != 'Completed' AND t.due_date != '' AND t.due_date < ?")
            args.append(today().isoformat())
        for key, column in (("user", "t.assigned_to"), ("department", "t.department_id"),
                            ("location", "t.location_id")):
            if f[key]:
                where.append(f"{column}=?")
                args.append(f[key])
        choices = form_choices()
        grouped = {}
        if is_staff() and not any(f.values()):
            # list everyone in view, including those with nothing assigned
            for p in choices["people"]:
                grouped[p["id"]] = {"name": p["full_name"], "items": []}
        for row in visible_tasks(where, args):
            grouped.setdefault(row["assigned_to"],
                               {"name": row["assignee"], "items": []})["items"].append(row)
        filter_people = {}
        for row in visible_tasks():
            filter_people[row["assigned_to"]] = row["assignee"]
        return render_template(
            "tasks.html", grouped=sorted(grouped.values(), key=lambda x: x["name"].lower()), f=f,
            filter_people=sorted(filter_people.items(), key=lambda x: x[1].lower()),
            all_departments=departments(False), open_form=request.args.get("new") == "1",
            all_locations=q("SELECT * FROM locations ORDER BY id"), **choices)

    def task_form():
        """Validate the create/edit form. Returns (data, error)."""
        form = request.form
        assigned = parse_date(form.get("assigned_date"))
        due = parse_date(form.get("due_date"))
        data = {
            "title": form.get("title", "").strip()[:200],
            "description": form.get("description", "").strip()[:4000],
            "department_id": form.get("department_id", type=int),
            "location_id": form.get("location_id", type=int),
            "assigned_to": form.get("assigned_to", type=int),
            "priority": form.get("priority", "Medium"),
            "assigned_date": assigned.isoformat() if assigned else None,
            "due_date": due.isoformat() if due else None,
        }
        if not (data["title"] and assigned and data["priority"] in PRIORITIES
                and data["department_id"] and data["location_id"] and data["assigned_to"]):
            return None, "Enter a title, department, location, person and assigned date."
        if due and due < assigned:
            return None, "The due date cannot be before the assigned date."
        if not can_manage(data["department_id"]):
            abort(403)
        if not one("SELECT 1 FROM locations WHERE id=?", (data["location_id"],)):
            return None, "Pick a location."
        if not one("SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id"
                   " WHERE m.user_id=? AND m.department_id=? AND u.active=1",
                   (data["assigned_to"], data["department_id"])):
            return None, "That person is not in the chosen department."
        return data, None

    @app.post("/tasks")
    @login_required
    def create_task():
        if not (is_admin() or managed()):
            abort(403)
        data, error = task_form()
        if data is None:
            flash(error or "Check the form.", "error")
            return redirect(url_for("tasks", new=1))
        task_id = insert(
            "INSERT INTO tasks(title,description,department_id,location_id,assigned_to,priority,"
            "assigned_date,due_date,created_by,created_at) VALUES (:title,:description,"
            ":department_id,:location_id,:assigned_to,:priority,:assigned_date,:due_date,:by,:at)",
            {**data, "by": g.user["id"], "at": stamp()})
        add_note(task_id, f"Assigned: {data['title']}")
        flash("Task assigned.", "ok")
        return redirect(url_for("task", task_id=task_id))

    @app.route("/tasks/<int:task_id>")
    @login_required
    def task(task_id):
        row = get_task(task_id)
        choices = form_choices()
        choices["locations"] = q("SELECT * FROM locations WHERE active=1 OR id=? ORDER BY id",
                                 (row["location_id"],))
        history, args = "r.task_id = ?", [task_id]
        rows = q(REPORT_SELECT + f" WHERE {history} ORDER BY r.report_date DESC, r.id DESC", args)
        return render_template(
            "task.html", t=row, history=rows, manage=can_manage(row["department_id"]),
            mine=row["assigned_to"] == g.user["id"], **choices)

    @app.post("/tasks/<int:task_id>/edit")
    @login_required
    def edit_task(task_id):
        old = get_task(task_id)
        if not can_manage(old["department_id"]):
            abort(403)
        data, error = task_form()
        if data is None:
            flash(error or "Check the form.", "error")
        else:
            run("UPDATE tasks SET title=:title,description=:description,"
                "department_id=:department_id,location_id=:location_id,assigned_to=:assigned_to,"
                "priority=:priority,assigned_date=:assigned_date,due_date=:due_date WHERE id=:id",
                {**data, "id": task_id})
            if data["assigned_to"] != old["assigned_to"]:
                add_note(task_id, f"Reassigned: {data['title']}")
            flash("Task updated.", "ok")
        return redirect(url_for("task", task_id=task_id))

    @app.post("/tasks/<int:task_id>/delete")
    @admin_only
    def delete_task(task_id):
        get_task(task_id)
        run("DELETE FROM tasks WHERE id=?", (task_id,))
        flash("Task deleted. Its work reports are kept.", "ok")
        return redirect(url_for("tasks"))

    @app.post("/tasks/<int:task_id>/timeline")
    @login_required
    def timeline(task_id):
        row = get_task(task_id)
        if not (row["assigned_to"] == g.user["id"] or can_manage(row["department_id"])):
            abort(403)
        start = parse_date(request.form.get("start_date"))
        target = parse_date(request.form.get("target_date"))
        if not start or not target or target < start:
            flash("Choose a start date and a target date on or after it.", "error")
        else:
            run("UPDATE tasks SET start_date=?, target_date=? WHERE id=?",
                (start.isoformat(), target.isoformat(), task_id))
            add_note(task_id, f"Timeline set: {dmy(start.isoformat())} to {dmy(target.isoformat())}")
            flash("Timeline saved.", "ok")
        return redirect(url_for("task", task_id=task_id))

    # ----- work reports -----
    @app.post("/tasks/<int:task_id>/report")
    @login_required
    def submit_report(task_id):
        row = get_task(task_id)
        if is_admin() or row["assigned_to"] != g.user["id"]:
            abort(403)
        error = save_report(row, row["department_id"], request.form.get("work_done"),
                            request.form.get("hours", type=float), request.form.get("status"))
        flash(error or "Report submitted.", "error" if error else "ok")
        return redirect(url_for("task", task_id=task_id))

    @app.post("/reports/daily")
    @login_required
    def daily_report():
        """The dashboard button: report on a task, or general work in a department."""
        if is_admin():
            abort(403)
        kind, _, number = request.form.get("about", "").partition(":")
        row, department_id = None, None
        if kind == "task" and number.isdigit():
            row = get_task(int(number))
            if row["assigned_to"] != g.user["id"]:
                abort(403)
            department_id = row["department_id"]
        elif kind == "dept" and number.isdigit() and int(number) in effective_roles():
            department_id = int(number)
        if department_id is None:
            flash("Choose what the report is about.", "error")
        else:
            error = save_report(row, department_id, request.form.get("work_done"),
                                request.form.get("hours", type=float), request.form.get("status"))
            flash(error or "Report submitted.", "error" if error else "ok")
        return redirect(url_for("reports"))

    @app.route("/reports")
    @login_required
    def reports():
        f, rows = report_filters()
        return render_template(
            "reports.html", f=f, rows=rows,
            users=sorted({r["user_id"]: r["person"] for r in visible_reports()}.items(),
                         key=lambda x: x[1].lower()),
            all_departments=departments(False),
            locations=q("SELECT * FROM locations ORDER BY id"))

    @app.route("/reports/export")
    @login_required
    def export():
        f, rows = report_filters()
        wb = Workbook()
        ws = wb.active
        assert ws is not None  # a new workbook always has one sheet
        ws.title = "Work Reports"
        heads = ["Date", "User", "Department", "Location", "Task", "Work done", "Hours",
                 "Status", "Assigned date", "Start date", "Target date", "Due date",
                 "Submitted at"]
        ws.append(heads)
        for r in rows:
            values = [parse_date(r["report_date"]), r["person"], r["department"] or "",
                      r["location"] or "", r["task"] or "General", r["work_done"], r["hours"],
                      r["status"] or "", parse_date(r["assigned_date"]),
                      parse_date(r["start_date"]), parse_date(r["target_date"]),
                      parse_date(r["due_date"]), r["submitted_at"]]
            ws.append([excel_safe(v) for v in values])
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F3A5F")
        for letter, width in zip("ABCDEFGHIJKLM", (13, 20, 18, 28, 30, 60, 8, 13, 14, 13, 13, 13, 18)):
            ws.column_dimensions[letter].width = width
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if isinstance(cell.value, date):
                    cell.number_format = "dd-mmm-yyyy"
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        out = io.BytesIO()
        wb.save(out)
        out.seek(0)
        return send_file(out, as_attachment=True,
                         download_name=f"work-reports_{f['from']}_to_{f['to']}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    # ----- KPIs -----
    @app.route("/kpi")
    @login_required
    def kpi():
        rows = visible_tasks()

        def summarise(items):
            total = len(items)
            done = sum(i["status"] == "Completed" for i in items)
            return {"total": total, "done": done,
                    "progress": sum(i["status"] == "In Progress" for i in items),
                    "pending": sum(i["status"] == "Pending" for i in items),
                    "overdue": sum(i["status"] != "Completed" and bool(i["due_date"])
                                   and i["due_date"] < today().isoformat() for i in items),
                    "rate": round(done * 100 / total) if total else 0}

        def group(key):
            out = {}
            for r in rows:
                out.setdefault(r[key] or "No department", []).append(r)
            return [(name, summarise(items)) for name, items in sorted(out.items())]

        return render_template("kpi.html", all=summarise(rows),
                               by_department=group("department"),
                               by_user=group("assignee"), by_location=group("location"))

    # ----- role management (Admin) -----
    def chosen_departments():
        out = {}
        for d in departments(False):
            role = request.form.get(f"dept_{d['id']}")
            if role in DEPT_ROLES:
                out[d["id"]] = role
        return out

    @app.route("/users", methods=["GET", "POST"])
    @admin_only
    def users():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            name = request.form.get("full_name", "").strip()
            pw = request.form.get("password", "")
            admin = bool(request.form.get("admin"))
            chosen = {} if admin else chosen_departments()
            if not username or not name or len(pw) < 8:
                flash("Fill every field; password needs at least 8 characters.", "error")
            elif not admin and not chosen:
                flash("Give this person a role in at least one department.", "error")
            elif one("SELECT 1 FROM users WHERE lower(username)=?", (username.lower(),)):
                flash("That username is already taken.", "error")
            else:
                add_user(username, name, pw, admin, chosen)
                flash(f"{name} added.", "ok")
            return redirect(url_for("users"))
        roles = {}
        for m in q("SELECT * FROM memberships"):
            roles.setdefault(m["user_id"], {})[m["department_id"]] = m["role"]
        return render_template("users.html", roles=roles, departments=departments(False),
                               users=q("SELECT * FROM users ORDER BY active DESC, full_name"),
                               locations=q("SELECT * FROM locations ORDER BY id"))

    @app.post("/users/<int:user_id>")
    @admin_only
    def update_user(user_id):
        u = one("SELECT * FROM users WHERE id=?", (user_id,))
        if not u:
            abort(404)
        admin = bool(request.form.get("admin"))
        active = 1 if request.form.get("active") else 0
        pw = request.form.get("password", "")
        chosen = {} if admin else chosen_departments()
        open_depts = {r["department_id"] for r in q(
            "SELECT department_id FROM tasks WHERE assigned_to=? AND status!='Completed'",
            (user_id,))}
        if pw and len(pw) < 8:
            flash("A new password needs at least 8 characters.", "error")
        elif user_id == g.user["id"] and (not admin or not active):
            flash("You cannot remove your own Admin access.", "error")
        elif open_depts - set(chosen):
            flash("Reassign this person's open tasks before removing them from that department.",
                  "error")
        else:
            run("UPDATE users SET role=?, active=? WHERE id=?",
                ("Admin" if admin else "User", active, user_id))
            set_memberships(user_id, chosen)
            if pw:
                run("UPDATE users SET password_hash=? WHERE id=?",
                    (generate_password_hash(pw), user_id))
            flash(f"{u['full_name']} updated.", "ok")
        return redirect(url_for("users"))

    @app.post("/departments")
    @admin_only
    def edit_departments():
        toggle = request.form.get("toggle", type=int)
        name = request.form.get("name", "").strip()[:100]
        if toggle:
            run("UPDATE departments SET active = 1 - active WHERE id=?", (toggle,))
        elif name and not one("SELECT 1 FROM departments WHERE lower(name)=?", (name.lower(),)):
            insert("INSERT INTO departments(name) VALUES (?)", (name,))
            flash("Department added.", "ok")
        else:
            flash("Enter a new department name.", "error")
        return redirect(url_for("users"))

    @app.post("/locations")
    @admin_only
    def locations():
        toggle = request.form.get("toggle", type=int)
        name = request.form.get("name", "").strip()[:100]
        if toggle:
            run("UPDATE locations SET active = 1 - active WHERE id=?", (toggle,))
        elif name and not one("SELECT 1 FROM locations WHERE lower(name)=?", (name.lower(),)):
            insert("INSERT INTO locations(name) VALUES (?)", (name,))
            flash("Location added.", "ok")
        else:
            flash("Enter a new location name.", "error")
        return redirect(url_for("users"))

    # ----- command line -----
    @app.cli.command("create-admin")
    @click.option("--username", prompt=True)
    @click.option("--name", prompt="Full name")
    @click.password_option()
    def create_admin(username, name, password):
        if len(password) < 8:
            raise click.ClickException("Password needs at least 8 characters.")
        if one("SELECT 1 FROM users WHERE lower(username)=?", (username.strip().lower(),)):
            raise click.ClickException("That username already exists.")
        add_user(username.strip(), name.strip(), password, admin=True)
        click.echo("Admin created.")


if __name__ == "__main__":
    create_app().run(host=os.environ.get("APP_HOST", "127.0.0.1"),
                     port=int(os.environ.get("APP_PORT", "5000")))
