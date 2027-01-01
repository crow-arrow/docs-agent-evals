"""Stops a request before its body is read: no access, or too many bytes."""

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

SMALL_BYTES = 64_000
FORM_BYTES = 64_000


class Guard:
    """The function check gets each request without its body. It returns the most bytes that the
    body may have, or raises HTTPException."""

    def __init__(self, app, check):
        self.app = app
        self.check = check

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        try:
            most = self.check(request)
            if int(request.headers.get("content-length", 0)) > most:
                raise HTTPException(413, "size")
        except HTTPException as error:
            refusal = JSONResponse({"error": error.detail}, error.status_code)
            await refusal(scope, receive, send)
            return
        received = 0

        async def counted():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > most:
                raise HTTPException(413, "size")
            return message

        await self.app(scope, counted, send)
