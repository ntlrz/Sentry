import re
import discord

from bot import handle_rsvp_click, handle_producer_click, handle_announce_click

RESPONSE_EMOJI = {"confirm": "✅", "maybe": "👀", "unavailable": "❌"}
RESPONSE_LABEL = {"confirm": "Confirmed", "maybe": "Maybe", "unavailable": "Not Available"}
RESPONSE_STYLE = {
    "confirm": discord.ButtonStyle.success,
    "maybe": discord.ButtonStyle.secondary,
    "unavailable": discord.ButtonStyle.danger,
}
RSVP_CUSTOM_ID_TEMPLATE = re.compile(r"^rsvp:(?P<response>confirm|maybe|unavailable):(?P<event_id>\d+)$")
PRODUCER_CUSTOM_ID_TEMPLATE = re.compile(r"^claim_producer:(?P<event_id>\d+)$")
ANNOUNCE_CUSTOM_ID_TEMPLATE = re.compile(r"^announce:(?P<event_id>\d+)$")

class RSVPButton(discord.ui.DynamicItem[discord.ui.Button], template=RSVP_CUSTOM_ID_TEMPLATE):
    def __init__(self, response, event_id):
        self.response = response
        self.event_id = event_id
        super().__init__(
            discord.ui.Button(
                style=RESPONSE_STYLE[response],
                label=RESPONSE_LABEL[response],
                custom_id=f"rsvp:{response}:{event_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["response"], int(match["event_id"]))

    async def callback(self, interaction):
        await handle_rsvp_click(interaction, self.event_id, self.response)

class ProducerButton(discord.ui.DynamicItem[discord.ui.Button], template=PRODUCER_CUSTOM_ID_TEMPLATE):
    def __init__(self, event_id, claimed=False):
        self.event_id = event_id
        super().__init__(
            discord.ui.Button(
                style=discord.ButtonStyle.secondary if claimed else discord.ButtonStyle.primary,
                label="🎥 Producing" if claimed else "🎥 I'll Produce This",
                custom_id=f"claim_producer:{event_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["event_id"]))

    async def callback(self, interaction):
        await handle_producer_click(interaction, self.event_id)

class AnnounceButton(discord.ui.DynamicItem[discord.ui.Button], template=ANNOUNCE_CUSTOM_ID_TEMPLATE):
    def __init__(self, event_id, announced=False):
        self.event_id = event_id
        super().__init__(
            discord.ui.Button(
                style=discord.ButtonStyle.secondary if announced else discord.ButtonStyle.primary,
                label="🔄 Update Announcement" if announced else "📢 Announce Stream",
                custom_id=f"announce:{event_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["event_id"]))

    async def callback(self, interaction):
        await handle_announce_click(interaction, self.event_id)
