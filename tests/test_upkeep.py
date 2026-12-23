"""Tests for the connection to Upkeep, against a stand-in server."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import timedelta
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from homeassistant.components import conversation
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_CODE, CONF_TIMEOUT, CONF_TOKEN, CONF_URL
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    intent,
)
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.opencode.const import (
    CONF_CONNECTION,
    CONNECTION_UPKEEP,
    DOMAIN,
    HANDOFF_MESSAGE,
    HANDOFF_TIMEOUT,
)
from custom_components.opencode.diagnostics import async_get_config_entry_diagnostics

from .fake_upkeep import CODE, FakeUpkeep

AGENT_ID = "conversation.upkeep"
KITCHEN = "assist_satellite.kitchen"
OFFICE = "assist_satellite.office"


@pytest.fixture
async def upkeep(socket_enabled: None) -> AsyncGenerator[FakeUpkeep]:
    """Run a stand-in Upkeep, and reconnect to it without waiting."""
    fake = FakeUpkeep()
    async with TestServer(fake.app) as server:
        fake.url = str(server.make_url("")).rstrip("/")
        with patch("custom_components.opencode.upkeep_api.UPKEEP_RECONNECT_MIN", 0):
            yield fake
            fake.drop_streams()


@pytest.fixture
async def entry(hass: HomeAssistant, upkeep: FakeUpkeep) -> MockConfigEntry:
    """Set up a connection to the stand-in."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Upkeep",
        data={
            CONF_CONNECTION: CONNECTION_UPKEEP,
            CONF_URL: upkeep.url,
            CONF_TOKEN: upkeep.token,
        },
        options={CONF_TIMEOUT: 20},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _ask(
    hass: HomeAssistant, text: str, satellite_id: str | None = KITCHEN
) -> asyncio.Task[conversation.ConversationResult]:
    return hass.async_create_task(
        conversation.async_converse(
            hass, text, None, Context(), agent_id=AGENT_ID, satellite_id=satellite_id
        )
    )


def _speech(result: conversation.ConversationResult) -> str:
    return result.response.speech["plain"]["speech"]


async def test_pairing(hass: HomeAssistant, upkeep: FakeUpkeep) -> None:
    """Test a wrong code can be corrected, and pairing adds one agent."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "upkeep"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f"{upkeep.url}/", CONF_CODE: "WRONG"}
    )
    assert result["errors"] == {CONF_CODE: "expired_code"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f"{upkeep.url}/", CONF_CODE: CODE}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_CONNECTION: CONNECTION_UPKEEP,
        CONF_URL: upkeep.url,
        CONF_TOKEN: upkeep.token,
    }
    assert result["options"] == {CONF_TIMEOUT: 20}
    assert upkeep.pairings == [{"code": CODE, "name": "Home Assistant"}]
    state = hass.states.get(AGENT_ID)
    assert state is not None
    # Without CONTROL, Home Assistant answers commands for its devices itself
    assert state.attributes["supported_features"] == 0


async def test_refused_token_starts_reauth(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    upkeep: FakeUpkeep,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a revoked token is said aloud, and a new code mends it."""
    old_token, upkeep.token = upkeep.token, "new-token"
    result = await _ask(hass, "Hello")
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert _speech(result) == "Upkeep needs pairing with Home Assistant again"

    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["step_id"] == "reauth_upkeep"
    done = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_CODE: CODE}
    )
    await hass.async_block_till_done()
    assert done["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_TOKEN] == "new-token"

    assert old_token not in caplog.text
    assert "new-token" not in caplog.text
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert "new-token" not in str(diagnostics)
    assert upkeep.url not in str(diagnostics)


async def test_reply_in_time(
    hass: HomeAssistant, entry: MockConfigEntry, upkeep: FakeUpkeep
) -> None:
    """Test a reply is spoken as plain text, and a question keeps listening."""
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "kitchen")}
    )
    area = ar.async_get(hass).async_create("Kitchen")
    dr.async_get(hass).async_update_device(device.id, area_id=area.id)
    er.async_get(hass).async_get_or_create(
        "assist_satellite",
        "test",
        "1",
        suggested_object_id="kitchen",
        device_id=device.id,
    )

    turn = _ask(hass, "What's on today?")
    request = await upkeep.wait_for_request("What's on today?")
    upkeep.reply(request, "Just **one** thing. Want to hear it?")
    result = await turn

    assert _speech(result) == "Just one thing. Want to hear it?"
    assert result.continue_conversation
    assert request["satellite"] == KITCHEN
    assert request["area"] == "Kitchen"
    assert request["conversation"] == result.conversation_id


@pytest.mark.usefixtures("entry")
async def test_interim_then_final(hass: HomeAssistant, upkeep: FakeUpkeep) -> None:
    """Test an interim reply ends the turn, and the final one is announced."""
    announce = async_mock_service(hass, "assist_satellite", "announce")
    turn = _ask(hass, "Any news?")
    request = await upkeep.wait_for_request("Any news?")
    upkeep.reply(request, "Let me check.", interim=True)
    assert _speech(await turn) == "Let me check."
    assert not announce

    upkeep.reply(request, "Nothing new.")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [call.data for call in announce] == [
        {"message": "Nothing new.", "entity_id": KITCHEN}
    ]


@pytest.mark.parametrize(
    ("after", "announced"),
    [
        pytest.param(timedelta(seconds=HANDOFF_TIMEOUT), 1, id="within"),
        # Upkeep announces these itself
        pytest.param(timedelta(seconds=HANDOFF_TIMEOUT + 1), 0, id="past"),
    ],
)
async def test_two_satellites_late(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    upkeep: FakeUpkeep,
    after: timedelta,
    announced: int,
) -> None:
    """Test late replies, out of order, are each announced where they were asked."""
    announce = async_mock_service(hass, "assist_satellite", "announce")
    hass.config_entries.async_update_entry(entry, options={CONF_TIMEOUT: 0.1})
    turns = _ask(hass, "Kitchen?", KITCHEN), _ask(hass, "Office?", OFFICE)
    results = await asyncio.gather(*turns)
    assert [_speech(result) for result in results] == [HANDOFF_MESSAGE] * 2

    upkeep.reply(await upkeep.wait_for_request("Office?"), "For office.", after=after)
    upkeep.reply(await upkeep.wait_for_request("Kitchen?"), "For kitchen.", after=after)
    await hass.async_block_till_done(wait_background_tasks=True)
    said = {call.data["entity_id"]: call.data["message"] for call in announce}
    assert said == (
        {KITCHEN: "For kitchen.", OFFICE: "For office."} if announced else {}
    )
    assert len(announce) == 2 * announced


@pytest.mark.usefixtures("entry")
async def test_two_satellites_at_once(hass: HomeAssistant, upkeep: FakeUpkeep) -> None:
    """Test replies within the wait don't cross either."""
    kitchen, office = _ask(hass, "Kitchen?", KITCHEN), _ask(hass, "Office?", OFFICE)
    upkeep.reply(await upkeep.wait_for_request("Office?"), "For office.")
    upkeep.reply(await upkeep.wait_for_request("Kitchen?"), "For kitchen.")
    assert _speech(await kitchen) == "For kitchen."
    assert _speech(await office) == "For office."


@pytest.mark.usefixtures("entry")
async def test_dropped_stream(hass: HomeAssistant, upkeep: FakeUpkeep) -> None:
    """Test a reply sent while the stream was down is caught up on."""
    turn = _ask(hass, "Still there?")
    request = await upkeep.wait_for_request("Still there?")
    # The first stream was setup's check of the token
    await upkeep.wait_for_streams(2)
    upkeep.drop_streams()
    upkeep.reply(request, "Yes.")
    assert _speech(await turn) == "Yes."
    assert set(upkeep.streams[1:]) == {request["id"]}


@pytest.mark.usefixtures("entry")
async def test_upkeep_cannot_answer(
    hass: HomeAssistant, upkeep: FakeUpkeep, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a refusal and a missing server are short spoken errors."""
    upkeep.refuse_with = 503
    result = await _ask(hass, "Hello")
    assert _speech(result) == "Sorry, Upkeep can't answer right now"

    with patch("aiohttp.ClientSession._request", side_effect=TimeoutError):
        result = await _ask(hass, "Hello")
    assert _speech(result) == "Sorry, I can't reach Upkeep right now"
    assert "Traceback" not in caplog.text


@pytest.mark.usefixtures("init_integration", "entry")
async def test_beside_opencode(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test an OpenCode entry from before loads as it was, next to Upkeep."""
    assert init_integration.state is ConfigEntryState.LOADED
    assert not init_integration.supports_options
    assert set(init_integration.supported_subentry_types) == {
        "conversation",
        "ai_task_data",
    }
    assert set(hass.states.async_entity_ids("conversation")) >= {
        AGENT_ID,
        "conversation.opencode_conversation",
    }
