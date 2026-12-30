"""MySQL helpers: one connection per request, parameterised queries only (prevents SQL injection)."""
from contextlib import contextmanager
from decimal import Decimal
import os

import pymysql
from flask import current_app, g


def get_db():
    if "db" not in g:
        c = current_app.config
        kwargs = {
            "host": c["DB_HOST"],
            "port": c["DB_PORT"],
            "user": c["DB_USER"],
            "password": c["DB_PASSWORD"],
            "database": c["DB_NAME"],
            "charset": "utf8mb4",
            "autocommit": True,
            "cursorclass": pymysql.cursors.DictCursor,
            "connect_timeout": 10,
            "read_timeout": 10,
            "write_timeout": 10,
        }
        # Enable SSL on cloud MySQL (set DB_SSL=0 locally if your local MySQL doesn't use SSL)
        if os.environ.get("DB_SSL", "1") == "1":
            kwargs["ssl"] = {"ssl": True}

        g.db = pymysql.connect(**kwargs)
    else:
        # Reconnect automatically if the server dropped the connection
        g.db.ping(reconnect=True)
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        try:
            db.close()
        except Exception:
            pass


def _clean(row):
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in row.items()}


def query(sql, args=(), one=False):
    """SELECT. NOTE: a literal % in SQL (e.g. DATE_FORMAT) must be written %%."""
    with get_db().cursor() as cur:
        cur.execute(sql, args)
        rows = [_clean(r) for r in cur.fetchall()]
    return (rows[0] if rows else None) if one else rows


def execute(sql, args=()):
    """INSERT/UPDATE/DELETE. Returns lastrowid."""
    with get_db().cursor() as cur:
        cur.execute(sql, args)
        return cur.lastrowid


def update(sql, args=()):
    """UPDATE/DELETE. Returns the number of affected rows."""
    with get_db().cursor() as cur:
        return cur.execute(sql, args)


@contextmanager
def transaction():
    db = get_db()
    db.begin()
    try:
        yield
        db.commit()
    except Exception:
        db.rollback()
        raise
