"""HTTP API for the web dashboard: Discord login, plus the reads and writes it needs.

SQLite has no row-level security, so the access rules are enforced here:
  * signed in and in the server → can read everything
  * lead or admin → can edit subsystems, projects, assignments and disciplines,
    and request new summaries
  * updates and summaries are written only by the bot
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import time
from urllib.parse import urlencode, urlsplit

import aiohttp
from aiohttp import web

import config as C
import db

log = logging.getLogger("tracker.api")

DISCORD_AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
DISCORD_TOKEN_URL = "https://discord.com/api/oauth2/token"
DISCORD_ME_URL = "https://discord.com/api/users/@me"
SESSION_SECONDS = 7 * 24 * 3600
STATE_COOKIE = "tt_oauth"
_NONCE = re.compile(r"[A-Za-z0-9_-]{16,128}")

run = asyncio.to_thread
routes = web.RouteTableDef()


class ApiError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.body = {"error": message, **extra}


# =====================================================================
# Session tokens: "<payload>.<HMAC of payload>", so no session table is needed
# =====================================================================
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _signature(body: str) -> str:
    return _b64(hmac.new(C.SESSION_SECRET.encode(), body.encode(), hashlib.sha256).digest())


def make_token(discord_id: str, name: str, lifetime: int = SESSION_SECONDS) -> str:
    payload = {"sub": discord_id, "name": name, "exp": int(time.time()) + lifetime}
    body = _b64(json.dumps(payload).encode())
    return f"{body}.{_signature(body)}"


def read_token(token: str) -> dict | None:
    """The token's payload, or None if it is forged, damaged or expired."""
    try:
        body, signature = token.split(".")
        if not hmac.compare_digest(signature.encode(), _signature(body).encode()):
            return None
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except ValueError:
        return None
    return payload if payload["exp"] > time.time() else None


# =====================================================================
# Access checks (looked up on every request, so role changes apply at once)
# =====================================================================
async def require_member(request: web.Request) -> dict:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    session = read_token(token) if scheme == "Bearer" else None
    if not session:
        raise ApiError(401, "Please sign in again.")
    member = await run(db.get_member, session["sub"])
    if not member or not member["in_guild"]:
        raise ApiError(403, "You're not on the team roster.", name=session["name"])
    return member


async def require_lead(request: web.Request) -> dict:
    member = await require_member(request)
    if not (member["is_lead"] or member["is_admin"]):
        raise ApiError(403, "Only leads and admins can do that.")
    return member


# =====================================================================
# Request bodies: only the listed fields are accepted
# =====================================================================
def _text(field, value):
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, f"{field} must be non-empty text.")
    return value.strip()


def _optional_text(field, value):
    if value is not None and not isinstance(value, str):
        raise ApiError(400, f"{field} must be text.")
    return value


def _integer(field, value):
    if type(value) is not int or not -(2**31) <= value < 2**31:
        raise ApiError(400, f"{field} must be a whole number.")
    return value


def _text_list(field, value):
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError(400, f"{field} must be a list of text values.")
    return value


SUBSYSTEM_FIELDS = {"name": _text, "sort_order": _integer}  # discord_role_id belongs to the bot
PROJECT_FIELDS = {
    "subsystem_id": _text, "name": _text, "description": _optional_text,
    "status": _text, "sort_order": _integer,  # the database checks the status value
}
MEMBER_FIELDS = {"disciplines": _text_list}  # lead/admin flags come from Discord roles


async def read_fields(request: web.Request, allowed: dict, required: tuple = ()) -> dict:
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not body:
        raise ApiError(400, "Expected a JSON object.")
    if unknown := body.keys() - allowed.keys():
        raise ApiError(400, f"These fields can't be set: {', '.join(sorted(unknown))}.")
    if missing := set(required) - body.keys():
        raise ApiError(400, f"Missing fields: {', '.join(sorted(missing))}.")
    return {key: allowed[key](key, value) for key, value in body.items()}


def _found(result):
    if not result:
        raise ApiError(404, "That item no longer exists.")
    return result


def _no_content() -> web.Response:
    return web.Response(status=204)


# =====================================================================
# Discord login
# =====================================================================
def _redirect_uri() -> str:
    return f"{C.API_PUBLIC_URL}/auth/callback"


def _redirect(url: str) -> web.Response:
    return web.Response(status=302, headers={"Location": url})


def _to_dashboard(**params) -> web.Response:
    # The fragment (after #) is never sent to a server, so the token stays out of logs.
    response = _redirect(f"{C.DASHBOARD_URL}#{urlencode(params)}")
    response.del_cookie(STATE_COOKIE)
    return response


async def _discord_user(code: str) -> dict:
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout, raise_for_status=True) as http:
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": _redirect_uri()}
        credentials = f"{C.DISCORD_CLIENT_ID}:{C.DISCORD_CLIENT_SECRET}".encode()
        basic = {"Authorization": f"Basic {base64.b64encode(credentials).decode()}"}
        async with http.post(DISCORD_TOKEN_URL, data=form, headers=basic) as response:
            access_token = (await response.json())["access_token"]
        headers = {"Authorization": f"Bearer {access_token}"}
        async with http.get(DISCORD_ME_URL, headers=headers) as response:
            return await response.json()


@routes.get("/auth/login")
async def login(request: web.Request):
    # The dashboard's nonce comes back with the token, so it only accepts logins it started.
    nonce = request.query.get("nonce", "")
    if not _NONCE.fullmatch(nonce):
        raise ApiError(400, "Start sign-in from the dashboard.")
    state = secrets.token_urlsafe(32)
    query = urlencode({
        "client_id": C.DISCORD_CLIENT_ID, "response_type": "code",
        "redirect_uri": _redirect_uri(), "scope": "identify", "state": state,
    })
    response = _redirect(f"{DISCORD_AUTHORIZE_URL}?{query}")
    response.set_cookie(
        STATE_COOKIE, f"{state}.{nonce}", max_age=600, httponly=True, samesite="Lax",
        secure=C.API_PUBLIC_URL.startswith("https://"),
    )
    return response


@routes.get("/auth/callback")
async def callback(request: web.Request):
    state, _, nonce = request.cookies.get(STATE_COOKIE, "").partition(".")
    if not state or not hmac.compare_digest(state.encode(), request.query.get("state", "").encode()):
        return _to_dashboard(error="Sign-in expired. Please try again.")
    code = request.query.get("code")
    if not code:
        return _to_dashboard(error="Discord sign-in was cancelled.")
    try:
        user = await _discord_user(code)
        token = make_token(user["id"], user.get("global_name") or user["username"])
    except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError):
        log.exception("Discord sign-in failed")
        return _to_dashboard(error="Couldn't sign in with Discord. Please try again.")
    return _to_dashboard(token=token, nonce=nonce)


# =====================================================================
# Reads (any team member)
# =====================================================================
@routes.get("/api/me")
async def me(request: web.Request):
    return web.json_response(await require_member(request))


@routes.get("/api/data")
async def dashboard_data(request: web.Request):
    await require_member(request)
    queries = {
        "subsystems": db.subsystems, "projects": db.projects, "members": db.members,
        "subsystem_members": db.subsystem_members, "project_members": db.project_members,
        "cycles": db.recent_cycles,
    }
    results = await asyncio.gather(*(run(query) for query in queries.values()))
    return web.json_response(dict(zip(queries, results)))


@routes.get("/api/cycles/{cycle_id}")
async def cycle_data(request: web.Request):
    await require_member(request)
    cycle_id = request.match_info["cycle_id"]
    updates, summaries, assignments = await asyncio.gather(
        run(db.updates_for_cycle, cycle_id), run(db.summaries_for_cycle, cycle_id), run(db.assignments))
    return web.json_response({"updates": updates, "summaries": summaries, "assignments": assignments})


# =====================================================================
# Writes (leads and admins)
# =====================================================================
@routes.post("/api/subsystems")
async def create_subsystem(request: web.Request):
    await require_lead(request)
    fields = await read_fields(request, SUBSYSTEM_FIELDS, required=("name",))
    return web.json_response(await run(db.create_subsystem, fields), status=201)


@routes.patch("/api/subsystems/{id}")
async def update_subsystem(request: web.Request):
    await require_lead(request)
    fields = await read_fields(request, SUBSYSTEM_FIELDS)
    return web.json_response(_found(await run(db.update_subsystem, request.match_info["id"], fields)))


@routes.delete("/api/subsystems/{id}")
async def delete_subsystem(request: web.Request):
    await require_lead(request)
    _found(await run(db.delete_subsystem, request.match_info["id"]))
    return _no_content()


@routes.post("/api/projects")
async def create_project(request: web.Request):
    await require_lead(request)
    fields = await read_fields(request, PROJECT_FIELDS, required=("subsystem_id", "name"))
    return web.json_response(await run(db.create_project, fields), status=201)


@routes.patch("/api/projects/{id}")
async def update_project(request: web.Request):
    await require_lead(request)
    fields = await read_fields(request, PROJECT_FIELDS)
    return web.json_response(_found(await run(db.update_project, request.match_info["id"], fields)))


@routes.delete("/api/projects/{id}")
async def delete_project(request: web.Request):
    await require_lead(request)
    _found(await run(db.delete_project, request.match_info["id"]))
    return _no_content()


@routes.put("/api/subsystems/{id}/members/{member_id}")
async def add_subsystem_member(request: web.Request):
    await require_lead(request)
    await run(db.add_subsystem_members, request.match_info["id"], [request.match_info["member_id"]])
    return _no_content()


@routes.delete("/api/subsystems/{id}/members/{member_id}")
async def remove_subsystem_member(request: web.Request):
    await require_lead(request)
    await run(db.remove_subsystem_member, request.match_info["id"], request.match_info["member_id"])
    return _no_content()


@routes.put("/api/projects/{id}/members/{member_id}")
async def add_project_member(request: web.Request):
    await require_lead(request)
    await run(db.add_project_member, request.match_info["id"], request.match_info["member_id"])
    return _no_content()


@routes.delete("/api/projects/{id}/members/{member_id}")
async def remove_project_member(request: web.Request):
    await require_lead(request)
    await run(db.remove_project_member, request.match_info["id"], request.match_info["member_id"])
    return _no_content()


@routes.patch("/api/members/{member_id}")
async def update_member(request: web.Request):
    await require_lead(request)
    fields = await read_fields(request, MEMBER_FIELDS, required=("disciplines",))
    member_id = request.match_info["member_id"]
    _found(await run(db.get_member, member_id))
    await run(db.set_disciplines, member_id, fields["disciplines"])
    return _no_content()


@routes.post("/api/cycles/{cycle_id}/request-summary")
async def request_summary(request: web.Request):
    await require_lead(request)
    cycle_id = request.match_info["cycle_id"]
    _found(await run(db.update_cycle, cycle_id, {"summary_requested": True}))
    return _no_content()


# =====================================================================
# Server
# =====================================================================
def _origin(url: str) -> str:
    """The Origin header a browser sends for pages at `url`."""
    parts = urlsplit(url)
    default_port = {"http": ":80", "https": ":443"}.get(parts.scheme, "")
    return f"{parts.scheme}://{parts.netloc.lower().removesuffix(default_port)}"


def _integrity_error(exc: sqlite3.IntegrityError) -> web.Response:
    text = str(exc)
    if "UNIQUE" in text:
        return web.json_response({"error": "That name is already in use."}, status=409)
    if "FOREIGN KEY" in text:
        return web.json_response({"error": "That item or member no longer exists."}, status=400)
    return web.json_response({"error": "That value isn't allowed."}, status=400)


@web.middleware
async def _middleware(request: web.Request, handler):
    allowed = _origin(C.DASHBOARD_URL)
    from_dashboard = request.headers.get("Origin") == allowed
    if request.method == "OPTIONS":  # CORS preflight
        response = _no_content()
    else:
        try:
            # Browsers always send Origin on changes and pages can't fake it. Other programs
            # can, so this is only an extra filter: the lead check on each route is what
            # actually protects the data.
            if request.method not in ("GET", "HEAD") and not from_dashboard:
                raise ApiError(403, "Changes can only be made from the dashboard.")
            response = await handler(request)
        except ApiError as exc:
            response = web.json_response(exc.body, status=exc.status)
        except sqlite3.IntegrityError as exc:
            response = _integrity_error(exc)
        except web.HTTPException as exc:  # unknown route, wrong method, body too large
            response = web.json_response({"error": exc.reason}, status=exc.status)
        except Exception:
            log.exception("%s %s failed", request.method, request.path)
            response = web.json_response({"error": "Something went wrong on the server."}, status=500)

    response.headers["Cache-Control"] = "no-store"
    # Browsers on any other site are not allowed to read responses from this API.
    if from_dashboard:
        response.headers.update({
            "Access-Control-Allow-Origin": allowed,
            "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE",
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
            "Access-Control-Max-Age": "600",
            "Vary": "Origin",
        })
    return response


def create_app() -> web.Application:
    app = web.Application(middlewares=[_middleware])
    app.add_routes(routes)
    return app


async def start() -> web.AppRunner:
    """Serve the API on the current event loop. Call .cleanup() on the result to stop."""
    runner = web.AppRunner(create_app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, C.API_HOST, C.API_PORT).start()
    log.info("Dashboard API listening on %s:%s", C.API_HOST, C.API_PORT)
    return runner
