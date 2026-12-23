"""Fill an EMPTY database with sample people and tasks, for trying the app out."""
from datetime import timedelta

from app import add_note, add_user, create_app, insert, one, q, run, stamp, today

PASSWORD = "demo12345"
app = create_app()
with app.app_context():
    if one("SELECT 1 AS x FROM users"):
        raise SystemExit("Database already has users; demo data not added.")
    t = today()
    dept = {d["name"]: d["id"] for d in q("SELECT * FROM departments")}
    add_user("admin", "Admin", PASSWORD, admin=True)
    mgr = add_user("manager", "Meena", PASSWORD,
                   departments={dept["Software"]: "Manager", dept["Marketing"]: "Manager"})
    # Arun is a User in Software and the Manager of Design.
    people = [("arun", "Arun", {dept["Software"]: "User", dept["Design"]: "Manager"}),
              ("bala", "Bala", {dept["Software"]: "User"}),
              ("divya", "Divya", {dept["Design"]: "User"}),
              ("kumar", "Kumar", {dept["Marketing"]: "User"})]
    staff = [add_user(u, n, PASSWORD, departments=d) for u, n, d in people]
    run("UPDATE users SET created_on=?", ((t - timedelta(days=30)).isoformat(),))
    tasks = [("Stock count", 0, "Software"), ("Server backup check", 1, "Software"),
             ("Brochure layout", 2, "Design"), ("Dealer campaign", 3, "Marketing"),
             ("Portal bug fixes", 0, "Software"), ("Signboard design", 2, "Design")]
    ids = []
    for i, (title, who, d) in enumerate(tasks):
        tid = insert("INSERT INTO tasks(title,department_id,location_id,assigned_to,created_by,"
                     "priority,assigned_date,due_date,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (title, dept[d], i % 6 + 1, staff[who], mgr, ["Low", "Medium", "High"][i % 3],
                      (t - timedelta(days=3)).isoformat(), (t + timedelta(days=i - 1)).isoformat(),
                      stamp()))
        add_note(tid, f"Assigned: {title}")
        ids.append((tid, dept[d], staff[who]))
    for back in range(1, 30):
        day = t - timedelta(days=back)
        count = 0 if back in (4, 11, 19) else (2 if back % 3 == 0 else 4)
        if day.weekday() == 6:
            continue
        for tid, department_id, user_id in ids[:count]:
            insert("INSERT INTO reports(user_id,task_id,department_id,report_date,work_done,hours,"
                   "status,submitted_at) VALUES (?,?,?,?,?,?,?,?)",
                   (user_id, tid, department_id, day.isoformat(), "Sample daily update", 8,
                    "In Progress", day.isoformat() + " 18:00"))
    for tid, _, _ in ids[:2]:
        run("UPDATE tasks SET status='In Progress' WHERE id=?", (tid,))
    run("UPDATE tasks SET status='Completed', completed_on=? WHERE id=?", (t.isoformat(), ids[2][0]))
print(f"Demo ready. Logins: admin, manager, arun, bala, divya, kumar  (password {PASSWORD})")
