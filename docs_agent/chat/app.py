"""The chat as a web service: the page, the widget for other websites, and the answers.

The widget shows the page in an iframe. So the browser itself enforces the list of allowed
websites, and the styles of the chat and of the website cannot touch each other.
"""

import hashlib
import hmac
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import anthropic
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, BeforeValidator, StringConstraints
from starlette.exceptions import HTTPException

from docs_agent.chat.guard import FORM_BYTES, SMALL_BYTES, Guard
from docs_agent.chat.library import Busy, Library
from docs_agent.chat.limits import Limits
from docs_agent.chat.manage import TOKEN_VARIABLE, has_bearer, manage_routes
from docs_agent.chat.proof import new_challenge, solved_challenge
from docs_agent.chat.settings import load_chat_settings
from docs_agent.chat.store import Store
from docs_agent.config import CONFIG_NAME, STATE_FOLDER

STATIC = Path(__file__).with_name("static")
REFRESH_VARIABLE = "CRON_SECRET"
SHORTEST_SECRET = 16
CHAT_BYTES = 256_000
MAX_QUESTION = 500
MAX_ANSWER = 4000
MAX_TURNS = 4
REQUEST_SECONDS = 25
MAX_RETRIES = 1

log = logging.getLogger("uvicorn.error")

Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUESTION)
]


class Turn(BaseModel):
    question: Question
    answer: Annotated[str, StringConstraints(min_length=1, max_length=10 * MAX_ANSWER)]


def latest_turns(turns):
    return turns[-MAX_TURNS:] if isinstance(turns, list) else turns


class ChatRequest(BaseModel):
    question: Question
    history: Annotated[list[Turn], BeforeValidator(latest_turns)] = []
    visitor: Annotated[str, StringConstraints(max_length=64)] | None = None
    altcha: Annotated[str, StringConstraints(max_length=4000)] = ""


def reply(status: int, content: dict) -> JSONResponse:
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


def create_app(config_file: Path | str = CONFIG_NAME, client=None) -> FastAPI:
    config_file = Path(config_file)
    client = client or anthropic.Anthropic(timeout=REQUEST_SECONDS, max_retries=MAX_RETRIES)
    folder = config_file.resolve().parent
    database = os.environ.get("DATABASE_URL", "")
    if database and not database.startswith(("postgres://", "postgresql://")):
        raise SystemExit("DATABASE_URL must be the address of a Postgres database")
    store = Store(database, folder / STATE_FOLDER) if database else None
    library = Library(config_file, client, store)
    settings = load_chat_settings(library.config.chat)
    secret = os.environ.get("ANTHROPIC_API_KEY") or secrets.token_hex()

    def key(purpose: str) -> bytes:
        return hmac.new(secret.encode(), purpose.encode(), hashlib.sha256).digest()

    limits = Limits(
        database or str(folder / settings.database),
        key("visitor codes"),
        settings.visitor_questions,
        settings.day_questions,
    )
    public = json.dumps(settings.public(), ensure_ascii=False).replace("<", "\\u003c")
    page = (STATIC / "chat.html").read_text(encoding="utf-8").replace("{settings}", public)
    widget = (STATIC / "widget.js").read_text(encoding="utf-8").replace("{settings}", public)
    allowed_sites = " ".join(("'self'", *settings.sites))
    policy = "; ".join(
        (
            "default-src 'none'",
            "script-src 'self'",
            "style-src 'self'",
            "img-src 'self' data:",
            "connect-src 'self'",
            "worker-src 'self'",
            "base-uri 'none'",
            "form-action 'none'",
            f"frame-ancestors {allowed_sites}",
        )
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        library.watch()
        yield
        library.close()

    token = os.environ.get(TOKEN_VARIABLE)

    def most_bytes(request: Request) -> int:
        path = request.scope["path"]
        if path == "/ask":
            return CHAT_BYTES
        if token and path.startswith("/manage"):
            if not has_bearer(request, token):
                raise HTTPException(401, "token")
            if path == "/manage/files":
                return library.config.uploads.max_file_bytes + FORM_BYTES
        return SMALL_BYTES

    app = FastAPI(openapi_url=None, lifespan=lifespan)
    app.add_middleware(Guard, check=most_bytes)
    app.state.library = library
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        return reply(400, {"error": "invalid"})

    @app.exception_handler(HTTPException)
    def refused(request: Request, error: HTTPException) -> JSONResponse:
        return reply(error.status_code, {"error": error.detail})

    if token:
        app.include_router(manage_routes(library, limits, settings, token))

    refresh_secret = os.environ.get(REFRESH_VARIABLE)
    if refresh_secret:
        if len(refresh_secret) < SHORTEST_SECRET:
            raise SystemExit(f"{REFRESH_VARIABLE} needs at least {SHORTEST_SECRET} characters")

        @app.get("/refresh")
        def refresh(request: Request) -> JSONResponse:
            if not has_bearer(request, refresh_secret):
                return reply(401, {"error": "secret"})
            try:
                library.start_refresh(wait=True)
            except Busy:
                return reply(409, {"error": "busy"})
            if library.problem:
                return reply(502, {"error": library.problem})
            return reply(200, {"documents": len(library.documents)})

    @app.get("/")
    def chat_page() -> HTMLResponse:
        headers = {
            "Content-Security-Policy": policy,
            "Cache-Control": "no-cache",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        }
        return HTMLResponse(page, headers=headers)

    @app.get("/widget.js")
    def widget_script() -> Response:
        headers = {
            "Cache-Control": "public, max-age=300",
            "Cross-Origin-Resource-Policy": "cross-origin",
        }
        return Response(widget, media_type="text/javascript", headers=headers)

    @app.get("/challenge")
    def challenge() -> JSONResponse:
        return reply(200, new_challenge(key("altcha")))

    @app.post("/ask")
    def ask(body: ChatRequest, request: Request) -> JSONResponse:
        if request.headers.get("sec-fetch-site") != "same-origin":
            return reply(403, {"error": "origin"})
        solved = solved_challenge(body.altcha, key("altcha"))
        if not solved:
            return reply(403, {"error": "altcha"})
        library.sync()
        agent, links = library.agent, library.links
        if agent is None:
            log.error("No answer: there are no documents yet")
            return reply(502, {"error": "unavailable"})
        history = [
            {"question": turn.question, "answer": turn.answer[:MAX_ANSWER]} for turn in body.history
        ]
        ip = visitor_ip(request, settings.visitor_ip_header)
        try:
            refusal = limits.count(ip, body.visitor, solved)
            if refusal:
                return reply(429 if refusal == "limit" else 403, {"error": refusal})
            result = agent.answer(body.question, history)
        except Exception as error:
            log.error("No answer: %r", error)
            return reply(502, {"error": "unavailable"})
        log.info("Answered in %.1f s: %s", result.trace.seconds, result.trace.requests)
        if not result.answer.strip():
            return reply(502, {"error": "unavailable"})
        sources = [links[name] for name in result.sources if name in links]
        return reply(200, {"answer": result.answer, "sources": sources})

    return app


def visitor_ip(request: Request, header: str) -> str:
    """The last address in the header is the one that the nearest proxy has added itself."""
    if header:
        return request.headers.get(header, "").split(",")[-1].strip()
    return request.client.host if request.client else ""
