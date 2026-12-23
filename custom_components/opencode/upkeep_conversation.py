"""The conversation agent that sends what's said to Upkeep."""

import asyncio
from contextlib import aclosing
from datetime import timedelta
from typing import Literal, override

from homeassistant.components import conversation
from homeassistant.const import CONF_TIMEOUT, MATCH_ALL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from . import UpkeepConfigEntry
from .const import (
    DEFAULT_UPKEEP_TIMEOUT,
    DOMAIN,
    HANDOFF_MESSAGE,
    HANDOFF_TIMEOUT,
    LOGGER,
    UPKEEP_HANDOFF_GRACE,
    UPKEEP_LOST_MESSAGE,
)
from .entity import SpeakingEntity
from .upkeep_api import (
    UpkeepAuthError,
    UpkeepError,
    UpkeepMessage,
    UpkeepNotDeliveredError,
)


class UpkeepConversationEntity(conversation.ConversationEntity, SpeakingEntity):
    """Upkeep answering Assist.

    It has no CONTROL feature, so Home Assistant answers commands for its own
    devices before anything is sent.
    """

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, entry: UpkeepConfigEntry) -> None:
        """Initialize the agent."""
        self.entry = entry
        self._client = entry.runtime_data
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Upkeep",
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    @property
    @override
    def supported_languages(self) -> list[str] | Literal["*"]:
        """Return a list of supported languages."""
        return MATCH_ALL

    @property
    @override
    def _answer_title(self) -> str:
        return self.entry.title

    @override
    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Send the message to Upkeep and answer with its reply.

        A satellite isn't held up: it gets Upkeep's "looking into it" note, or
        one of ours at the timeout, and the reply is announced on it later.
        """
        satellite_id = user_input.satellite_id
        timeout = self.entry.options.get(CONF_TIMEOUT, DEFAULT_UPKEEP_TIMEOUT)
        deadline = asyncio.get_running_loop().time() + timeout
        reply: UpkeepMessage | None = None
        try:
            request = await self._client.async_ask(
                user_input.text,
                conversation=chat_log.conversation_id,
                satellite=satellite_id,
                area=_area_name(self.hass, satellite_id) if satellite_id else None,
            )
            try:
                async with asyncio.timeout_at(deadline):
                    # Typed, nothing can be announced, so only the answer will do
                    reply = await self._async_reply(
                        request, interim=satellite_id is not None
                    )
            except TimeoutError:
                LOGGER.debug("Upkeep hasn't replied to %s yet", request.id)
        except UpkeepAuthError as err:
            self.entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="upkeep_invalid_auth"
            ) from err
        except UpkeepNotDeliveredError as err:
            LOGGER.warning("Upkeep couldn't take a request: %s", err)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="upkeep_not_delivered"
            ) from err
        except UpkeepError as err:
            LOGGER.warning("Error talking to Upkeep: %s", err)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="upkeep_cannot_connect"
            ) from err

        if satellite_id is None:
            if reply is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="upkeep_timeout"
                )
            answer = reply.text
        else:
            if reply is None or reply.interim:
                # Not tied to the entry, so reloading doesn't cancel it
                self.hass.async_create_background_task(
                    self._async_announce_later(request, satellite_id, user_input.text),
                    f"{DOMAIN} reply to {request.id} later",
                )
            answer = (
                self._speech(user_input.text, reply.text) if reply else HANDOFF_MESSAGE
            )

        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=self.entity_id, content=answer)
        )
        return conversation.async_get_result_from_chat_log(user_input, chat_log)

    async def _async_reply(
        self, request: UpkeepMessage, *, interim: bool
    ) -> UpkeepMessage:
        """Wait for the reply to a request, or an interim one if that will do."""
        async with aclosing(self._client.async_replies(request)) as replies:
            async for reply in replies:
                if interim or not reply.interim:
                    return reply
        raise UpkeepError("Upkeep's replies ended")

    async def _async_announce_later(
        self, request: UpkeepMessage, satellite_id: str, question: str
    ) -> None:
        """Announce the reply to a request on the satellite that asked."""
        try:
            async with asyncio.timeout(HANDOFF_TIMEOUT + UPKEEP_HANDOFF_GRACE):
                reply = await self._async_reply(request, interim=False)
        except TimeoutError:
            LOGGER.debug("Leaving the reply to %s for Upkeep to announce", request.id)
            return
        except UpkeepError as err:
            LOGGER.warning("Lost Upkeep before it replied: %s", err)
            if isinstance(err, UpkeepAuthError):
                self.entry.async_start_reauth(self.hass)
            await self._async_announce(satellite_id, UPKEEP_LOST_MESSAGE)
            return
        # Upkeep announces a reply later than this itself. Its own times decide,
        # so a reply is never announced by both, or by neither.
        if reply.at - request.at <= timedelta(seconds=HANDOFF_TIMEOUT):
            await self._async_announce(satellite_id, self._speech(question, reply.text))


@callback
def _area_name(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the name of the area an entity, or else its device, is in."""
    if (entity := er.async_get(hass).async_get(entity_id)) is None:
        return None
    area_id = entity.area_id
    if (
        area_id is None
        and entity.device_id
        and (device := dr.async_get(hass).async_get(entity.device_id))
    ):
        area_id = device.area_id
    if area_id and (area := ar.async_get(hass).async_get_area(area_id)):
        return area.name
    return None
