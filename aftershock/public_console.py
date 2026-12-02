"""Serve the original console with a fresh, bounded synthetic store per visitor."""

from asyncio import Lock
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp

from .server import FIXTURES, VERIFIED, WEB, create_app


COOKIE = 'aftershock_console'
IDLE_SECONDS = 3600
MAX_SESSIONS = 32
MAX_WRITES = 128
MAX_BODY = 4096


async def index(request):
    return FileResponse(WEB / 'index.html', headers={
        'Cache-Control': 'no-cache',
        'Content-Security-Policy': "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    })


async def transcript(request):
    case = request.path_params['case']
    if case not in VERIFIED:
        return JSONResponse({'detail': 'Unknown synthetic transcript.'}, status_code=404)
    return FileResponse(FIXTURES / f'{case}.png', media_type='image/png')


@dataclass
class Session:
    folder: TemporaryDirectory
    app: ASGIApp
    touched: float
    active_requests: int = 0
    writes: int = 0


class PublicConsole:
    def __init__(self, root, host):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.origin = f'https://{host}'
        self.sessions = {}
        self.lock = Lock()
        self.static = Starlette(routes=[
            Route('/', index),
            Route('/transcripts/{case}.png', transcript),
            Mount('/assets', StaticFiles(directory=WEB)),
        ])

    def new_session(self, now):
        folder = TemporaryDirectory(dir=self.root, prefix='visitor-')
        try:
            app = create_app(Path(folder.name) / 'console.sqlite3', public_host=self.host)
        except Exception:
            folder.cleanup()
            raise
        return Session(folder, app, now)

    async def __call__(self, scope, receive, send):
        route = scope['path'].removeprefix(scope.get('root_path', ''))
        if not route.startswith('/api/'):
            await self.static(scope, receive, send)
            return

        async def reject(message, status):
            await JSONResponse({'detail': message}, status_code=status)(scope, receive, send)

        request = Request(scope, receive)
        write = request.method == 'POST'
        if write and request.headers.get('origin') != self.origin:
            await reject('Cross-origin actions are disabled.', 403)
            return
        if write and request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
            await reject('Supply a JSON request.', 415)
            return
        if write:
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY:
                    await reject('The request exceeds the demo size limit.', 413)
                    return
                body.extend(chunk)

            async def buffered_receive():
                return {'type': 'http.request', 'body': bytes(body), 'more_body': False}

        async with self.lock:
            now = monotonic()
            for key, visitor in list(self.sessions.items()):
                if not visitor.active_requests and now - visitor.touched > IDLE_SECONDS:
                    visitor.folder.cleanup()
                    del self.sessions[key]
            visitor = self.sessions.get(request.cookies.get(COOKIE))
            cookie = None
            if visitor is None:
                if request.method != 'GET' or route != '/api/state':
                    await reject('This demo session ended. Reload the page to start again.', 409)
                    return
                if len(self.sessions) >= MAX_SESSIONS:
                    await reject('The demo is full. Try again later.', 503)
                    return
                identifier = uuid4().hex
                visitor = self.sessions[identifier] = await run_in_threadpool(self.new_session, now)
                response = Response()
                response.set_cookie(COOKIE, identifier, secure=True, httponly=True, samesite='strict', path='/console/')
                cookie = response.headers['set-cookie']
            if write and visitor.writes >= MAX_WRITES:
                await reject('This session reached its operation limit.', 429)
                return
            if write:
                visitor.writes += 1
            visitor.active_requests += 1
            visitor.touched = now

        async def send_session(message):
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(scope=message)
                headers['Cache-Control'] = 'no-store'
                if cookie:
                    headers.append('Set-Cookie', cookie)
            await send(message)

        try:
            await visitor.app(scope, buffered_receive if write else receive, send_session)
        finally:
            async with self.lock:
                visitor.active_requests -= 1
                visitor.touched = monotonic()


def create_public_console(root, host):
    return TrustedHostMiddleware(PublicConsole(root, host), allowed_hosts=[host])
