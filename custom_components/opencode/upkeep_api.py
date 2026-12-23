"""A small client for Upkeep's requests over plain HTTP."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Self

import aiohttp
from yarl import URL

from .api import async_read_data
from .const import (
    LOGGER,
    REQUEST_TIMEOUT,
    UPKEEP_RECONNECT_MAX,
    UPKEEP_RECONNECT_MIN,
    UPKEEP_SEND_TIMEOUT,
    UPKEEP_STREAM_READ_TIMEOUT,
)

EVENTS_PATH = "/api/requests/events"


class UpkeepError(Exception):
    """Upkeep couldn't be reached, or answered with something unexpected."""


class UpkeepAuthError(UpkeepError):
    """Upkeep refused the token."""


class UpkeepPairingError(UpkeepError):
    """Upkeep refused the pairing code."""


class UpkeepNotDeliveredError(UpkeepError):
    """Upkeep is there, but the agent that answers can't be reached."""


@dataclass(frozen=True, slots=True)
class UpkeepMessage:
    """A request, or a reply to one."""

    id: str
    text: str
    at: datetime
    reply_to: str | None
    interim: bool

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Self:
        """Read a message as Upkeep sends it."""
        try:
            return cls(
                id=data["id"],
                text=data["text"],
                at=datetime.fromisoformat(data["at"]),
                reply_to=data.get("replyTo"),
                interim=data.get("interim", False),
            )
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise UpkeepError("Upkeep sent a message that can't be read") from err


def parse_address(address: str) -> str:
    """Return Upkeep's address as typed, over HTTPS when it has no scheme."""
    typed = address.strip()
    url = URL(typed if "://" in typed else f"https://{typed}")
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError("Not an HTTP address")
    # The path stays, as Upkeep can be served under one
    return str(url.with_query(None).with_fragment(None)).rstrip("/")


class UpkeepClient:
    """Talk to one Upkeep server."""

    def __init__(
        self, session: aiohttp.ClientSession, url: str, token: str | None
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._url = url
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}

    async def async_pair(self, code: str, name: str) -> str:
        """Trade a one-time pairing code for a token, without using it yet."""
        result = await self._async_post(
            "/api/pairing/complete", {"code": code, "name": name}, REQUEST_TIMEOUT
        )
        try:
            return result["secret"]
        except (KeyError, TypeError) as err:
            raise UpkeepError("Upkeep's pairing answer can't be read") from err

    async def async_check(self) -> None:
        """Check the token can follow requests, without sending one."""
        (await self._async_open_events()).close()

    async def async_ask(
        self,
        text: str,
        *,
        conversation: str,
        satellite: str | None = None,
        area: str | None = None,
    ) -> UpkeepMessage:
        """Send a request and return it as stored."""
        request = {"text": text, "conversation": conversation}
        if satellite:
            request["satellite"] = satellite
        if area:
            request["area"] = area
        return UpkeepMessage.from_json(
            await self._async_post("/api/requests", request, UPKEEP_SEND_TIMEOUT)
        )

    async def async_replies(
        self, request: UpkeepMessage
    ) -> AsyncGenerator[UpkeepMessage]:
        """Yield the replies to one request until the caller stops listening.

        The stream opens after the request it follows, so it asks for
        everything since that request: a reply that beat it is replayed. A
        dropped stream picks up from the last message it saw.
        """
        after = request.id
        delay = UPKEEP_RECONNECT_MIN
        while True:
            try:
                with closing(await self._async_open_events(after)) as response:
                    async for data in async_read_data(response):
                        message = UpkeepMessage.from_json(data)
                        after = message.id
                        delay = UPKEEP_RECONNECT_MIN
                        if message.reply_to == request.id:
                            yield message
            except UpkeepAuthError:
                raise
            except (UpkeepError, aiohttp.ClientError, TimeoutError, ValueError) as err:
                LOGGER.debug("Upkeep's stream dropped: %s", err)
            await asyncio.sleep(delay)
            delay = min(delay * 2, UPKEEP_RECONNECT_MAX)

    async def _async_open_events(
        self, after: str | None = None
    ) -> aiohttp.ClientResponse:
        """Open the stream of messages, from a message on when given one."""
        return await self._async_send(
            "GET",
            EVENTS_PATH,
            params={"after": after} if after else None,
            timeout=aiohttp.ClientTimeout(
                total=None,
                sock_connect=REQUEST_TIMEOUT,
                sock_read=UPKEEP_STREAM_READ_TIMEOUT,
            ),
        )

    async def _async_post(self, path: str, body: dict[str, str], timeout: float) -> Any:
        response = await self._async_send(
            "POST", path, json=body, timeout=aiohttp.ClientTimeout(total=timeout)
        )
        async with response:
            try:
                return await response.json(content_type=None)
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise UpkeepError(f"{path} didn't answer with JSON") from err

    async def _async_send(
        self, method: str, path: str, **kwargs: Any
    ) -> aiohttp.ClientResponse:
        try:
            response = await self._session.request(
                method, f"{self._url}{path}", headers=self._headers, **kwargs
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UpkeepError(str(err) or "Upkeep took too long to answer") from err
        if response.status < 400:
            return response
        response.release()
        message = f"{method} {path} returned HTTP {response.status}"
        if response.status in (401, 403):
            raise UpkeepAuthError(message)
        if response.status == 410:
            raise UpkeepPairingError(message)
        if response.status == 503:
            raise UpkeepNotDeliveredError(message)
        raise UpkeepError(message)
