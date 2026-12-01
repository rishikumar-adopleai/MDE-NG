from starlette.datastructures import Headers
from starlette.formparsers import MultiPartException
from starlette.types import Message, Receive

from app.security.errors import SecurityRejection


def declared_length(headers: Headers, limit: int) -> int | None:
    lengths = headers.getlist("content-length")
    transfer = headers.getlist("transfer-encoding")
    if transfer and (lengths or len(transfer) != 1 or transfer[0].lower() != "chunked"):
        raise malformed_length()
    if not lengths:
        return None
    value = lengths[0]
    if len(lengths) != 1 or not value.isascii() or not value.isdecimal():
        raise malformed_length()
    significant = value.lstrip("0") or "0"
    if len(significant) > len(str(limit)):
        raise too_large()
    size = int(significant)
    if size > limit:
        raise too_large()
    return size


def malformed_length() -> SecurityRejection:
    return SecurityRejection(400, "invalid_body_framing", "Invalid request body length.")


def too_large() -> SecurityRejection:
    return SecurityRejection(413, "body_limit_exceeded", "The request is too large.")


class BodyStreamStopped(MultiPartException):
    """Also triggers temporary-file cleanup in older supported Starlette versions."""


class BoundedBody:
    def __init__(self, receive: Receive, limit: int, declared: int | None):
        self.receive = receive
        self.limit = limit
        self.declared = declared
        self.received = 0
        self.rejection: SecurityRejection | None = None
        self.disconnected = False
        self.finished = False

    async def __call__(self) -> Message:
        message = await self.receive()
        if self.finished:
            return message
        if message["type"] == "http.disconnect":
            self.disconnected = True
            raise BodyStreamStopped("Client disconnected.")
        if message["type"] == "http.request":
            self.received += len(message.get("body", b""))
            if self.received > self.limit:
                self.rejection = too_large()
            elif self.declared is not None and (
                self.received > self.declared
                or (not message.get("more_body", False) and self.received != self.declared)
            ):
                self.rejection = malformed_length()
            if self.rejection:
                raise BodyStreamStopped(self.rejection.detail)
            self.finished = not message.get("more_body", False)
        return message

    async def discard(self) -> None:
        while (await self()).get("more_body", False):
            pass
