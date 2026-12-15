"""Same-origin browser sessions, separate bearer clients and safe errors."""

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque

from starlette._utils import get_route_path
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from .models import ErrorResponse, Problem

COOKIE = "eta_session"


def redact_message(text):
    text = str(text)
    # Child workers have the exact active values, including unprefixed keys.
    for key in ("MS_TTS_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
        if secret := os.getenv(key):
            text = text.replace(secret, "[redacted]")
    return re.sub(
        r"(?i)https?://\S+|(?:bearer|(?:[\w-]*key|token|password)[\"']?\s*[:=])\s*[\"']?[^\s,]+|sk-[\w-]+|(?:[a-z]:[\\/]|/)[^\s]*",
        "[redacted]",
        text,
    )[:512]


def error_response(exc):
    body = ErrorResponse(
        error=dict(
            code=exc.code,
            message=exc.code.replace("_", " ").capitalize(),
            field=exc.field,
            request_id=secrets.token_hex(12),
            retryable=exc.status in (429, 503),
        )
    )
    return JSONResponse(
        body.model_dump(), status_code=exc.status, headers={"Cache-Control": "no-store"}
    )


def token():
    return secrets.token_urlsafe(32)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def equal(first, second):
    return hmac.compare_digest(first.encode(), second.encode())


class AuthManager:
    def __init__(self, config, db):
        self.config = config
        self.db = db
        self.bootstrap = token()
        self.token_version = config.auth_token
        self.attempts = defaultdict(deque)
        self.lock = threading.Lock()
        db.execute("DELETE FROM sessions")
        names = {"localhost", "127.0.0.1", "[::1]"}
        if config.host not in ("0.0.0.0", "::"):
            names.add(f"[{config.host}]" if ":" in config.host else config.host.lower())
        self.hosts = (
            names
            | {f"{name}:{config.port}" for name in names}
            | set(config.allowed_hosts)
        )
        self.origins = {
            f"{scheme}://{host}" for scheme in ("http", "https") for host in self.hosts
        } | set(config.allowed_origins)

    def status(self, authenticated, csrf):
        return dict(
            auth_required=bool(self.config.auth_token),
            authenticated=authenticated,
            csrf_token=csrf,
        )

    def login(self, request, response, value):
        client = request.client.host if request.client else ""
        with self.lock:
            attempts = self.attempts[client]
            while attempts and attempts[0] < time.monotonic() - 60:
                attempts.popleft()
            if len(attempts) >= 8:
                raise Problem(429, "login_throttled")
            attempts.append(time.monotonic())
        if not self.config.auth_token or not equal(value, self.config.auth_token):
            raise Problem(401, "invalid_token")
        self.logout(request, response)
        sid, csrf = token(), token()
        self.db.execute(
            "INSERT INTO sessions VALUES(?,?,?)",
            (digest(sid), csrf, time.time() + self.config.session_seconds),
        )
        response.set_cookie(
            COOKIE,
            sid,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            max_age=self.config.session_seconds,
        )
        return self.status(True, csrf)

    def logout(self, request, response):
        if sid := request.cookies.get(COOKIE):
            self.db.execute("DELETE FROM sessions WHERE id=?", (digest(sid),))
            response.delete_cookie(
                COOKIE,
                httponly=True,
                samesite="strict",
                secure=request.url.scheme == "https",
            )
        return self.status(not self.config.auth_token, self.bootstrap)

    def session(self, sid):
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT csrf FROM sessions WHERE id=? AND expires>?",
                (digest(sid), time.time()),
            ).fetchone()
            return row[0] if row else None

    def authorize(self, request):
        headers = request.headers
        if (
            len(headers.getlist("host")) != 1
            or headers["host"].lower() not in self.hosts
        ):
            raise Problem(400, "invalid_host")
        path = get_route_path(request.scope)
        unsafe = request.method not in ("GET", "HEAD", "OPTIONS")
        required = self.config.auth_token
        if required != self.token_version:
            with self.lock:
                if required != self.token_version:
                    self.db.execute("DELETE FROM sessions")
                    self.bootstrap = token()
                    self.token_version = required
        sid = request.cookies.get(COOKIE)
        bearer = headers.get("authorization")
        if bearer is not None and (
            not required
            or len(headers.getlist("authorization")) != 1
            or not equal(bearer, "Bearer " + required)
        ):
            raise Problem(401, "invalid_bearer")
        csrf = self.session(sid) if sid else None
        if bearer and sid and not csrf:
            raise Problem(401, "conflicting_credentials")
        authenticated = bool(bearer or csrf or not required)
        request.state.auth = self.status(authenticated, csrf or self.bootstrap)
        if (
            path.startswith("/api/")
            and path not in ("/api/health", "/api/auth/status", "/api/auth/login")
            and not authenticated
        ):
            raise Problem(401, "authentication_required")
        if path.startswith("/api/"):
            allowed = set()
            if request.method == "GET" and path == "/api/books":
                allowed = {"limit", "offset"}
            elif request.method == "GET" and re.fullmatch(
                r"/api/jobs/[^/]+/logs", path
            ):
                allowed = {"download"}
            elif path == "/api/jobs":
                allowed = (
                    {"status", "limit", "offset"} if request.method == "GET" else set()
                )
            elif re.fullmatch(r"/api/jobs/[^/]+/events", path):
                allowed = {"after_seq"}
            elif "/artifacts/" in path:
                allowed = {"download"}
            elif request.method == "DELETE" and re.fullmatch(r"/api/jobs/[^/]+", path):
                allowed = {"delete_files"}
            elif path.startswith("/api/providers/"):
                allowed = {
                    "endpoint_id",
                    "voice_name",
                    "quality",
                    "deployment",
                    "language",
                }
            query = request.query_params
            if set(query) - allowed or len(query.multi_items()) != len(query):
                raise Problem(422, "invalid_query")
        if unsafe and not (bearer and not sid and "origin" not in headers):
            if (
                len(headers.getlist("origin")) != 1
                or headers["origin"].lower() not in self.origins
                or not equal(headers.get("x-eta-csrf", ""), csrf or self.bootstrap)
            ):
                raise Problem(403, "csrf_failed")


class SecurityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        path = get_route_path(scope)

        async def secured(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.extend(
                    [
                        (
                            b"content-security-policy",
                            b"default-src 'self'; object-src 'none'; frame-ancestors 'none'; img-src 'self' data:; style-src 'self' 'unsafe-inline'",
                        ),
                        (b"x-content-type-options", b"nosniff"),
                        (b"cross-origin-resource-policy", b"same-origin"),
                    ]
                )
                if path.startswith("/api/") and not any(
                    k == b"cache-control" for k, v in headers
                ):
                    headers.append((b"cache-control", b"no-store"))
            await send(message)

        try:
            await run_in_threadpool(request.app.state.auth.authorize, request)
            if request.method in ("POST", "PUT", "PATCH") and path != "/api/books":
                length = 0

                async def bounded():
                    nonlocal length
                    msg = await receive()
                    length += len(msg.get("body", b""))
                    if length > 262144:
                        # FastAPI wraps other receive errors as malformed JSON.
                        raise HTTPException(413)
                    return msg

                return await self.app(scope, bounded, secured)
            await self.app(scope, receive, secured)
        except Problem as exc:
            await error_response(exc)(scope, receive, secured)
