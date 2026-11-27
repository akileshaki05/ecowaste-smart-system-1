import re
import secrets
from datetime import date, datetime, timedelta

from flask import abort, flash, redirect, session, url_for

from db import execute, query

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?\d{10,13}$")

STEPS = ["pending", "assigned", "on_the_way", "collected", "completed"]
STATUS_LABELS = {
    "pending": "Pending", "assigned": "Assigned", "on_the_way": "On the Way",
    "collected": "Collected", "completed": "Completed", "cancelled": "Cancelled",
    "requested": "Requested", "accepted": "Accepted", "rejected": "Rejected",
}


def role_guard(bp, role):
    """Every route in the blueprint requires a logged-in user with this exact role."""
    @bp.before_request
    def _check():
        if "uid" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("auth.login"))
        if session.get("role") != role:
            abort(403)


def to_float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def valid_password(pw):
    return len(pw) >= 8 and re.search(r"[A-Za-z]", pw) and re.search(r"\d", pw)


def notify(user_id, message):
    execute("INSERT INTO notifications (user_id, message) VALUES (%s, %s)", (user_id, message[:255]))


def current_price(category_id):
    r = query("SELECT price_per_kg FROM waste_prices WHERE category_id=%s "
              "ORDER BY effective_date DESC, id DESC LIMIT 1", (category_id,), one=True)
    return r["price_per_kg"] if r else 0.0


def price_overview():
    """Every category with its current and previous price."""
    return query("""
        SELECT c.id, c.name, c.type, c.description,
          (SELECT price_per_kg FROM waste_prices p WHERE p.category_id=c.id
             ORDER BY effective_date DESC, id DESC LIMIT 1) AS cur,
          (SELECT price_per_kg FROM waste_prices p WHERE p.category_id=c.id
             ORDER BY effective_date DESC, id DESC LIMIT 1 OFFSET 1) AS prev
        FROM waste_categories c ORDER BY c.name""")


def pay(user_id, direction, amount, description, request_id=None, order_id=None, ref=None):
    """Sandbox payment: records a successful transaction (no real gateway is called)."""
    ref = ref or "SIM-" + secrets.token_hex(4).upper()
    execute("INSERT INTO transactions (user_id, request_id, order_id, direction, amount, description, reference) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)", (user_id, request_id, order_id, direction, round(amount, 2), description, ref))
    return ref


def parse_date(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def parse_time(s):
    try:
        return datetime.strptime(s, "%H:%M").time()
    except (TypeError, ValueError):
        return None


def clean_coords(lat, lng):
    lat, lng = to_float(lat), to_float(lng)
    if lat is None or lng is None or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None, None
    return lat, lng


def fmt_date(v):
    if isinstance(v, (date, datetime)):
        return v.strftime("%d %b %Y")
    return v or ""


def fmt_datetime(v):
    return v.strftime("%d %b %Y, %H:%M") if isinstance(v, datetime) else (v or "")


def fmt_time(v):
    if isinstance(v, timedelta):
        m = int(v.total_seconds() // 60)
        return f"{m // 60:02d}:{m % 60:02d}"
    return str(v or "")[:5]
