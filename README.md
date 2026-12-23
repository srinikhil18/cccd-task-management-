# Task Manager

## Try it with sample data
Needs Python 3.10 or newer. In this folder:

    python -m venv venv
    venv\Scripts\activate          (Windows)
    source venv/bin/activate       (Mac / Linux)
    pip install -r requirements.txt
    python seed_demo.py
    python app.py

Open http://127.0.0.1:5000. Logins: `admin`, `manager`, `arun`, `bala`, `divya`, `kumar`.
All use the password `demo12345`.

## Start using it for real (on this computer only)
Delete the `data` folder (this removes the sample data), then:

    flask --app app create-admin
    python app.py

## Put it online for all locations
You need a Linux server with Docker, and a domain name pointing to it (ports 80 and 443 open).

1. Copy this folder to the server.
2. Copy `.env.example` to `.env` and fill in the three values.
3. **If you have data from an earlier version**, copy its `data` folder here and run this
   before anything else (keep a backup of it):

       docker compose run --rm --user root -v "$PWD/data:/old" app sh -c 'python copy_to_postgres.py /old/tasks.db "$DATABASE_URL"'

4. Start: `docker compose up -d --build`
5. New installations only:

       docker compose exec app flask --app app create-admin

Everyone then opens `https://your-domain`.

Back up often:

    docker compose exec db pg_dump -U tasks tasks > backup.sql

Using a cloud service with its own PostgreSQL instead: set `DATABASE_URL`, `APP_SECRET` and
`APP_HTTPS=1`, and start with `waitress-serve --listen=0.0.0.0:$PORT --call app:create_app`.

## Departments and roles
Admin is company-wide. Manager or User is chosen **per department**, under Users and roles.
People with roles in multiple departments can switch department context from the dashboard.
Selecting a department applies that department's role and data permissions across the app;
select "All departments" to return to the combined view.

| | Admin | Manager (in their departments) | User |
|---|---|---|---|
| See tasks and reports | all | that department's, plus own | own only |
| Create, assign, edit tasks | yes | yes | no |
| Delete tasks | yes | no | no |
| Set timeline | yes | yes | own tasks |
| Submit reports | no | own tasks | own tasks |
| Manage people and departments | yes | no | no |

After upgrading old data, everyone is in a department called "General". Move people and open
tasks to the real departments, then hide "General".

## Calendar and reminder
- Anyone who is a User in at least one department sends a daily report, counted once.
- Green: all of them reported. Yellow: some did. Red: none did.
- Click a date to see the reports.
- After 6 PM on working days, people who have not reported see a reminder inside the app
  (`APP_REMINDER_HOUR` changes the hour). It does not send email or phone alerts.
- Sunday is a day off (`APP_DAYS_OFF`, Monday=0 ... Sunday=6). Holidays and leave are not tracked.
- Reports are limited to 200 characters and are dated the day they are sent.
- Eight wrong passwords block that username for 15 minutes.

## Tests
    pip install pytest
    python -m pytest

Set `TEST_DATABASE_URL` to also test on PostgreSQL. The tests **erase** that database.
