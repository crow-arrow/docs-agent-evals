"""What a hub may do with this agent: upload documents, choose the website, start a refresh.

The hub sends the token of the agent with every request. Without a token in the environment, none of
these addresses exist.
"""

import hmac
from contextlib import contextmanager
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from docs_agent.chat.convert import READERS
from docs_agent.chat.library import Busy, Library
from docs_agent.chat.uploads import UploadError, convert, remove_upload, save_upload
from docs_agent.config import check_address

TOKEN_VARIABLE = "DOCS_AGENT_TOKEN"
SHORTEST_TOKEN = 32


class Address(BaseModel):
    address: str = Field(max_length=2000)


def refuse(status: int, reason: str):
    raise HTTPException(status, reason)


def has_bearer(request: Request, secret: str) -> bool:
    sent = request.headers.get("authorization", "")
    return hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode())


@contextmanager
def changing(library: Library):
    """library.change(), with the answer that the hub understands when it is busy."""
    try:
        with library.change() as config:
            yield config
    except Busy:
        refuse(409, "busy")


def manage_routes(library: Library, limits, settings, token: str) -> APIRouter:
    if len(token) < SHORTEST_TOKEN:
        raise SystemExit(f"{TOKEN_VARIABLE} needs at least {SHORTEST_TOKEN} characters")

    def from_hub(request: Request) -> None:
        if not has_bearer(request, token):
            refuse(401, "token")

    routes = APIRouter(prefix="/manage", dependencies=[Depends(from_hub)])

    @routes.get("/state")
    def state() -> dict:
        usage = {"asked": limits.asked_today(), "most": settings.day_questions}
        uploads = {"formats": list(READERS), "limits": asdict(library.config.uploads)}
        return library.state() | {"usage": usage} | uploads

    @routes.post("/files")
    def add_file(file: UploadFile) -> dict:
        name = file.filename or ""
        try:
            text = convert(name, file.file.read(), library.config.uploads)
        except UploadError as error:
            refuse(400, str(error))
        with changing(library) as config:
            return {"name": save_upload(config, name, text)}

    @routes.delete("/files")
    def remove_file(name: str) -> dict:
        with changing(library) as config:
            if not remove_upload(config, name):
                refuse(404, "not_found")
        return {}

    @routes.put("/website")
    def set_website(body: Address) -> dict:
        address = body.address.strip()
        try:
            library.set_website(check_address(address) if address else "")
        except ValueError:
            refuse(400, "address")
        except Busy:
            refuse(409, "busy")
        return {}

    @routes.post("/refresh")
    def refresh() -> dict:
        try:
            library.start_refresh()
        except Busy:
            refuse(409, "busy")
        return {}

    return routes
