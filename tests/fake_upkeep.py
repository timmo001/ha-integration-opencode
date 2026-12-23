"""A stand-in for Upkeep's side of the requests contract, over real HTTP."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
from typing import Any

from aiohttp import web

CODE = "ABCD-EFGH"


class FakeUpkeep:
    """Take requests, and stream the replies a test sends to them."""

    def __init__(self) -> None:
        """Initialize the server's state."""
        self.url = ""
        self.token = "light-token"  # noqa: S105
        # The status requests answer with, when not a stored message
        self.refuse_with: int | None = None
        self.messages: list[dict[str, Any]] = []
        self.pairings: list[dict[str, Any]] = []
        # What each stream asked to catch up from
        self.streams: list[str | None] = []
        self._listeners: list[asyncio.Queue[dict[str, Any] | None]] = []
        self._changed = asyncio.Condition()
        self.app = web.Application()
        self.app.router.add_post("/api/pairing/complete", self._pair)
        self.app.router.add_post("/api/requests", self._request)
        self.app.router.add_get("/api/requests/events", self._events)

    @property
    def requests(self) -> list[dict[str, Any]]:
        """Return the requests taken so far."""
        return [message for message in self.messages if message["from"] == "person"]

    async def wait_for_request(self, text: str) -> dict[str, Any]:
        """Return a request once it's been taken."""
        async with self._changed:
            await self._changed.wait_for(
                lambda: any(request["text"] == text for request in self.requests)
            )
        return next(request for request in self.requests if request["text"] == text)

    async def wait_for_streams(self, count: int) -> None:
        """Wait until this many streams have been opened in all."""
        async with self._changed:
            await self._changed.wait_for(lambda: len(self.streams) >= count)

    def reply(
        self,
        request: dict[str, Any],
        text: str,
        *,
        interim: bool = False,
        after: timedelta = timedelta(seconds=1),
    ) -> None:
        """Reply to a request, some time after it by Upkeep's clock."""
        at = datetime.fromisoformat(request["at"]) + after
        message = self._message("general", text, at, replyTo=request["id"])
        if interim:
            message["interim"] = True
        self._store(message)

    def drop_streams(self) -> None:
        """Close every open stream."""
        for listener in self._listeners:
            listener.put_nowait(None)

    def _message(
        self, sender: str, text: str, at: datetime, **fields: str
    ) -> dict[str, Any]:
        return {
            "id": f"req_{len(self.messages) + 1}",
            "from": sender,
            "text": text,
            "at": at.isoformat().replace("+00:00", "Z"),
            **fields,
        }

    def _store(self, message: dict[str, Any]) -> None:
        self.messages.append(message)
        for listener in self._listeners:
            listener.put_nowait(message)

    def _authorized(self, request: web.Request) -> bool:
        return request.headers.get("Authorization") == f"Bearer {self.token}"

    async def _pair(self, request: web.Request) -> web.Response:
        body = await request.json()
        if body["code"] != CODE:
            return web.json_response({"error": "expired"}, status=410)
        self.pairings.append(body)
        return web.json_response({"token": {"id": "tok_1"}, "secret": self.token})

    async def _request(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        if self.refuse_with:
            return web.json_response({"message": "refused"}, status=self.refuse_with)
        body = await request.json()
        text = body.pop("text")
        message = self._message("person", text, datetime.now(UTC), **body)
        self._store(message)
        async with self._changed:
            self._changed.notify_all()
        return web.json_response(message)

    async def _events(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        after = request.query.get("after")
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        if after:
            ids = [message["id"] for message in self.messages]
            for message in self.messages[ids.index(after) + 1 :]:
                queue.put_nowait(message)
        self._listeners.append(queue)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        self.streams.append(after)
        async with self._changed:
            self._changed.notify_all()
        try:
            await response.write(b": heartbeat\n\n")
            while (message := await queue.get()) is not None:
                await response.write(
                    f"event: message\ndata: {json.dumps(message)}\n\n".encode()
                )
        except ConnectionResetError:
            pass
        finally:
            self._listeners.remove(queue)
        return response
