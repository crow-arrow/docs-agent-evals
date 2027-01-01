"""The hub: one panel for several agents.

The browser talks only to the hub, and the hub talks to the agents. So the token of an agent never
reaches the browser, except once, when the hub has made it.
"""

import os
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints
from starlette.exceptions import HTTPException

from docs_agent_hub.agents import FILE_NAME, Agent, AgentError, Agents, call, clean_address
from docs_agent_hub.guard import FORM_BYTES, SMALL_BYTES, Guard
from docs_agent_hub.session import COOKIE, SESSION_SECONDS, Session

STATIC = Path(__file__).with_name("static")
PASSWORD_VARIABLE = "DOCS_AGENT_HUB_PASSWORD"
HEADER_VARIABLE = "DOCS_AGENT_HUB_IP_HEADER"
FIRST_AGENT_VARIABLE = "DOCS_AGENT_HUB_AGENT"
FIRST_CHAT_VARIABLE = "DOCS_AGENT_HUB_CHAT"
TOKEN_VARIABLE = "DOCS_AGENT_TOKEN"
SHORTEST_PASSWORD = 12
SHORTEST_TOKEN = 32
LARGEST_FILE_BYTES = 100_000_000
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

Line = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class Password(BaseModel):
    password: Annotated[str, StringConstraints(max_length=500)]


class NewAgent(BaseModel):
    name: Annotated[Line, StringConstraints(min_length=1, max_length=80)]
    address: Line
    chat: Line = ""
    token: Line = ""


class Address(BaseModel):
    address: Line


def refuse(status: int, reason: str):
    raise HTTPException(status, reason)


def same_origin(request: Request) -> None:
    if request.headers.get("sec-fetch-site") != "same-origin":
        refuse(403, "origin")


def create_app(folder: Path | str = ".") -> FastAPI:
    password = os.environ.get(PASSWORD_VARIABLE, "")
    if len(password) < SHORTEST_PASSWORD:
        raise SystemExit(f"Set {PASSWORD_VARIABLE} to at least {SHORTEST_PASSWORD} characters")
    agents = Agents(os.environ.get("DATABASE_URL") or str(Path(folder) / FILE_NAME))
    _add_first_agent(agents)
    session = Session(password, agents.key())
    ip_header = os.environ.get(HEADER_VARIABLE, "")

    def visitor_ip(request: Request) -> str:
        if ip_header:
            return request.headers.get(ip_header, "").split(",")[-1].strip()
        return request.client.host if request.client else ""

    def signed_in(request: Request) -> None:
        if not session.is_valid(request.cookies.get(COOKIE, "")):
            refuse(401, "signed_out")

    def agent_of(agent_id: str) -> Agent:
        return agents.find(agent_id) or refuse(404, "not_found")

    def most_bytes(request: Request) -> int:
        path = request.scope["path"]
        if path.startswith("/api/") and path != "/api/login":
            same_origin(request)
            signed_in(request)
            if path.endswith("/files"):
                return LARGEST_FILE_BYTES + FORM_BYTES
        return SMALL_BYTES

    app = FastAPI(openapi_url=None)
    app.add_middleware(Guard, check=most_bytes)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    own_page = [Depends(same_origin)]
    routes = APIRouter(prefix="/api", dependencies=[*own_page, Depends(signed_in)])
    KnownAgent = Annotated[Agent, Depends(agent_of)]

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"error": "invalid"}, 400)

    @app.exception_handler(HTTPException)
    def refused(request: Request, error: HTTPException) -> JSONResponse:
        return JSONResponse({"error": error.detail}, error.status_code)

    @app.exception_handler(AgentError)
    def agent_failed(request: Request, error: AgentError) -> JSONResponse:
        return JSONResponse({"error": error.reason}, error.status)

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(STATIC / "hub.html", headers=HEADERS)

    @app.post("/api/login", dependencies=own_page)
    def login(body: Password, request: Request) -> JSONResponse:
        ip = visitor_ip(request)
        if session.is_blocked(ip):
            refuse(429, "blocked")
        if not session.is_right(ip, body.password):
            refuse(403, "password")
        response = JSONResponse({})
        response.set_cookie(
            COOKIE,
            session.new_cookie(),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=request.url.hostname not in ("localhost", "127.0.0.1"),
        )
        return response

    @routes.post("/logout")
    def logout() -> JSONResponse:
        response = JSONResponse({})
        response.delete_cookie(COOKIE)
        return response

    @routes.get("/agents")
    def list_agents() -> dict:
        return {"agents": [agent.public() for agent in agents.all()]}

    @routes.post("/agents")
    def add_agent(body: NewAgent) -> dict:
        try:
            address = clean_address(body.address)
            chat = clean_address(body.chat) if body.chat else address
        except ValueError:
            refuse(400, "agent_address")
        if any(agent.address == address for agent in agents.all()):
            refuse(409, "known")
        if body.token and len(body.token) < SHORTEST_TOKEN:
            refuse(400, "short_token")
        token = body.token or secrets.token_hex()
        agent = agents.save(body.name, address, chat, token)
        return agent.public() | ({} if body.token else {"token": token})

    @routes.delete("/agents/{agent_id}")
    def remove_agent(agent: KnownAgent) -> dict:
        agents.remove(agent.id)
        return {}

    @routes.get("/agents/{agent_id}/state")
    def state(agent: KnownAgent) -> dict:
        return call(agent, "GET", "state")

    @routes.post("/agents/{agent_id}/files")
    def add_file(agent: KnownAgent, file: UploadFile) -> dict:
        return call(agent, "POST", "files", files={"file": (file.filename or "", file.file.read())})

    @routes.delete("/agents/{agent_id}/files")
    def remove_file(agent: KnownAgent, name: str) -> dict:
        return call(agent, "DELETE", "files", params={"name": name})

    @routes.put("/agents/{agent_id}/website")
    def set_website(agent: KnownAgent, body: Address) -> dict:
        return call(agent, "PUT", "website", json={"address": body.address})

    @routes.post("/agents/{agent_id}/refresh")
    def refresh(agent: KnownAgent) -> dict:
        return call(agent, "POST", "refresh")

    app.include_router(routes)
    return app


def _add_first_agent(agents: Agents) -> None:
    """An agent that is started together with the hub is in the list from the beginning."""
    address = os.environ.get(FIRST_AGENT_VARIABLE)
    if not address:
        return
    token = os.environ.get(TOKEN_VARIABLE, "")
    if len(token) < SHORTEST_TOKEN:
        raise SystemExit(f"Set {TOKEN_VARIABLE} to at least {SHORTEST_TOKEN} characters")
    try:
        address = clean_address(address)
        chat = clean_address(os.environ.get(FIRST_CHAT_VARIABLE) or address)
    except ValueError as error:
        raise SystemExit(f"{error} must look like https://chat.example.com") from None
    agents.save("Agent", address, chat, token)
