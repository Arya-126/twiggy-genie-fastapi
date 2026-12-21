"""Seed catalogue and transactional per-user state."""

import contextlib
import hashlib
import json
import math
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(
    os.getenv("DATASET_DIR", ROOT / "1797832421911-twiggy_genie_v1/twiggy_genie_v1")
)
DB = Path(os.getenv("TWIGGY_DB", ROOT / "var/twiggy.sqlite3"))
R = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text("utf8"))}
D = {d["id"]: d for d in json.loads((DATA / "dishes.json").read_text("utf8"))}
CITIES = sorted({r["city"] for r in R.values()})
ALLERGIES = {a for d in D.values() for a in d["allergens"]}
Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
ALLOWED = {
    "veg": {"veg"},
    "jain": {"veg"},
    "eggetarian": {"egg", "veg"},
    "nonveg": {"nonveg", "veg", "egg"},
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Profile(Strict):
    city: str
    diet: Diet
    allergens: list[str] = Field(default_factory=list)
    budget: int = Field(default=500, ge=0, le=1000000, strict=True)
    address: str = Field(
        default="City demo delivery point", min_length=1, max_length=200
    )
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    remember: bool = False

    @field_validator("city")
    @classmethod
    def city_name(cls, v):
        v = v.strip().title()
        v = {"Bangalore": "Bengaluru", "Bombay": "Mumbai", "Madras": "Chennai"}.get(
            v, v
        )
        if v not in CITIES:
            raise ValueError("Choose one of the six delivery cities")
        return v

    @field_validator("allergens")
    @classmethod
    def allergy_names(cls, values):
        result = set()
        for v in values:
            a = v.strip().lower().replace(" ", "_").replace("-", "_").removesuffix("s")
            a = {"milk": "dairy", "groundnut": "peanut", "soya": "soy"}.get(a, a)
            if a == "nut":
                result.update(["tree_nut", "peanut"])
            elif a in ALLERGIES:
                result.add(a)
            else:
                raise ValueError(f"Unverified allergen: {v}")
        return sorted(result)

    @model_validator(mode="after")
    def coordinates(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Supply both coordinates")
        if self.lat is None:
            local = [r for r in R.values() if r["city"] == self.city]
            self.lat, self.lng = [
                round(sum(r[k] for r in local) / len(local), 6) for k in ("lat", "lng")
            ]
        return self


class RuleError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise RuleError(message)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@contextlib.contextmanager
def transaction(write=True):
    con = sqlite3.connect(DB, timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield con
        con.commit()
    finally:
        con.close()


def initialize():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,email TEXT UNIQUE,password BLOB,profile TEXT NOT NULL,version INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS grants(hash TEXT PRIMARY KEY,user TEXT REFERENCES users(id),expires REAL);
        CREATE TABLE IF NOT EXISTS lines(owner TEXT REFERENCES users(id),member TEXT REFERENCES users(id),dish TEXT,qty INTEGER CHECK(qty>0),limits TEXT,PRIMARY KEY(owner,member,dish));
        CREATE TABLE IF NOT EXISTS quotes(hash TEXT PRIMARY KEY,owner TEXT REFERENCES users(id),snapshot TEXT,expires REAL,challenge TEXT);
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,owner TEXT REFERENCES users(id),receipt TEXT,created REAL,status TEXT);
        CREATE TABLE IF NOT EXISTS groups(owner TEXT PRIMARY KEY REFERENCES users(id),invite TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS members(user TEXT PRIMARY KEY REFERENCES users(id),owner TEXT REFERENCES groups(owner));
        CREATE TABLE IF NOT EXISTS dialogue(user TEXT PRIMARY KEY REFERENCES users(id),state TEXT);
        CREATE TABLE IF NOT EXISTS receipts(user TEXT REFERENCES users(id),operation TEXT,key TEXT,args TEXT,result TEXT,PRIMARY KEY(user,operation,key));
        CREATE TABLE IF NOT EXISTS cart_policy(owner TEXT REFERENCES users(id),limits TEXT,PRIMARY KEY(owner,limits));
        CREATE TABLE IF NOT EXISTS invite_expiry(owner TEXT PRIMARY KEY,expires REAL);
        CREATE INDEX IF NOT EXISTS order_owner ON orders(owner,created);
        """)
        # Carry restrictions forward for carts created before cart-wide policy storage.
        for owner, raw in c.execute("SELECT owner,limits FROM lines").fetchall():
            limits = json.loads(raw)
            shared = {
                k: limits[k]
                for k in ("diet", "exclude_allergens", "max_total", "max_eta_minutes")
                if limits.get(k) is not None
            }
            c.execute(
                "INSERT OR IGNORE INTO cart_policy VALUES(?,?)",
                (owner, json.dumps(shared, sort_keys=True)),
            )


def new_user(c, p, email=None, password=None):
    u = secrets.token_urlsafe(16)
    c.execute(
        "INSERT INTO users(id,email,password,profile) VALUES(?,?,?,?)",
        (u, email, password, p.model_dump_json()),
    )
    return issue(c, u)


def issue(c, u):
    token = secrets.token_urlsafe(32)
    c.execute(
        "INSERT INTO grants VALUES(?,?,?)", (digest(token), u, time.time() + 86400)
    )
    return token


def subject(token):
    with transaction(False) as c:
        row = c.execute(
            "SELECT user FROM grants WHERE hash=? AND expires>?",
            (digest(token), time.time()),
        ).fetchone()
        return row[0] if row else None


def profile(c, u):
    return json.loads(
        c.execute("SELECT profile FROM users WHERE id=?", (u,)).fetchone()[0]
    )


def owner(c, u):
    row = c.execute("SELECT owner FROM members WHERE user=?", (u,)).fetchone()
    return row[0] if row else u


def profiles(c, o):
    return [profile(c, o)] + [
        profile(c, row[0])
        for row in c.execute("SELECT user FROM members WHERE owner=?", (o,))
    ]


def touch(c, o):
    c.execute("UPDATE users SET version=version+1 WHERE id=?", (o,))
    c.execute("DELETE FROM quotes WHERE owner=?", (o,))


def travel(p, r):
    a, b = map(math.radians, [p["lat"], r["lat"]])
    h = (
        math.sin((a - b) / 2) ** 2
        + math.cos(a)
        * math.cos(b)
        * math.sin(math.radians(p["lng"] - r["lng"]) / 2) ** 2
    )
    return math.ceil(12742 * math.asin(math.sqrt(min(1, h))) * 60 / 25)


def safe(d, p):
    return (
        d["veg_type"] in ALLOWED[p["diet"]]
        and (p["diet"] != "jain" or d["jain_friendly"])
        and not set(d["allergens"]).intersection(p["allergens"])
    )


def update_status(c):
    scale = max(0.01, float(os.getenv("SIM_SECONDS_PER_MINUTE", "2")))
    for row in c.execute(
        "SELECT * FROM orders WHERE status NOT IN ('DELIVERED','CANCELLED')"
    ).fetchall():
        cart = json.loads(row["receipt"])
        age = (time.time() - row["created"]) / scale
        status = next(
            s
            for t, s in [
                (cart["eta_minutes"], "DELIVERED"),
                (cart["prep_minutes"], "OUT_FOR_DELIVERY"),
                (4, "PREPARING"),
                (2, "ACCEPTED"),
                (-1, "PLACED"),
            ]
            if age >= t
        )
        if status != row["status"]:
            c.execute("UPDATE orders SET status=? WHERE id=?", (status, row["id"]))
