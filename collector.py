from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

from db import execute, query, transaction, update
from utils import clean_coords, current_price, notify, pay, role_guard, to_float

bp = Blueprint("collector", __name__, url_prefix="/collector")
role_guard(bp, "collector")
OPEN_SQL = ("SELECT r.id, r.est_weight, r.est_value, r.pickup_date, r.pickup_time, r.address, c.name category, u.name household "
            "FROM collection_requests r JOIN waste_categories c ON c.id=r.category_id JOIN users u ON u.id=r.household_id "
            "WHERE r.status='pending' AND r.id NOT IN (SELECT request_id FROM pickup_assignments WHERE collector_id=%s "
            "AND status='rejected') ORDER BY r.pickup_date, r.pickup_time")


@bp.route("/")
def dashboard():
    uid = session["uid"]
    prof = query("SELECT u.name,u.email,u.phone,c.vehicle,c.area,c.available FROM users u JOIN collectors c "
                 "ON c.user_id=u.id WHERE u.id=%s", (uid,), one=True)
    s = query("SELECT COALESCE(SUM(status IN ('assigned','on_the_way','collected')),0) active, "
              "COALESCE(SUM(status='completed'),0) completed FROM collection_requests WHERE collector_id=%s", (uid,), one=True)
    s["open"] = len(query(OPEN_SQL, (uid,)))
    rating = query("SELECT ROUND(AVG(rating),1) avg, COUNT(*) n FROM feedback WHERE collector_id=%s", (uid,), one=True)
    t = query("SELECT COALESCE(SUM(CASE WHEN direction='credit' THEN amount END),0) cr, "
              "COALESCE(SUM(CASE WHEN direction='debit' THEN amount END),0) db FROM transactions WHERE user_id=%s", (uid,), one=True)
    recent = query("SELECT r.id, r.status, r.pickup_date, r.est_weight, c.name category, u.name household "
                   "FROM collection_requests r JOIN waste_categories c ON c.id=r.category_id JOIN users u ON u.id=r.household_id "
                   "WHERE r.collector_id=%s ORDER BY r.created_at DESC, r.id DESC LIMIT 6", (uid,))
    return render_template("collector/dashboard.html", prof=prof, s=s, rating=rating, t=t, recent=recent)


@bp.route("/availability", methods=["POST"])
def availability():
    update("UPDATE collectors SET available = 1 - available WHERE user_id=%s", (session["uid"],))
    flash("Availability updated.", "success")
    return redirect(request.referrer or url_for("collector.dashboard"))


@bp.route("/requests")
def requests():
    return render_template("collector/requests.html", rows=query(OPEN_SQL, (session["uid"],)))


@bp.route("/requests/<int:rid>/<action>", methods=["POST"])
def respond(rid, action):
    uid = session["uid"]
    if action not in ("accept", "reject"):
        flash("Unknown action.", "danger")
        return redirect(url_for("collector.requests"))
    if action == "reject":
        execute("INSERT INTO pickup_assignments (request_id,collector_id,status) SELECT id,%s,'rejected' FROM "
                "collection_requests WHERE id=%s AND status='pending' ON DUPLICATE KEY UPDATE status='rejected'", (uid, rid))
        flash("Request hidden from your list.", "info")
        return redirect(url_for("collector.requests"))
    if not query("SELECT available FROM collectors WHERE user_id=%s", (uid,), one=True)["available"]:
        flash("You are marked unavailable. Turn availability on to accept pickups.", "warning")
        return redirect(url_for("collector.requests"))
    r = query("SELECT household_id FROM collection_requests WHERE id=%s", (rid,), one=True)
    with transaction():
        n = update("UPDATE collection_requests SET status='assigned', collector_id=%s WHERE id=%s AND status='pending'", (uid, rid))
        if n:
            execute("INSERT INTO pickup_assignments (request_id,collector_id,status) VALUES (%s,%s,'accepted') "
                    "ON DUPLICATE KEY UPDATE status='accepted'", (rid, uid))
    if n:
        notify(r["household_id"], f"Collector {session['name']} accepted your pickup #{rid}.")
        flash(f"Pickup #{rid} accepted. Find it under My Pickups.", "success")
        return redirect(url_for("collector.pickups"))
    flash("This request is no longer available.", "warning")
    return redirect(url_for("collector.requests"))


@bp.route("/pickups")
def pickups():
    rows = query("SELECT r.id, r.status, r.est_weight, r.pickup_date, r.pickup_time, r.address, r.lat, r.lng, "
                 "c.name category, u.name household, u.phone, "
                 "(SELECT price_per_kg FROM waste_prices p WHERE p.category_id=r.category_id "
                 "ORDER BY effective_date DESC, id DESC LIMIT 1) price, w.actual_weight, w.final_value "
                 "FROM collection_requests r JOIN waste_categories c ON c.id=r.category_id JOIN users u ON u.id=r.household_id "
                 "LEFT JOIN waste_records w ON w.request_id=r.id "
                 "WHERE r.collector_id=%s AND r.status IN ('assigned','on_the_way','collected') "
                 "ORDER BY r.pickup_date, r.pickup_time", (session["uid"],))
    return render_template("collector/pickups.html", rows=rows)


@bp.route("/pickups/<int:rid>/advance", methods=["POST"])
def advance(rid):
    uid = session["uid"]
    r = query("SELECT * FROM collection_requests WHERE id=%s AND collector_id=%s", (rid, uid), one=True)
    if not r:
        flash("Pickup not found.", "danger")
        return redirect(url_for("collector.pickups"))
    st = r["status"]
    if st == "assigned":
        if update("UPDATE collection_requests SET status='on_the_way' WHERE id=%s AND status='assigned'", (rid,)):
            notify(r["household_id"], f"Your collector is on the way for pickup #{rid}.")
            flash("Status: On the Way. Share your location so the household can track you.", "success")
    elif st == "on_the_way":
        wt = to_float(request.form.get("weight"))
        if wt is None or not 0 < wt <= 2000:
            flash("Enter the actual weight (0.1 - 2000 kg).", "danger")
            return redirect(url_for("collector.pickups"))
        price = current_price(r["category_id"])
        value = round(wt * price, 2)
        with transaction():
            n = update("UPDATE collection_requests SET status='collected' WHERE id=%s AND status='on_the_way'", (rid,))
            if n:
                execute("INSERT INTO waste_records (request_id,collector_id,category_id,actual_weight,price_per_kg,final_value,"
                        "available_kg) VALUES (%s,%s,%s,%s,%s,%s,%s)", (rid, uid, r["category_id"], wt, price, value, wt))
        if n:
            notify(r["household_id"], f"Pickup #{rid} collected: {wt:g} kg x ₹{price:g}/kg = ₹{value:,.2f}.")
            flash(f"Collected {wt:g} kg. Final value ₹{value:,.2f}.", "success")
    elif st == "collected":
        rec = query("SELECT final_value FROM waste_records WHERE request_id=%s", (rid,), one=True)
        with transaction():
            n = update("UPDATE collection_requests SET status='completed' WHERE id=%s AND status='collected'", (rid,))
            if n and rec["final_value"] > 0:
                ref = pay(uid, "debit", rec["final_value"], f"Payout to household for pickup #{rid}", request_id=rid)
                pay(r["household_id"], "credit", rec["final_value"], f"Payment for pickup #{rid}", request_id=rid, ref=ref)
        if n:
            notify(r["household_id"], f"Pickup #{rid} completed. Payment of ₹{rec['final_value']:,.2f} recorded - download your receipt.")
            flash("Pickup completed and payment recorded (simulated).", "success")
    return redirect(url_for("collector.pickups"))


@bp.route("/location", methods=["POST"])
def location():
    data = request.get_json(silent=True) or {}
    lat, lng = clean_coords(data.get("lat"), data.get("lng"))
    if lat is None:
        return jsonify(ok=False), 400
    update("UPDATE collectors SET lat=%s, lng=%s, loc_updated=NOW() WHERE user_id=%s", (lat, lng, session["uid"]))
    return jsonify(ok=True)


@bp.route("/history")
def history():
    rows = query("SELECT r.id, r.pickup_date, c.name category, u.name household, w.actual_weight, w.price_per_kg, w.final_value "
                 "FROM collection_requests r JOIN waste_categories c ON c.id=r.category_id JOIN users u ON u.id=r.household_id "
                 "LEFT JOIN waste_records w ON w.request_id=r.id WHERE r.collector_id=%s AND r.status='completed' "
                 "ORDER BY r.created_at DESC, r.id DESC", (session["uid"],))
    return render_template("collector/history.html", rows=rows)


@bp.route("/inventory")
def inventory():
    rows = query("SELECT w.id, w.request_id, w.actual_weight, w.available_kg, w.listed, w.ask_price_per_kg, w.price_per_kg, "
                 "c.name category, c.type FROM waste_records w JOIN waste_categories c ON c.id=w.category_id "
                 "WHERE w.collector_id=%s AND w.available_kg>0 ORDER BY w.recorded_at DESC", (session["uid"],))
    return render_template("collector/inventory.html", rows=rows)


@bp.route("/inventory/<int:wid>/<action>", methods=["POST"])
def stock(wid, action):
    uid = session["uid"]
    if action == "list":
        ask = to_float(request.form.get("ask"))
        if ask is None or not 0 <= ask <= 100000:
            flash("Enter a valid asking price per kg.", "danger")
        elif update("UPDATE waste_records w JOIN waste_categories c ON c.id=w.category_id SET w.listed=1, w.ask_price_per_kg=%s "
                    "WHERE w.id=%s AND w.collector_id=%s AND c.type<>'non-recyclable'", (ask, wid, uid)):
            flash("Listed on the Recycler Marketplace.", "success")
        else:
            flash("Non-recyclable waste cannot be listed.", "warning")
    elif action == "unlist":
        update("UPDATE waste_records SET listed=0 WHERE id=%s AND collector_id=%s", (wid, uid))
        flash("Removed from the marketplace.", "info")
    return redirect(url_for("collector.inventory"))


@bp.route("/orders")
def orders():
    rows = query("SELECT o.*, r.company, u.phone, u.email, c.name category FROM marketplace_orders o "
                 "JOIN recyclers r ON r.user_id=o.recycler_id JOIN users u ON u.id=o.recycler_id "
                 "JOIN waste_records w ON w.id=o.record_id JOIN waste_categories c ON c.id=w.category_id "
                 "WHERE o.collector_id=%s ORDER BY o.created_at DESC, o.id DESC", (session["uid"],))
    return render_template("collector/orders.html", rows=rows)


@bp.route("/orders/<int:oid>/<action>", methods=["POST"])
def order_action(oid, action):
    uid = session["uid"]
    o = query("SELECT * FROM marketplace_orders WHERE id=%s AND collector_id=%s", (oid, uid), one=True)
    if not o or action not in ("accept", "reject", "complete"):
        flash("Order not found.", "danger")
        return redirect(url_for("collector.orders"))
    if action == "accept":
        n = 0
        try:
            with transaction():
                n = update("UPDATE marketplace_orders SET status='accepted' WHERE id=%s AND status='requested'", (oid,))
                if n and not update("UPDATE waste_records SET available_kg=available_kg-%s WHERE id=%s AND available_kg>=%s",
                                    (o["quantity_kg"], o["record_id"], o["quantity_kg"])):
                    raise ValueError("insufficient stock")  # rolls back the status change
        except ValueError:
            n = 0
            flash("Not enough stock left for this order.", "danger")
            return redirect(url_for("collector.orders"))
        msg = ("accepted", "Order accepted. Stock reserved.") if n else (None, None)
    elif action == "reject":
        n = update("UPDATE marketplace_orders SET status='rejected' WHERE id=%s AND status='requested'", (oid,))
        msg = ("rejected", "Order rejected.") if n else (None, None)
    else:
        with transaction():
            n = update("UPDATE marketplace_orders SET status='completed' WHERE id=%s AND status='accepted'", (oid,))
            if n:
                ref = pay(o["recycler_id"], "debit", o["total"], f"Purchase order #{oid}", order_id=oid)
                pay(uid, "credit", o["total"], f"Sale for order #{oid}", order_id=oid, ref=ref)
        msg = ("completed", "Order completed and payment recorded (simulated).") if n else (None, None)
    if msg[0]:
        notify(o["recycler_id"], f"Your purchase order #{oid} was {msg[0]} by {session['name']}.")
        flash(msg[1], "success")
    else:
        flash("This order can no longer be changed.", "warning")
    return redirect(url_for("collector.orders"))


@bp.route("/earnings")
def earnings():
    uid = session["uid"]
    t = query("SELECT COALESCE(SUM(CASE WHEN direction='credit' THEN amount END),0) cr, "
              "COALESCE(SUM(CASE WHEN direction='debit' THEN amount END),0) db FROM transactions WHERE user_id=%s", (uid,), one=True)
    monthly = query("SELECT DATE_FORMAT(created_at,'%%Y-%%m') m, SUM(CASE WHEN direction='credit' THEN amount ELSE 0 END) cr, "
                    "SUM(CASE WHEN direction='debit' THEN amount ELSE 0 END) db FROM transactions WHERE user_id=%s "
                    "GROUP BY m ORDER BY m DESC LIMIT 12", (uid,))
    txns = query("SELECT * FROM transactions WHERE user_id=%s ORDER BY created_at DESC, id DESC", (uid,))
    return render_template("collector/earnings.html", t=t, monthly=monthly[::-1], txns=txns)
