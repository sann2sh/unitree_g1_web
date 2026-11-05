import asyncio
import logging
import os
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse

from core.config import NETWORK_INTERFACE, SERVER_PORT, SSL_CERTFILE, SSL_KEYFILE
from core.state import robot
from auth import purge_expired_sessions, purge_stale_login_attempts, credentials_configured, is_authenticated

from routers import auth, system, commands, websocket, terminal, video, ai

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("main")

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialise SDK on startup, issue safe stand on shutdown."""
    loop = asyncio.get_event_loop()
    log.info("Starting RobotManager on interface: %s", NETWORK_INTERFACE)
    await robot.initialize(loop)
    log.info("Interface default state: LOCKED")

    async def _session_gc():
        while True:
            await asyncio.sleep(600)
            n = purge_expired_sessions()
            if n:
                log.info("Session GC: purged %d expired session(s).", n)
            purge_stale_login_attempts()

    asyncio.create_task(_session_gc())

    if not credentials_configured():
        log.warning(
            "auth_config.json not found or empty! "
            "Run 'python3 set_password.py' to configure login credentials."
        )

    yield
    log.info("Application shutting down – issuing safe stand.")
    await robot.shutdown()


app = FastAPI(title="G1 Web Control Interface", lifespan=lifespan)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")

class SecurityHeadersMiddleware:
    """Raw ASGI middleware — adds security headers to HTTP responses only."""

    _CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: blob:; "
        "media-src 'self' blob:; "
        "connect-src 'self' ws: wss:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    _HEADERS = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    ]

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(self._HEADERS)
                headers.append((b"content-security-policy", self._CSP.encode()))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class AuthMiddleware:
    """Raw ASGI middleware — does not wrap WebSocket connections."""
    _PUBLIC = ("/login", "/auth/", "/static/", "/favicon", "/api/video/trigger", "/api/script/start", "/api/script/command", "/api/script/terminate")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http":
            path = scope.get("path", "")
            if any(path == p or path.startswith(p) for p in self._PUBLIC):
                await self.app(scope, receive, send)
                return
            request = Request(scope, receive)
            if not is_authenticated(request):
                login_url = f"/login?next={path}"
                response = RedirectResponse(login_url, status_code=302)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

app.add_middleware(AuthMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

app.include_router(auth.router)
app.include_router(system.router)
app.include_router(commands.router)
app.include_router(websocket.router)
app.include_router(terminal.router)
app.include_router(video.router)
app.include_router(ai.router)

if __name__ == "__main__":
    ssl_kwargs = {}
    if SSL_CERTFILE and SSL_KEYFILE:
        ssl_kwargs = {"ssl_certfile": SSL_CERTFILE, "ssl_keyfile": SSL_KEYFILE}
        log.info("Starting with TLS on port %d (cert: %s)", SERVER_PORT, SSL_CERTFILE)
    else:
        log.warning("Starting WITHOUT TLS on port %d.", SERVER_PORT)

    uvicorn.run("main:app", host="0.0.0.0", port=SERVER_PORT, reload=False, log_level="info", **ssl_kwargs)
