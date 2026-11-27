from datetime import date

from flask import Blueprint, abort, flash, jsonify, make_response, redirect, render_template, request, session, url_for

from db import execute, query, transaction, update
from utils import (clean_coords, current_price, notify, parse_date, parse_time, price_overview,
                   role_guard, to_float)

bp = Blueprint("household", __name__, url_prefix="/household")
role_guard(bp, "household")
ACTIVE = "('pending','assigned','on_the_way','collected')"


def own_request(rid):
    r = query("SELECT r.*, c.name category FROM collection_requests r JOIN waste_categories c ON c.id=r.category_id "
              "WHERE r.id=%s AND r.household_id=%s", (rid, session["uid"]), one=True)
    if not r:
        abort(404)
    return r


@bp.route("/")
def dashboard():
    uid = session["uid"]
    s = query(f"SELECT COALESCE(SUM(status='completed'),0) completed, "
              f"COALESCE(SUM(status IN {ACTIVE}),0) pending FROM collection_requests WHERE household_id=%s",
              (uid,), one=True)
    kg = query("SELECT COALESCE(SUM(w.actual_weight),0) kg FROM waste_records w JOIN collection_requests r "
               "ON r.id=w.request_id WHERE r.household_id=%s", (uid,), one=True)["kg"]
    earn = query("SELECT COALESCE(SUM(amount),0) e FROM transactions WHERE user_id=%s AND direction='credit' "
                 "AND request_id IS NOT NULL", (uid,), one=True)["e"]
    bycat = query("SELECT c.name, SUM(w.actual_weight) kg FROM waste_records w JOIN collection_requests r ON r.id=w.request_id "
                  "JOIN waste_categories c ON c.id=w.category_id WHERE r.household_id=%s GROUP BY c.name ORDER BY kg DESC", (uid,))
    recent = query("SELECT r.id, r.status, r.pickup_date, r.est_weight, c.name category FROM collection_requests r "
                   "JOIN waste_categories c ON c.id=r.category_id WHERE r.household_id=%s ORDER BY r.created_at DESC, r.id DESC LIMIT 6", (uid,))
    notes = query("SELECT message, created_at FROM notifications WHERE user_id=%s ORDER BY created_at DESC, id DESC LIMIT 5", (uid,))
    return render_template("household/dashboard.html", s=s, kg=kg, earn=earn, bycat=bycat, recent=recent, notes=notes)


@bp.route("/estimator")
def estimator():
    return render_template("household/estimator.html", cats=price_overview())


@bp.route("/prices")
def prices():
    return render_template("household/prices.html", cats=price_overview())


@bp.route("/api/price-history")
def price_history():
    cid = request.args.get("cat", type=int)
    rows = query("SELECT effective_date d, price_per_kg p FROM waste_prices WHERE category_id=%s ORDER BY effective_date, id", (cid,))
    return jsonify(labels=[r["d"].strftime("%b %Y") for r in rows], values=[r["p"] for r in rows])


@bp.route("/book", methods=["GET", "POST"])
def book():
    uid = session["uid"]
    cats = price_overview()
    h = query("SELECT address FROM households WHERE user_id=%s", (uid,), one=True)
    if request.method == "POST":
        f = request.form
        cat = next((c for c in cats if c["id"] == f.get("category_id", type=int)), None)
        wt, addr = to_float(f.get("weight")), f.get("address", "").strip()
        pd, pt = parse_date(f.get("date")), parse_time(f.get("time"))
        lat, lng = clean_coords(f.get("lat"), f.get("lng"))
        errs = []
        if not cat: errs.append("Choose a waste category.")
        if wt is None or not 0 < wt <= 500: errs.append("Enter a weight between 0.1 and 500 kg.")
        if not 8 <= len(addr) <= 255: errs.append("Enter a complete pickup address.")
        if not pd or pd < date.today(): errs.append("Choose a pickup date today or later.")
        if not pt: errs.append("Choose a pickup time.")
        if errs:
            for e in errs: flash(e, "danger")
            return render_template("household/book.html", cats=cats, h=h, form=f)
        est = round(wt * (cat["cur"] or 0), 2)
        with transaction():
            rid = execute("INSERT INTO collection_requests (household_id,category_id,est_weight,est_value,pickup_date,"
                          "pickup_time,address,lat,lng) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                          (uid, cat["id"], wt, est, pd, pt.strftime("%H:%M"), addr, lat, lng))
            notify(uid, f"Pickup #{rid} booked for {pd:%d %b %Y}. We are finding a collector.")
            execute("INSERT INTO notifications (user_id, message) SELECT user_id, %s FROM collectors WHERE available=1",
                    (f"New pickup request #{rid}: {cat['name']} ~{wt:g} kg.",))
        flash(f"Booking confirmed! Pickup #{rid} - estimated value ₹{est:,.2f}.", "success")
        return redirect(url_for("household.track", id=rid))
    return render_template("household/book.html", cats=cats, h=h, form={"category_id": request.args.get("cat", "")})


@bp.route("/track")
def track():
    uid = session["uid"]
    active = query(f"SELECT r.id, r.status, c.name category FROM collection_requests r JOIN waste_categories c "
                   f"ON c.id=r.category_id WHERE r.household_id=%s AND r.status IN {ACTIVE} ORDER BY r.created_at DESC", (uid,))
    sel = request.args.get("id", type=int) or (active[0]["id"] if active else None)
    req = own_request(sel) if sel else None
    return render_template("household/track.html", active=active, req=req)


@bp.route("/api/track/<int:rid>")
def api_track(rid):
    r = own_request(rid)
    col = None
    if r["collector_id"]:
        col = query("SELECT u.name, u.phone, c.vehicle, c.lat, c.lng, c.loc_updated FROM collectors c "
                    "JOIN users u ON u.id=c.user_id WHERE c.user_id=%s", (r["collector_id"],), one=True)
        if col:
            if r["status"] != "on_the_way":
                col["lat"] = col["lng"] = None  # location only shared while the collector is travelling
            col["loc_updated"] = col["loc_updated"].strftime("%H:%M:%S") if col["loc_updated"] else None
    return jsonify(status=r["status"], collector=col)


@bp.route("/cancel/<int:rid>", methods=["POST"])
def cancel(rid):
    own_request(rid)
    if update("UPDATE collection_requests SET status='cancelled' WHERE id=%s AND status='pending'", (rid,)):
        flash(f"Pickup #{rid} cancelled.", "info")
    else:
        flash("Only pending pickups can be cancelled.", "warning")
    return redirect(url_for("household.track"))


@bp.route("/history")
def history():
    uid = session["uid"]
    rows = query("SELECT r.id, r.status, r.pickup_date, r.est_weight, r.est_value, c.name category, w.actual_weight, "
                 "w.final_value, w.price_per_kg, u.name collector, f.rating FROM collection_requests r "
                 "JOIN waste_categories c ON c.id=r.category_id LEFT JOIN waste_records w ON w.request_id=r.id "
                 "LEFT JOIN users u ON u.id=r.collector_id LEFT JOIN feedback f ON f.request_id=r.id "
                 "WHERE r.household_id=%s ORDER BY r.created_at DESC, r.id DESC", (uid,))
    txns = query("SELECT * FROM transactions WHERE user_id=%s ORDER BY created_at DESC, id DESC", (uid,))
    return render_template("household/history.html", rows=rows, txns=txns)


@bp.route("/receipt/<int:rid>")
def receipt(rid):
    r = query("SELECT r.id, r.address, r.pickup_date, c.name category, w.actual_weight, w.price_per_kg, "
              "w.final_value, hu.name household, hu.phone hphone, cu.name collector, cu.phone cphone, "
              "(SELECT reference FROM transactions t WHERE t.request_id=r.id AND t.user_id=r.household_id LIMIT 1) ref, "
              "w.recorded_at FROM collection_requests r JOIN waste_categories c ON c.id=r.category_id "
              "JOIN waste_records w ON w.request_id=r.id JOIN users hu ON hu.id=r.household_id "
              "JOIN users cu ON cu.id=r.collector_id WHERE r.id=%s AND r.household_id=%s AND r.status='completed'",
              (rid, session["uid"]), one=True)
    if not r:
        abort(404)
    resp = make_response(render_template("household/receipt.html", r=r, dl=bool(request.args.get("dl"))))
    if request.args.get("dl"):
        resp.headers["Content-Disposition"] = f"attachment; filename=ecowaste-receipt-{rid}.html"
    return resp


@bp.route("/feedback/<int:rid>", methods=["POST"])
def feedback(rid):
    r = own_request(rid)
    rating, comment = request.form.get("rating", type=int), request.form.get("comment", "").strip()[:500]
    if r["status"] != "completed" or not r["collector_id"] or rating not in range(1, 6):
        flash("Feedback needs a completed pickup and a rating of 1-5.", "danger")
    elif query("SELECT id FROM feedback WHERE request_id=%s", (rid,), one=True):
        flash("You already rated this pickup.", "warning")
    else:
        execute("INSERT INTO feedback (request_id,household_id,collector_id,rating,comment) VALUES (%s,%s,%s,%s,%s)",
                (rid, session["uid"], r["collector_id"], rating, comment))
        notify(r["collector_id"], f"You received a {rating}-star rating for pickup #{rid}.")
        flash("Thank you for your feedback!", "success")
    return redirect(url_for("household.history"))


@bp.route("/analytics")
def analytics():
    rows = query("SELECT DATE_FORMAT(w.recorded_at,'%%Y-%%m') m, SUM(w.actual_weight) total_kg, "
                 "SUM(CASE WHEN c.type='recyclable' THEN w.actual_weight ELSE 0 END) recyclable_kg, "
                 "SUM(CASE WHEN r.status='completed' THEN w.final_value ELSE 0 END) value, COUNT(*) pickups "
                 "FROM waste_records w JOIN collection_requests r ON r.id=w.request_id "
                 "JOIN waste_categories c ON c.id=w.category_id WHERE r.household_id=%s GROUP BY m ORDER BY m DESC LIMIT 12",
                 (session["uid"],))
    return render_template("household/analytics.html", rows=rows)
