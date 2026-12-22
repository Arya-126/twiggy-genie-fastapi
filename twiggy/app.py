import asyncio
import contextlib
import json
import logging
import os
import secrets
import sqlite3
import time
from collections import defaultdict

import bcrypt
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import commerce as shop, genie, store as s

logging.getLogger("httpx").setLevel(logging.WARNING)
mcp = FastMCP("Twiggy", stateless_http=True, json_response=True)
for tool in shop.TOOLS:
    mcp.tool()(tool)
transport = mcp.streamable_http_app()
turn_locks = defaultdict(asyncio.Lock)


async def simulate():
    while True:
        with s.transaction() as c:
            s.update_status(c)
        await asyncio.sleep(1)


@contextlib.asynccontextmanager
async def lifespan(app):
    s.initialize()
    async with mcp.session_manager.run():
        worker = asyncio.create_task(simulate())
        try:
            yield
        finally:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker


app = FastAPI(title="Twiggy Commerce", version="1.0", lifespan=lifespan)


def bearer(request):
    kind, _, value = request.headers.get("authorization", "").partition(" ")
    return value if kind.lower() == "bearer" else ""


def credential(request):
    return bearer(request) or request.cookies.get("twiggy", "")


class Access:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope)
        path = req.url.path
        origin = req.headers.get("origin")
        trusted = os.getenv("PUBLIC_ORIGIN", str(req.base_url).rstrip("/"))
        if (
            origin
            and origin != trusted
            and origin not in os.getenv("ALLOWED_ORIGINS", "").split(",")
        ):
            return await JSONResponse({"detail": "Origin denied"}, 403)(
                scope, receive, send
            )
        protected = path == "/mcp" or (
            path.startswith("/api/")
            and path
            not in [
                "/api/auth/demo",
                "/api/auth/signup",
                "/api/auth/login",
                "/api/eval/token",
                "/api/catalogue",
            ]
        )
        if protected:
            token = bearer(req) if path == "/mcp" else credential(req)
            user = s.subject(token) if token else None
            if not user:
                return await JSONResponse(
                    {"detail": "Authentication required"},
                    401,
                    headers={"WWW-Authenticate": "Bearer"},
                )(scope, receive, send)
            key = shop.principal.set(user)
            try:
                return await self.app(scope, receive, send)
            finally:
                shop.principal.reset(key)
        return await self.app(scope, receive, send)


app.add_middleware(Access)


@app.exception_handler(s.RuleError)
async def invalid(req, e):
    return JSONResponse({"detail": str(e)}, 409)


class Account(s.Strict):
    email: str = Field(pattern=r"^[^ @]+@[^ @]+\.[^ @]+$", max_length=254)
    password: str = Field(min_length=10, max_length=72)


class Signup(Account):
    profile: s.Profile


class Message(s.Strict):
    text: str = Field(min_length=1, max_length=1500)
    action_ref: str | None = Field(default=None, max_length=100)


class Join(s.Strict):
    invite: str


def session(resp, token):
    resp.set_cookie(
        "twiggy",
        token,
        httponly=True,
        secure=os.getenv("PUBLIC_ORIGIN", "").startswith("https"),
        samesite="strict",
        max_age=86400,
    )
    resp.headers["Cache-Control"] = "no-store"
    return {"ok": True}


@app.post("/api/eval/token")
def eval_token(p: s.Profile, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with s.transaction() as c:
        return {"token": s.new_user(c, p)}


@app.post("/api/auth/demo")
def demo(p: s.Profile, response: Response):
    with s.transaction() as c:
        return session(response, s.new_user(c, p))


@app.post("/api/auth/signup")
def signup(body: Signup, response: Response):
    raw = body.password.encode()
    s.require(len(raw) <= 72, "Password must fit in 72 bytes")
    pw = bcrypt.hashpw(raw, bcrypt.gensalt())
    try:
        with s.transaction() as c:
            return session(
                response, s.new_user(c, body.profile, body.email.lower(), pw)
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Email already in use") from None


@app.post("/api/auth/login")
def login(body: Account, response: Response):
    with s.transaction(False) as c:
        row = c.execute(
            "SELECT id,password FROM users WHERE email=?", (body.email.lower(),)
        ).fetchone()
    if (
        not row
        or len(body.password.encode()) > 72
        or not bcrypt.checkpw(body.password.encode(), row["password"])
    ):
        raise HTTPException(401, "Invalid credentials")
    with s.transaction() as c:
        return session(response, s.issue(c, row["id"]))


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    with s.transaction() as c:
        c.execute("DELETE FROM grants WHERE hash=?", (s.digest(credential(request)),))
    response.delete_cookie("twiggy")
    return {"ok": True}


@app.get("/api/profile")
def get_profile():
    with s.transaction(False) as c:
        return s.profile(c, shop.principal.get())


@app.post("/api/tokens")
def create_token(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with s.transaction() as c:
        token = s.issue(c, shop.principal.get())
    return {"token": token, "id": s.digest(token)}


@app.delete("/api/tokens/{token_id}")
def revoke_token(token_id: str):
    with s.transaction() as c:
        c.execute(
            "DELETE FROM grants WHERE user=? AND hash=?",
            (shop.principal.get(), token_id),
        )
    return {"ok": True}


@app.put("/api/profile")
def edit_profile(p: s.Profile):
    u = shop.principal.get()
    with s.transaction() as c:
        c.execute("UPDATE users SET profile=? WHERE id=?", (p.model_dump_json(), u))
        s.touch(c, s.owner(c, u))
    return p


@app.post("/api/group")
def group():
    u = shop.principal.get()
    invite = secrets.token_urlsafe(24)
    with s.transaction() as c:
        s.require(s.owner(c, u) == u, "Only the host can invite")
        c.execute(
            "INSERT INTO groups VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET invite=excluded.invite",
            (u, s.digest(invite)),
        )
        c.execute(
            "INSERT OR REPLACE INTO invite_expiry VALUES(?,?)", (u, time.time() + 86400)
        )
    return {"invite": invite}


@app.post("/api/group/join")
def join(body: Join):
    u = shop.principal.get()
    with s.transaction() as c:
        row = c.execute(
            "SELECT owner FROM groups JOIN invite_expiry USING(owner) WHERE invite=? AND expires>?",
            (s.digest(body.invite), time.time()),
        ).fetchone()
        s.require(row and row[0] != u, "Unknown invite")
        o = row[0]
        s.require(
            s.owner(c, u) == u
            and not c.execute("SELECT 1 FROM groups WHERE owner=?", (u,)).fetchone(),
            "Leave your group first",
        )
        s.require(
            s.profile(c, o)["city"] == s.profile(c, u)["city"],
            "Different delivery city",
        )
        c.execute("INSERT INTO members VALUES(?,?)", (u, o))
        view = shop.cart(c, u)
        s.require(not view.issues, "Group cart conflicts with profile")
        s.touch(c, u)
        s.touch(c, o)
    return {"ok": True}


@app.delete("/api/group")
def leave():
    u = shop.principal.get()
    with s.transaction() as c:
        o = s.owner(c, u)
        if o == u:
            c.execute("DELETE FROM lines WHERE owner=? AND member!=?", (u, u))
            c.execute("DELETE FROM members WHERE owner=?", (u,))
            c.execute("DELETE FROM groups WHERE owner=?", (u,))
        else:
            c.execute("DELETE FROM lines WHERE owner=? AND member=?", (o, u))
            c.execute("DELETE FROM members WHERE user=?", (u,))
        s.touch(c, o)
    return {"ok": True}


@app.get("/api/catalogue")
def metadata():
    return {
        "cities": s.CITIES,
        "allergens": sorted(s.ALLERGIES),
        "restaurants": len(s.R),
        "dishes": len(s.D),
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "restaurants": len(s.R),
        "dishes": len(s.D),
        "revision": os.getenv("RENDER_GIT_COMMIT"),
        "model": genie.inference.MODEL_ID if os.getenv("GENIE_GGUF") else None,
    }


@app.get("/api/orders")
def order_history():
    with s.transaction(False) as conn:
        return {
            "orders": [
                dict(r)
                for r in conn.execute(
                    "SELECT id,status FROM orders WHERE owner=? ORDER BY created DESC LIMIT 50",
                    (shop.principal.get(),),
                )
            ]
        }


def event(kind, data):
    return "event: " + kind + "\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"


@app.post("/api/chat")
async def chat(msg: Message, request: Request):
    u = shop.principal.get()
    tok = credential(request)
    queue = asyncio.Queue()

    async def emit(kind, data):
        await queue.put(event(kind, data))

    async def work():
        try:
            async with turn_locks[u]:
                reply = await genie.run_turn(u, tok, msg.text, emit, msg.action_ref)
        except s.RuleError as ex:
            reply = str(ex)
        except Exception:
            logging.exception("Chat transport or provider failure")
            await emit(
                "error",
                {
                    "message": "Could not complete the turn. Review the cart before retrying."
                },
            )
            reply = ""
        for word in reply.split(" "):
            await emit("reply", word + " ")
            await asyncio.sleep(0)
        await emit("done", {})
        await queue.put(None)

    async def stream():
        task = asyncio.create_task(work())
        try:
            while (part := await queue.get()) is not None:
                yield part
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.get("/api/events")
async def events(request: Request):
    u = shop.principal.get()
    tok = credential(request)

    async def stream():
        previous = None
        while s.subject(tok) == u and not await request.is_disconnected():
            with s.transaction(False) as c:
                cart = shop.cart(c, u)
                orders = [
                    dict(row)
                    for row in c.execute(
                        "SELECT id,status FROM orders WHERE owner=? ORDER BY created DESC LIMIT 5",
                        (u,),
                    )
                ]
            data = {"cart": cart.model_dump(), "orders": orders}
            if data != previous:
                yield event("snapshot", data)
                previous = data
            else:
                yield ": heartbeat\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.get("/api/restaurants")
def restaurants(
    query: str = "",
    cuisine: str = "",
    veg: bool = False,
    max_price: int | None = None,
    min_rating: float = 0,
    max_eta_minutes: int | None = None,
):
    return shop.search_restaurants(
        query=query,
        cuisine=cuisine,
        veg=veg,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
    )


app.get("/api/restaurants/{restaurant_id}/menu")(shop.get_menu)
app.get("/api/cart")(shop.view_cart)


class Edit(s.Strict):
    dish_id: str
    quantity: int = 1
    operation: str = "add"
    replace_dish_id: str | None = None
    expected_version: int | None = None
    constraints: shop.Limits | None = None
    idempotency_key: str | None = None


@app.post("/api/cart/items")
def edit(body: Edit):
    s.require(
        body.operation in {"add", "swap", "replace_cart", "set", "remove"},
        "Invalid operation",
    )
    return shop.add_to_cart(**{k: getattr(body, k) for k in type(body).model_fields})


app.post("/api/orders/preview")(shop.preview_order)


class Place(s.Strict):
    confirmation_id: str
    challenge_id: str | None = None
    idempotency_key: str | None = None


@app.post("/api/orders")
def place(body: Place):
    return shop.place_order(**body.model_dump())


app.get("/api/orders/{order_id}")(shop.track_order)
app.post("/api/orders/{order_id}/cancel")(shop.cancel_order)

app.mount("/static", StaticFiles(directory=s.ROOT / "web"), name="static")


@app.get("/")
def home():
    return FileResponse(s.ROOT / "web/index.html")


app.mount("/", transport)
