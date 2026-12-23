"""Constants for the OpenCode integration."""

from datetime import timedelta
import logging

DOMAIN = "opencode"
LOGGER = logging.getLogger(__package__)

CONF_AGENT = "agent"
CONF_DIRECTORY = "directory"
CONF_LINK = "link"
CONF_RENEWED_AT = "renewed_at"
CONF_VARIANT = "variant"

# Paired tokens last 30 days on servers before v2.5.0 (later ones keep them
# until the password changes), so renew well before, and check often enough
# that a restart or a missed check doesn't matter.
TOKEN_RENEW_AFTER = timedelta(days=7)
TOKEN_CHECK_INTERVAL = timedelta(hours=12)

EVENT_TYPES = (
    "session.text.delta",
    "session.reasoning.delta",
    "session.tool.input.started",
    "session.tool.called",
    "session.tool.success",
    "session.tool.failed",
    "session.execution.succeeded",
    "session.execution.failed",
    "session.execution.interrupted",
    "permission.asked",
    "form.created",
)

# What a session asks that nobody can answer from Assist
REQUEST_EVENT_TYPES = ("permission.asked", "form.created")

DEFAULT_AGENT = "build"
DEFAULT_TIMEOUT = 60
DEFAULT_AI_TASK_TIMEOUT = 600
MIN_TIMEOUT = 5
MAX_TIMEOUT = 3600

REQUEST_TIMEOUT = 10

# How long a turn handed off to answer later on a satellite can keep going
HANDOFF_TIMEOUT = 600
HANDOFF_MESSAGE = "On it, I'll tell you when it's done."
HANDOFF_FAILED_MESSAGE = "Sorry, OpenCode couldn't finish that."

# An entry without a connection is an OpenCode server
CONF_CONNECTION = "connection"
CONNECTION_UPKEEP = "upkeep"
UPKEEP_NAME = "Upkeep"

# How long a turn waits for Upkeep's reply. Assist gives up on a turn at 300.
DEFAULT_UPKEEP_TIMEOUT = 20
MAX_UPKEEP_TIMEOUT = 120
# Upkeep hands a request to an agent before it answers, so give it longer
UPKEEP_SEND_TIMEOUT = 30
# Upkeep's stream has a heartbeat every 25 seconds, so this is two missed
UPKEEP_STREAM_READ_TIMEOUT = 60
UPKEEP_RECONNECT_MIN = 1
UPKEEP_RECONNECT_MAX = 30
# Time after HANDOFF_TIMEOUT to catch up on a reply sent just before it
UPKEEP_HANDOFF_GRACE = 60
UPKEEP_LOST_MESSAGE = "Sorry, I lost touch with Upkeep before it answered."

# Sent with the first message of a conversation on a voice satellite
SPEECH_PROMPT = (
    "You're being heard through a voice assistant speaker. Answer in a few"
    " short, plain spoken sentences, with no Markdown, lists, links or code."
    " If the answer needs more, such as a list, a table, code or a document,"
    " give the short spoken answer first, then a line with only [full answer],"
    " then the full answer in Markdown. Home Assistant saves everything after"
    " that line as a notification, and doesn't read it aloud."
)
FULL_ANSWER_MESSAGE = "I've put the full answer in your notifications."

# OpenCode offers a client MCP server's tools to sessions as `<name>_<tool>`
MCP_SERVER_NAME = "homeassistant"
# Sent with the first message when the agent has Home Assistant's tools
TOOLS_PROMPT = (
    "Home Assistant's tools come from the MCP server named homeassistant, as"
    " the tools named homeassistant_*. Use them first to see or control the"
    " home, before any other tool."
)

PERMISSION_REJECT_MESSAGE = (
    "This question came from a Home Assistant voice assistant, "
    "where nobody can approve this. Answer without it."
)
