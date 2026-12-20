import os
import sqlite3
import csv
import io
from datetime import datetime
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, Response
import requests

app = Flask(__name__)
app.secret_key = os.urandom(24)

DB_PATH = "leads.db"
GRAPH_API_VERSION = "v21.0"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id TEXT UNIQUE,
            form_id TEXT,
            created_time TEXT,
            field_data TEXT,
            fetched_at TEXT
        );
    """)
    conn.commit()
    conn.close()


def get_setting(key, default=""):
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key, value):
    conn = get_db()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


# ---------- Auth ----------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if request.form["username"] == "admin" and request.form["password"] == "123":
            session["logged_in"] = True
            return redirect(url_for("dashboard"))
        flash("Invalid credentials")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- Dashboard / Settings ----------

@app.route("/", methods=["GET", "POST"])
@login_required
def dashboard():
    if request.method == "POST":
        fields = [
            "account_name", "meta_app_name", "page_id",
            "app_id", "user_access_token", "page_access_token",
            "system_user_token", "verify_token",
        ]
        for f in fields:
            set_setting(f, request.form.get(f, "").strip())
        flash("Settings saved")
        return redirect(url_for("dashboard"))

    settings = {k: get_setting(k) for k in [
        "account_name", "meta_app_name", "page_id",
        "app_id", "user_access_token", "page_access_token",
        "system_user_token", "verify_token",
    ]}
    return render_template("dashboard.html", settings=settings)


# ---------- Lead Fetching ----------

def fetch_leads_from_meta(form_id, access_token):
    """Call Graph API to get leads for a form."""
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{form_id}/leads"
    params = {
        "access_token": access_token,
        "fields": "id,created_time,field_data,form_id,ad_id",
        "limit": 100,
    }
    all_leads = []
    while url:
        resp = requests.get(url, params=params, timeout=30)
        data = resp.json()
        if "error" in data:
            raise Exception(data["error"].get("message", "Graph API error"))
        all_leads.extend(data.get("data", []))
        paging = data.get("paging", {})
        url = paging.get("next")
        params = {}  # next URL already contains params
    return all_leads


@app.route("/fetch-leads", methods=["POST"])
@login_required
def fetch_leads():
    form_ids_raw = request.form.get("form_ids", "").strip()
    if not form_ids_raw:
        flash("Please enter at least one Form ID")
        return redirect(url_for("leads_page"))

    access_token = get_setting("page_access_token") or get_setting("system_user_token")
    if not access_token:
        flash("Please configure Page Access Token or System User Token first")
        return redirect(url_for("dashboard"))

    form_ids = [f.strip() for f in form_ids_raw.split(",") if f.strip()]
    total_new = 0
    errors = []

    for form_id in form_ids:
        try:
            leads = fetch_leads_from_meta(form_id, access_token)
            conn = get_db()
            for lead in leads:
                lead_id = lead.get("id")
                created_time = lead.get("created_time")
                field_data = str(lead.get("field_data", []))
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO leads (lead_id, form_id, created_time, field_data, fetched_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (lead_id, form_id, created_time, field_data,
                         datetime.now().isoformat()),
                    )
                    if conn.total_changes:
                        total_new += 1
                except Exception:
                    pass
            conn.commit()
            conn.close()
        except Exception as e:
            errors.append(f"Form {form_id}: {str(e)}")

    if errors:
        flash("Errors: " + "; ".join(errors))
    else:
        flash(f"Fetched {total_new} new leads")

    return redirect(url_for("leads_page"))


@app.route("/leads")
@login_required
def leads_page():
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM leads ORDER BY created_time DESC"
    ).fetchall()
    conn.close()
    return render_template("leads.html", leads=rows)


@app.route("/export-csv")
@login_required
def export_csv():
    conn = get_db()
    rows = conn.execute(
        "SELECT lead_id, form_id, created_time, field_data, fetched_at FROM leads ORDER BY created_time DESC"
    ).fetchall()
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["lead_id", "form_id", "created_time", "field_data", "fetched_at"])
    for r in rows:
        writer.writerow([r["lead_id"], r["form_id"], r["created_time"],
                         r["field_data"], r["fetched_at"]])
    output.seek(0)

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=meta_leads.csv"},
    )


if __name__ == "__main__":
    init_db()
    app.run(host="127.0.0.1", port=5000, debug=True)
