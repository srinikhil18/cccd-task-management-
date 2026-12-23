"""Runs on SQLite, and also on PostgreSQL when TEST_DATABASE_URL is set.
WARNING: the tests erase the TEST_DATABASE_URL database. Never point it at real data."""
import io
import os
import re
import sqlite3
from datetime import datetime

import pytest
from openpyxl import load_workbook

import app as m
import db

PG = os.environ.get("TEST_DATABASE_URL")
NOON = datetime(2026, 12, 23, 12, 0, tzinfo=m.TZ)  # a Wednesday
# department ids
ADMIN_IR, SOFTWARE, MARKETING, DESIGN = 1, 2, 3, 4
# user ids
ADMIN, MGR, ARUN, BALA, DIVYA = 1, 2, 3, 4, 5


def reset_postgres():
    assert PG
    con = db.Database(PG)
    con.run("DROP SCHEMA public CASCADE")
    con.run("CREATE SCHEMA public")
    con.close()


@pytest.fixture(params=["sqlite", "postgres"] if PG else ["sqlite"])
def app(request, tmp_path, monkeypatch):
    monkeypatch.setattr(m, "now", lambda: NOON)
    if request.param == "postgres":
        reset_postgres()
        target = PG
    else:
        target = str(tmp_path / "t.db")
    a = m.create_app({"DATABASE": target, "TESTING": True, "SECRET_KEY": "test"})
    with a.app_context():
        m.add_user("admin", "ADMIN", "password1", admin=True)
        m.add_user("mgr", "MGR", "password1", departments={SOFTWARE: "Manager"})
        # arun: User in Software, Manager in Design
        m.add_user("arun", "ARUN", "password1", departments={SOFTWARE: "User", DESIGN: "Manager"})
        m.add_user("bala", "BALA", "password1", departments={SOFTWARE: "User"})
        m.add_user("divya", "DIVYA", "password1", departments={DESIGN: "User"})
    return a


class Client:
    def __init__(self, app, name):
        self.c = app.test_client()
        self.token = self._token("/login")
        self.c.post("/login", data={"csrf": self.token, "username": name, "password": "password1"})
        self.token = self._token("/password")

    def _token(self, url):
        match = re.search(r'name="csrf" value="(\w+)"', self.c.get(url).text)
        assert match
        return match[1]

    def get(self, url):
        return self.c.get(url)

    def post(self, url, **data):
        return self.c.post(url, data={"csrf": self.token, **data})


def assign(client, user_id, department, title="Count stock", **extra):
    return client.post("/tasks", **{"title": title, "location_id": 1, "assigned_to": user_id,
                                    "department_id": department, "priority": "High",
                                    "assigned_date": "2026-12-20", "due_date": "2030-01-01",
                                    **extra})


def titles(client, url="/tasks"):
    return set(re.findall(r'<td><a href="/tasks/\d+">([^<]+)</a>', client.get(url).text))


def test_different_role_in_each_department(app):
    admin, mgr = Client(app, "admin"), Client(app, "mgr")
    arun = Client(app, "arun")
    assign(admin, ARUN, SOFTWARE, "arun-software")
    assign(admin, BALA, SOFTWARE, "bala-software")
    assign(arun, DIVYA, DESIGN, "divya-design")          # manager in Design
    assert assign(arun, BALA, SOFTWARE).status_code == 403  # only a User in Software
    assert titles(arun) == {"arun-software", "divya-design"}
    assert titles(mgr) == {"arun-software", "bala-software"}
    assert titles(Client(app, "bala")) == {"bala-software"}
    assert titles(admin) == {"arun-software", "bala-software", "divya-design"}
    assert arun.get("/tasks/2").status_code == 404
    assert mgr.get("/tasks/3").status_code == 404
    assert arun.post("/tasks/1/edit").status_code == 403
    assert mgr.get("/users").status_code == 403
    assign(mgr, DIVYA, SOFTWARE, "outsider")  # Divya is not in Software
    assert "outsider" not in titles(admin)


def test_department_switch_uses_selected_role_context(app):
    admin = Client(app, "admin")
    assign(admin, ARUN, SOFTWARE, "arun-software")
    assign(admin, BALA, SOFTWARE, "bala-software")
    assign(admin, DIVYA, DESIGN, "divya-design")
    arun = Client(app, "arun")

    page = arun.get("/").text
    assert 'id="active-department"' in page and "Department</label>" in page
    assert "data-auto-submit" in page and ">Switch<" not in page
    assert "Software — User" in page and "Design — Manager" in page

    assert arun.post("/department", department=SOFTWARE).status_code == 302
    assert "User: Software" in arun.get("/").text
    assert titles(arun) == {"arun-software"}
    assert assign(arun, BALA, SOFTWARE).status_code == 403

    assert arun.post("/department", department=DESIGN).status_code == 302
    assert "Manager: Design" in arun.get("/").text
    assert titles(arun) == {"divya-design"}
    assert assign(arun, DIVYA, DESIGN, "design-assignment").status_code == 302

    assert arun.post("/department", department=SOFTWARE + 100).status_code == 400
    assert arun.post("/department", department="").status_code == 302
    assert titles(arun) == {"arun-software", "divya-design", "design-assignment"}


def test_assigned_date_and_filters(app):
    mgr = Client(app, "mgr")
    assign(mgr, BALA, SOFTWARE, "late-one", assigned_date="2026-12-01", due_date="2026-12-10")
    assign(mgr, BALA, SOFTWARE, "fine-one")
    assert "01 Dec 2026" in mgr.get("/tasks").text
    assert "01 Dec 2026" in mgr.get("/tasks/1").text
    assert titles(mgr, "/tasks?status=Overdue") == {"late-one"}
    assert titles(mgr, "/tasks?status=Pending") == {"late-one", "fine-one"}
    assert titles(mgr, f"/tasks?department={DESIGN}") == set()
    assign(mgr, BALA, SOFTWARE, "bad-dates", assigned_date="2026-12-20", due_date="2026-12-01")
    assert "bad-dates" not in titles(mgr)


def test_buttons_report_limit_and_popup(app):
    mgr, bala, arun = Client(app, "mgr"), Client(app, "bala"), Client(app, "arun")
    assign(mgr, BALA, SOFTWARE)
    assert "Add new assignment" in mgr.get("/").text
    page = bala.get("/").text
    assert "Add new assignment" not in page
    assert "Submit daily report" in page and "View daily reports" in page
    bala.post("/reports/daily", about="task:1", work_done="x" * 201)
    assert "x" * 201 not in bala.get("/reports").text
    bala.post("/reports/daily", about="task:1", work_done="y" * 200, status="Completed")
    assert "y" * 200 in bala.get("/reports").text
    arun.post("/reports/daily", about=f"dept:{SOFTWARE}", work_done="arun-secret")

    def popup(client):
        return client.c.get("/day/2026-12-23", headers={"X-Fragment": "1"}).text

    assert "y" * 200 in popup(bala) and "arun-secret" not in popup(bala)
    assert "arun-secret" in popup(mgr) and "y" * 200 in popup(mgr)
    assert "arun-secret" not in popup(Client(app, "divya"))
    # Design manager's view does not include Software-only people
    assert "BALA" not in popup(Client(app, "arun"))
    bala.post("/reports/daily", about=f"dept:{DESIGN}", work_done="not-my-dept")
    assert "not-my-dept" not in bala.get("/reports").text


def test_calendar_colour_and_excel(app):
    mgr = Client(app, "mgr")

    def colour():
        page = mgr.get("/").text
        match = re.search(r'class="day (\w*) sel"', page)
        assert match
        return match[1]

    assert colour() == "red"
    Client(app, "bala").post("/reports/daily", about=f"dept:{SOFTWARE}", work_done="=1+1")
    assert colour() == "yellow"
    Client(app, "arun").post("/reports/daily", about=f"dept:{SOFTWARE}", work_done="done")
    assert colour() == "green"
    sheet = load_workbook(io.BytesIO(mgr.get("/reports/export").data)).active
    assert sheet is not None
    assert sheet.max_row == 3 and sheet["C2"].value == "Software"
    assert {sheet["F2"].value, sheet["F3"].value} == {"done", "'=1+1"}


@pytest.mark.parametrize("when,shown,waiting", [
    (NOON, True, True),                                        # hidden until 6 PM
    (NOON.replace(hour=18, minute=1), True, False),            # visible after 6 PM
    (datetime(2026, 12, 27, 19, 0, tzinfo=m.TZ), False, False),  # Sunday
])
def test_reminder(app, monkeypatch, when, shown, waiting):
    monkeypatch.setattr(m, "now", lambda: when)
    bala = Client(app, "bala")
    match = re.search(r'data-wait="(\d+)"', bala.get("/").text)
    assert bool(match) is shown
    if match:
        assert (int(match[1]) > 0) is waiting
        bala.post("/reports/daily", about=f"dept:{SOFTWARE}", work_done="done")
        assert "data-wait" not in bala.get("/").text
    assert "data-wait" not in Client(app, "mgr").get("/").text


def test_user_management_and_login_limit(app):
    admin = Client(app, "admin")
    admin.post("/users", username="new", full_name="New", password="password1",
               dept_1="User", dept_3="Manager")
    page = admin.get("/users").text
    assert "User in Admin &amp; IR, Manager in Marketing" in page
    assert "<main>" in page
    assert 'data-people-query' in page and 'data-people-search' in page
    assert 'class="people-table"' in page and 'data-person-toggle' in page
    assert "New" in page and "new" in page
    assign(admin, BALA, SOFTWARE)
    admin.post(f"/users/{BALA}", active="on")  # would drop a department with open tasks
    assert titles(Client(app, "bala")) == {"Count stock"}
    stranger = app.test_client()
    token = re.search(r'name="csrf" value="(\w+)"', stranger.get("/login").text)
    assert token
    page = stranger.get("/login")
    for _ in range(9):
        page = stranger.post("/login", data={"csrf": token[1], "username": "mgr", "password": "no"})
    assert "Too many wrong attempts" in page.text


OLD_SCHEMA = """
CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE, full_name TEXT,
 password_hash TEXT, role TEXT CHECK (role IN ('Admin','Manager','User')), active INTEGER DEFAULT 1, created_on TEXT);
CREATE TABLE locations(id INTEGER PRIMARY KEY, name TEXT, active INTEGER DEFAULT 1);
CREATE TABLE tasks(id INTEGER PRIMARY KEY, title TEXT, description TEXT DEFAULT '', location_id INTEGER,
 assigned_to INTEGER, created_by INTEGER, priority TEXT, status TEXT DEFAULT 'Pending', due_date TEXT,
 start_date TEXT, target_date TEXT, completed_on TEXT, created_at TEXT);
INSERT INTO users VALUES (1,'boss','Boss','x','Admin',1,'2026-01-01'),(2,'m','M','x','Manager',1,'2026-01-01'),
 (3,'u','U','x','User',1,'2026-01-01');
INSERT INTO locations VALUES (1,'CCCD - CBE',1);
INSERT INTO tasks(id,title,location_id,assigned_to,created_by,priority,created_at)
 VALUES (1,'Old task',1,3,2,'Low','2026-11-05 10:00');
"""


def test_old_database_is_upgraded_and_copied(tmp_path):
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA)
    con.commit()
    con.close()
    db.init(path)
    db.init(path)  # running twice changes nothing
    d = db.Database(path)
    task = d.one("SELECT t.assigned_date, x.name FROM tasks t JOIN departments x ON x.id=t.department_id")
    assert (task["assigned_date"], task["name"]) == ("2026-11-05", "General")
    assert [r["role"] for r in d.all("SELECT role FROM memberships ORDER BY user_id")] == ["Manager", "User"]
    d.close()
    if PG:
        from copy_to_postgres import copy
        reset_postgres()
        copy(path, PG)
        d = db.Database(PG)
        assert d.one("SELECT title FROM tasks")["title"] == "Old task"
        assert d.insert("INSERT INTO departments(name) VALUES ('Next')") == 6
        d.close()
