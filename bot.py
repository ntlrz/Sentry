import os
import re
import json
import logging
import requests
import discord
import io
import traceback
from urllib.parse import urlparse
from typing import Optional
from discord import app_commands
from discord.ext import tasks
from calendar_links import make_google_calendar_link, make_ics_content
from datetime import datetime, timedelta, timezone
from db import (
    init_db,
    upsert_event,
    update_event,
    get_event_by_zoho_uid,
    get_event_by_id,
    get_event_by_thread_id,
    get_open_tracked_events,
    mark_event_cancelled,
    get_notifiable_rsvps,
    clear_confirmed_rsvps,
    get_confirmed_roster,
    set_thread_info,
    set_thumbnail_url,
    set_organizer,
    set_producer,
    clear_producer,
    set_discord_event_id,
    mark_announced,
    set_announcement_message_id,
    mark_reminder_sent,
    get_events_due_for_morning_reminder,
    get_description_footer,
    set_description_footer,
    upsert_event_log,
    get_event_logs,
    set_reference_message_id,
    set_production_notes,
    set_match_info,
    set_team_rosters,
    update_archive_at,
    mark_thread_archived,
    get_threads_due_for_archive,
    get_threads_not_yet_due,
    get_events_currently_live,
    get_current_presence_event_id,
    set_current_presence_event_id,
    record_rsvp,
)
from dotenv import load_dotenv

DM_EMOJIS = {"✅", "👀"}
FIRESIDE_ORANGE = 0xF4722B
FIRESIDE_GREEN = 0x2ECC71
CASTER_TARGET = 2
MORNING_REMINDER_HOUR = 8
ZOHO_TOKEN_SAFETY_MARGIN_SECONDS = 120  # refresh a couple minutes early rather than cutting it at the exact edge

load_dotenv()
init_db()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
ZOHO_CLIENT_ID = os.getenv("ZOHO_CLIENT_ID")
ZOHO_CLIENT_SECRET = os.getenv("ZOHO_CLIENT_SECRET")
ZOHO_REFRESH_TOKEN = os.getenv("ZOHO_REFRESH_TOKEN")
ZOHO_CALENDAR_UID = os.getenv("ZOHO_CALENDAR_UID")
RSVP_CHANNEL_ID = int(os.getenv("RSVP_CHANNEL_ID"))
ANNOUNCE_CHANNEL_ID = int(os.getenv("ANNOUNCE_CHANNEL_ID"))
DEFAULT_LOGO_URL = os.getenv("DEFAULT_LOGO_URL")
DEFAULT_TWITCH_URL = os.getenv("DEFAULT_TWITCH_URL")
PRODUCER_ROLE_ID = int(os.getenv("PRODUCER_ROLE_ID"))
CLASS_EMOJI_MAP = json.loads(os.getenv("CLASS_EMOJI_MAP"))

intents = discord.Intents.default()
intents.members = True
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
commands_synced = False

# Reuses discord.py's own log setup (timestamp + level + logger name,
# colour if the terminal supports it) for our own heartbeat lines too, by
# attaching it at the root logger instead of just the "discord" namespace.
# client.run() is told not to also do its own (narrower) setup below, to
# avoid double-attaching a handler to discord.py's own logger.
discord.utils.setup_logging(root=True)
logger = logging.getLogger("firesidecasts")

_zoho_access_token = None
_zoho_token_expires_at = None

def get_zoho_access_token():
    global _zoho_access_token, _zoho_token_expires_at
    now = datetime.now(timezone.utc)
    if _zoho_access_token is not None and _zoho_token_expires_at is not None and now < _zoho_token_expires_at:
        return _zoho_access_token

    resp = requests.post(
        "https://accounts.zoho.com/oauth/v2/token",
        data={
            "refresh_token": ZOHO_REFRESH_TOKEN,
            "client_id": ZOHO_CLIENT_ID,
            "client_secret": ZOHO_CLIENT_SECRET,
            "grant_type": "refresh_token",
        },
    )
    data = resp.json()
    if "access_token" not in data:
        print("Zoho token exchange failed — raw response:", json.dumps(data, indent=2))

    _zoho_access_token = data["access_token"]
    _zoho_token_expires_at = now + timedelta(seconds=data["expires_in"] - ZOHO_TOKEN_SAFETY_MARGIN_SECONDS)
    return _zoho_access_token

def get_upcoming_zoho_events():
    token = get_zoho_access_token()
    now = datetime.utcnow()
    later = now + timedelta(days=30)
    range_param = json.dumps({
        "start": now.strftime("%Y%m%dT%H%M%S") + "Z",
        "end": later.strftime("%Y%m%dT%H%M%S") + "Z",
    })
    resp = requests.get(
        f"https://calendar.zoho.com/api/v1/calendars/{ZOHO_CALENDAR_UID}/events",
        headers={"Authorization": f"Zoho-oauthtoken {token}"},
        params={"range": range_param},
    )
    data = resp.json()
    if "events" not in data:
        print("Unexpected Zoho response shape — no 'events' key:", json.dumps(data, indent=2))
    raw_events = data.get("events", [])
    return [e for e in raw_events if "title" in e]

def normalize_event(raw_event):
    dt = raw_event["dateandtime"]
    start = datetime.strptime(dt["start"], "%Y%m%dT%H%M%S%z")
    end = datetime.strptime(dt["end"], "%Y%m%dT%H%M%S%z")
    return {
        "uid": raw_event["uid"],
        "title": raw_event["title"],
        "start": start,
        "end": end,
        "last_modified_time": raw_event["lastmodifiedtime"],
    }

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

def format_producer_line(event_row):
    producer_id = event_row["producer_discord_id"]
    if producer_id:
        return f"🎥 **Producer:** <@{producer_id}>"
    return "🎥 **Producer:** Needed"

def format_caster_status_line(confirmed_ids, maybe_count):
    if not confirmed_ids:
        line = f"🎙️ **Casters:** Needed ({CASTER_TARGET} open)"
    else:
        mentions = ", ".join(f"<@{uid}>" for uid in confirmed_ids)
        if len(confirmed_ids) < CASTER_TARGET:
            remaining = CASTER_TARGET - len(confirmed_ids)
            line = f"🎙️ **Casters:** {mentions} ({remaining} more needed)"
        else:
            line = f"🎙️ **Casters:** {mentions}"
    if maybe_count:
        line += f" · {maybe_count} maybe"
    return line

def get_accent_color(confirmed_ids):
    return FIRESIDE_GREEN if len(confirmed_ids) >= CASTER_TARGET else FIRESIDE_ORANGE

def format_match_title(event_row):
    # No markdown — reused as-is for the Discord Scheduled Event name field.
    division = event_row["match_division"]
    team_a = event_row["team_a"]
    team_b = event_row["team_b"]
    if not (division or team_a or team_b):
        return ""
    matchup = f"{team_a} vs. {team_b}" if (team_a and team_b) else (team_a or team_b or "")
    if division and matchup:
        return f"{division} — {matchup}"
    return division or matchup

def resolve_heading_title(event_row):
    return format_match_title(event_row) or event_row["title"]

def format_heading_line(event_row):
    return f"# {resolve_heading_title(event_row)}"

def format_match_info_block(event_row):
    return event_row["match_link"] or ""

def build_rsvp_text(event_row, confirmed_ids, maybe_count):
    start = datetime.fromisoformat(event_row["start_time"])
    end = datetime.fromisoformat(event_row["end_time"])
    match_link = event_row["match_link"]
    header = f"{format_heading_line(event_row)}\n<t:{int(start.timestamp())}:F> – <t:{int(end.timestamp())}:F>\n\n"
    if match_link:
        header += match_link + "\n\n"
    return header + f"{format_producer_line(event_row)}\n{format_caster_status_line(confirmed_ids, maybe_count)}"

def build_rsvp_layout(event_row):
    roster = get_confirmed_roster(event_row["id"])
    confirmed_ids = roster["✅"]
    maybe_count = len(roster["👀"])
    thumbnail_url = event_row["thumbnail_url"] or DEFAULT_LOGO_URL
    text_display = discord.ui.TextDisplay(build_rsvp_text(event_row, confirmed_ids, maybe_count))
    if thumbnail_url:
        section = discord.ui.Section(text_display, accessory=discord.ui.Thumbnail(thumbnail_url))
    else:
        section = text_display  # Section.accessory is required — can't build one with no image
    rsvp_row = discord.ui.ActionRow(
        RSVPButton("confirm", event_row["id"]),
        RSVPButton("maybe", event_row["id"]),
        RSVPButton("unavailable", event_row["id"]),
    )
    producer_row = discord.ui.ActionRow(
        ProducerButton(event_row["id"], claimed=event_row["producer_discord_id"] is not None)
    )
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(section, rsvp_row, producer_row, accent_color=get_accent_color(confirmed_ids)))
    return view

async def edit_to_layout_view(msg, view):
    # Discord's PATCH semantics leave an omitted field untouched, so any real
    # content on the message must be explicitly cleared here, not just left out.
    if msg.content:
        await msg.edit(content=None, view=view)
    else:
        await msg.edit(view=view)

async def send_placeholder_rsvp_message(channel, title, start):
    placeholder = discord.ui.LayoutView(timeout=None)
    placeholder.add_item(discord.ui.Container(discord.ui.TextDisplay(f"# {title}\n<t:{int(start.timestamp())}:F>")))
    return await channel.send(view=placeholder)

async def finalize_rsvp_message(msg, event_id):
    event_row = get_event_by_id(event_id)
    await edit_to_layout_view(msg, build_rsvp_layout(event_row))

async def rerender_rsvp_message(message, event_id):
    event_row = get_event_by_id(event_id)
    if event_row is None:
        return
    try:
        await edit_to_layout_view(message, build_rsvp_layout(event_row))
    except discord.NotFound:
        print(f"RSVP message for event {event_id} not found while re-rendering")

async def send_calendar_dm(user, event_row):
    title = event_row["title"]
    start = datetime.fromisoformat(event_row["start_time"])
    end = datetime.fromisoformat(event_row["end_time"])
    gcal_link = make_google_calendar_link(title, start, end)
    ics_file = discord.File(
        io.BytesIO(make_ics_content(title, start, end).encode("utf-8")),
        filename="stream.ics",
    )
    try:
        await user.send(
            f"You're marked for **{title}** — <t:{int(start.timestamp())}:F>\n"
            f"Add to Google Calendar: {gcal_link}",
            file=ics_file,
        )
    except discord.Forbidden:
        print(f"Couldn't DM {user} — their DMs are probably closed")

async def send_cast_reminder_dm(user, event_row):
    start = datetime.fromisoformat(event_row["start_time"])
    try:
        await user.send(
            f"Reminder — you're on cast today for **{event_row['title']}** at <t:{int(start.timestamp())}:F>."
        )
    except discord.Forbidden:
        print(f"Couldn't DM {user} — their DMs are probably closed")

async def notify_maybes_of_open_slot(interaction, event_row):
    maybe_ids = get_confirmed_roster(event_row["id"])["👀"]
    for user_id in maybe_ids:
        if user_id == interaction.user.id:
            continue
        user = await resolve_user(user_id)
        if user is None:
            continue
        try:
            await user.send(
                f"A caster slot for **{event_row['title']}** just opened up — "
                f"react Confirmed if you're able to join: {interaction.message.jump_url}"
            )
        except discord.Forbidden:
            print(f"Couldn't DM user {user_id} — their DMs are probably closed")

STREAM_LINK_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9.-]+(:\d+)?$")

def resolve_stream_link(event_row):
    link = event_row["stream_link"]
    if not link:
        return DEFAULT_TWITCH_URL

    link = link.strip()

    # No '.' means this can't be a URL/hostname — treat it as a bare Twitch channel name.
    if "." not in link:
        return f"https://twitch.tv/{link.lstrip('@/')}"

    if not link.startswith(("http://", "https://")):
        link = f"https://{link}"

    # urlparse alone is too permissive — it'll carve a "netloc" out of plain garbage text.
    netloc = urlparse(link).netloc
    if not netloc or not STREAM_LINK_HOSTNAME_RE.match(netloc):
        return DEFAULT_TWITCH_URL

    return link

async def create_discord_scheduled_event(guild, event_row):
    start = datetime.fromisoformat(event_row["start_time"])
    end = datetime.fromisoformat(event_row["end_time"])
    kwargs = dict(
        name=resolve_heading_title(event_row),
        start_time=start,
        end_time=end,
        entity_type=discord.EntityType.external,
        privacy_level=discord.PrivacyLevel.guild_only,
        location=resolve_stream_link(event_row),
    )
    try:
        scheduled_event = await guild.create_scheduled_event(**kwargs)
    except discord.HTTPException as e:
        print(f"Failed to create Discord scheduled event for event {event_row['id']}: {e}")
        return
    set_discord_event_id(event_row["id"], scheduled_event.id)

async def cancel_discord_scheduled_event(guild, discord_event_id):
    try:
        scheduled_event = await guild.fetch_scheduled_event(discord_event_id)
    except discord.NotFound:
        print(f"Discord scheduled event {discord_event_id} not found — already gone")
        return
    try:
        await scheduled_event.cancel()
    except ValueError:
        print(f"Discord scheduled event {discord_event_id} could not be cancelled (not currently scheduled)")

async def sync_discord_scheduled_event(guild, discord_event_id, event_row):
    try:
        scheduled_event = await guild.fetch_scheduled_event(discord_event_id)
    except discord.NotFound:
        print(f"Discord scheduled event {discord_event_id} not found — skipping sync")
        return

    try:
        await scheduled_event.edit(
            name=resolve_heading_title(event_row),
            start_time=datetime.fromisoformat(event_row["start_time"]),
            end_time=datetime.fromisoformat(event_row["end_time"]),
            location=resolve_stream_link(event_row),
        )
    except discord.HTTPException as e:
        # Must not propagate — callers run further steps after this that shouldn't be skipped.
        print(f"Failed to sync Discord scheduled event {discord_event_id}: {e}")

async def handle_rsvp_click(interaction, event_id, response_key):
    if response_key == "confirm":
        confirmed_ids = get_confirmed_roster(event_id)["✅"]
        if interaction.user.id not in confirmed_ids and len(confirmed_ids) >= CASTER_TARGET:
            await interaction.response.send_message(
                "Both caster slots are filled — you can still mark yourself as Maybe as a backup.",
                ephemeral=True,
            )
            return

    emoji = RESPONSE_EMOJI[response_key]
    previous_response = record_rsvp(event_id, interaction.user.id, emoji)

    await interaction.response.send_message(
        f"You're marked as **{RESPONSE_LABEL[response_key]}**.", ephemeral=True
    )

    await rerender_rsvp_message(interaction.message, event_id)

    event_row = get_event_by_id(event_id)
    if event_row is None:
        return

    await sync_roster(event_row)

    if emoji in DM_EMOJIS and previous_response not in DM_EMOJIS:
        await send_calendar_dm(interaction.user, event_row)

    if previous_response == "✅" and emoji != "✅":
        await notify_maybes_of_open_slot(interaction, event_row)

async def handle_producer_click(interaction, event_id):
    if PRODUCER_ROLE_ID not in [role.id for role in interaction.user.roles]:
        await interaction.response.send_message("You need the Producer role to do this.", ephemeral=True)
        return

    event_row = get_event_by_id(event_id)
    if event_row is None:
        return

    current_producer = event_row["producer_discord_id"]
    user_id = interaction.user.id

    if current_producer is None:
        set_producer(event_id, user_id)
        await interaction.response.send_message("You're now producing this stream.", ephemeral=True)
        if event_row["discord_event_id"] is None:
            await create_discord_scheduled_event(interaction.guild, get_event_by_id(event_id))
    elif current_producer == user_id:
        clear_producer(event_id)
        await interaction.response.send_message("You're no longer producing this stream.", ephemeral=True)
        if event_row["discord_event_id"] is not None:
            await cancel_discord_scheduled_event(interaction.guild, event_row["discord_event_id"])
            set_discord_event_id(event_id, None)
    else:
        await interaction.response.send_message(f"Already being produced by <@{current_producer}>.", ephemeral=True)
        return

    await rerender_rsvp_message(interaction.message, event_id)
    await refresh_reference_box(event_id)

async def post_rsvp_call(channel, raw_event):
    event = normalize_event(raw_event)
    msg = await send_placeholder_rsvp_message(channel, event["title"], event["start"])
    event_id = upsert_event(event["uid"], msg.id, event["title"], event["start"], event["end"], event["last_modified_time"])
    set_organizer(event_id, raw_event.get("organizer", "Unknown"))
    await finalize_rsvp_message(msg, event_id)
    await create_event_thread(msg, event_id, event)
    return msg

async def resolve_display_name(guild, user_id):
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            return None
    return member.display_name

async def format_display_name_roster_line(guild, event_row):
    # A raw @mention outside Discord shows as broken '<@id>' text, so resolve display names instead.
    confirmed_ids = get_confirmed_roster(event_row["id"])["✅"]
    names = []
    for user_id in confirmed_ids:
        name = await resolve_display_name(guild, user_id)
        names.append(name or f"User {user_id}")
    commentators = " & ".join(names) if names else "TBD"

    producer_id = event_row["producer_discord_id"]
    if producer_id:
        producer_name = await resolve_display_name(guild, producer_id)
        production = producer_name or f"User {producer_id}"
    else:
        production = "TBD"

    return f"🎙️ Commentators: {commentators}\n🎥 Production: {production}"

def format_logs_section(event_id):
    logs = get_event_logs(event_id)
    if not logs:
        return ""
    return "\n".join(f"{log['map_name']}: {log['logs_url']}" for log in logs)

CLASS_KEYWORDS = [
    ("scout", ["scout"]),
    ("soldier", ["sold", "solly", "pocket", "roam", "flank"]),
    ("pyro", ["pyro"]),
    ("demoman", ["demo"]),
    ("heavy", ["heav"]),
    ("engineer", ["eng"]),
    ("medic", ["med"]),
    ("sniper", ["snip"]),
    ("spy", ["spy", "spah"]),
]

def match_class_keyword(candidate):
    # Check order is load-bearing: Scout before Soldier disambiguates "Pocket"/"Roamer".
    for class_key, keywords in CLASS_KEYWORDS:
        if any(keyword in candidate for keyword in keywords):
            return class_key
    return None

def format_roster_line_with_emoji(line):
    stripped = line.strip()
    if not stripped:
        return None
    cutoff = len(stripped)
    for marker in (":", "("):
        idx = stripped.find(marker)
        if idx != -1:
            cutoff = min(cutoff, idx)
    candidate = stripped[:cutoff].strip().lower()
    class_key = match_class_keyword(candidate)
    emoji = CLASS_EMOJI_MAP.get(class_key) if class_key else None
    return f"{emoji} {stripped}" if emoji else stripped

def resolve_team_label(event_row, which):
    name = event_row["team_a"] if which == "a" else event_row["team_b"]
    return name or ("Team A" if which == "a" else "Team B")

def format_team_roster_block(team_label, roster_text):
    lines = [line for raw_line in (roster_text or "").splitlines()
             if (line := format_roster_line_with_emoji(raw_line)) is not None]
    body = "\n".join(lines) if lines else "(none set)"
    return f"**{team_label}**\n{body}"

def build_team_rosters_section(event_row):
    block_a = format_team_roster_block(resolve_team_label(event_row, "a"), event_row["team_a_roster"])
    block_b = format_team_roster_block(resolve_team_label(event_row, "b"), event_row["team_b_roster"])
    return f"{block_a}\n\n──────────\n\n{block_b}"

def build_hub_core_text(event_row, roster_line):
    note = event_row["production_notes"] if event_row["production_notes_in_youtube"] else ""
    parts = [
        format_match_info_block(event_row),
        roster_line,
        note or "",
        format_logs_section(event_row["id"]),
    ]
    return "\n\n".join(part for part in parts if part)

async def build_youtube_description_text(guild, event_row):
    roster_line = await format_display_name_roster_line(guild, event_row)
    parts = [build_hub_core_text(event_row, roster_line), get_description_footer()]
    return "\n\n".join(part for part in parts if part)

def build_announcement_text(event_row):
    # Doesn't reuse format_heading_line — division/teams render as two separate lines here.
    lines = ["🔴 **LIVE** @here"]

    division = event_row["match_division"]
    if division:
        lines.append(f"⚔️ {division} ⚔️")

    team_a, team_b = event_row["team_a"], event_row["team_b"]
    if team_a and team_b:
        lines.append(f"{team_a} vs {team_b}")

    confirmed_ids = get_confirmed_roster(event_row["id"])["✅"]
    if confirmed_ids:
        lines.append(f"🎙️ {' & '.join(f'<@{uid}>' for uid in confirmed_ids)}")

    producer_id = event_row["producer_discord_id"]
    if producer_id:
        lines.append(f"🎥 <@{producer_id}>")

    match_link = event_row["match_link"]
    if match_link:
        lines.append(f"📅 {match_link}")

    lines.append(f"📺 {resolve_stream_link(event_row)}")

    text = "\n".join(lines)
    logs_section = format_logs_section(event_row["id"])
    if logs_section:
        text += "\n\n" + logs_section
    return text

def build_announcement_layout(event_row):
    thumbnail_url = event_row["thumbnail_url"] or DEFAULT_LOGO_URL
    text_display = discord.ui.TextDisplay(build_announcement_text(event_row))
    if thumbnail_url:
        section = discord.ui.Section(text_display, accessory=discord.ui.Thumbnail(thumbnail_url))
    else:
        section = text_display  # Section.accessory is required — can't build one with no image
    twitch_row = discord.ui.ActionRow(
        discord.ui.Button(
            style=discord.ButtonStyle.link,
            url=resolve_stream_link(event_row),
            emoji="📺",
            label="Watch on Twitch",
        )
    )
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(section, twitch_row))
    return view

async def post_or_update_announcement(event_id):
    # Returns "posted", "updated", or None if the event no longer exists.
    event_row = get_event_by_id(event_id)
    if event_row is None:
        return None

    channel = client.get_channel(ANNOUNCE_CHANNEL_ID)
    view = build_announcement_layout(event_row)

    if event_row["announced_at"] is None:
        msg = await channel.send(view=view)
        set_announcement_message_id(event_id, msg.id)
        mark_announced(event_id)
        return "posted"

    try:
        msg = await channel.fetch_message(event_row["announcement_message_id"])
        await edit_to_layout_view(msg, view)
        return "updated"
    except discord.NotFound:
        msg = await channel.send(view=view)
        set_announcement_message_id(event_id, msg.id)
        return "posted"

async def handle_announce_click(interaction, event_id):
    if PRODUCER_ROLE_ID not in [role.id for role in interaction.user.roles]:
        await interaction.response.send_message("You need the Producer role to do this.", ephemeral=True)
        return

    # Defer immediately — avoids the interaction timing out before this responds.
    await interaction.response.defer(ephemeral=True)

    status = await post_or_update_announcement(event_id)
    await rebuild_reference_box(interaction.channel, event_id)

    if status == "posted":
        await interaction.followup.send("Announcement posted.", ephemeral=True)
    elif status == "updated":
        await interaction.followup.send("Announcement updated.", ephemeral=True)
    else:
        await interaction.followup.send("Couldn't find this stream's data anymore.", ephemeral=True)

def build_reference_box_text(event_row):
    start = datetime.fromisoformat(event_row["start_time"])
    roster = get_confirmed_roster(event_row["id"])
    confirmed_ids = roster["✅"]
    maybe_count = len(roster["👀"])
    match_link = event_row["match_link"]

    lines = [format_heading_line(event_row), f"<t:{int(start.timestamp())}:F>"]
    if match_link:
        lines.append(match_link)
    lines.append("")
    lines.append(format_producer_line(event_row))
    lines.append(format_caster_status_line(confirmed_ids, maybe_count))
    if event_row["production_notes"]:
        lines.append("")
        lines.append(event_row["production_notes"])
    lines.append("")
    lines.append("📋 **Logs**")
    lines.append(format_logs_section(event_row["id"]) or "(none yet)")
    lines.append("")
    lines.append(build_team_rosters_section(event_row))
    return "\n".join(lines)

def build_reference_box_layout(event_row):
    announce_row = discord.ui.ActionRow(
        AnnounceButton(event_row["id"], announced=event_row["announced_at"] is not None)
    )
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(discord.ui.TextDisplay(build_reference_box_text(event_row)), announce_row))
    return view

async def rebuild_reference_box(thread, event_id):
    event_row = get_event_by_id(event_id)
    if event_row is None:
        return
    view = build_reference_box_layout(event_row)

    if event_row["reference_message_id"] is not None:
        try:
            msg = await thread.fetch_message(event_row["reference_message_id"])
            await edit_to_layout_view(msg, view)
            return
        except discord.NotFound:
            print(f"Reference message {event_row['reference_message_id']} for event {event_id} not found — reposting")

    msg = await thread.send(view=view)
    set_reference_message_id(event_id, msg.id)
    try:
        await msg.pin()
    except discord.HTTPException as e:
        print(f"Couldn't pin reference box message for event {event_id}: {e}")

async def refresh_reference_box(event_id):
    event_row = get_event_by_id(event_id)
    if event_row is None or event_row["thread_id"] is None:
        return
    try:
        thread = await client.fetch_channel(event_row["thread_id"])
    except discord.NotFound:
        print(f"Thread {event_row['thread_id']} for event {event_id} not found — skipping reference box refresh")
        return
    await rebuild_reference_box(thread, event_id)

async def create_event_thread(msg, event_id, event):
    thread = await msg.create_thread(name=event["title"][:100], auto_archive_duration=10080)
    archive_at = event["end"] + timedelta(days=3)
    set_thread_info(event_id, thread.id, None, archive_at)
    await rebuild_reference_box(thread, event_id)

async def sync_roster(event_row):
    thread_id = event_row["thread_id"]
    if thread_id is None:
        return  # event predates the thread feature, or thread creation failed

    try:
        thread = await client.fetch_channel(thread_id)
    except discord.NotFound:
        print(f"Thread {thread_id} for event {event_row['id']} not found — skipping roster sync")
        return

    roster = get_confirmed_roster(event_row["id"])
    desired_ids = set(roster["✅"]) | set(roster["👀"])
    current_members = await thread.fetch_members()
    # Exclude the bot itself — it's never in desired_ids and would otherwise get kicked below.
    current_ids = {member.id for member in current_members if member.id != client.user.id}

    for user_id in desired_ids - current_ids:
        try:
            await thread.add_user(discord.Object(id=user_id))
        except discord.HTTPException as e:
            print(f"Couldn't add user {user_id} to thread {thread_id}: {e}")

    for user_id in current_ids - desired_ids:
        try:
            await thread.remove_user(discord.Object(id=user_id))
        except discord.HTTPException as e:
            print(f"Couldn't remove user {user_id} from thread {thread_id}: {e}")

    await rebuild_reference_box(thread, event_row["id"])

async def resolve_user(user_id):
    user = client.get_user(user_id)
    if user is not None:
        return user
    try:
        return await client.fetch_user(user_id)
    except discord.NotFound:
        return None

async def handle_event_edit(channel, event_row, raw_event):
    event = normalize_event(raw_event)

    notify_ids = get_notifiable_rsvps(event_row["id"])
    clear_confirmed_rsvps(event_row["id"])

    try:
        old_msg = await channel.fetch_message(event_row["message_id"])
        await old_msg.delete()
    except discord.NotFound:
        print(f"Message {event_row['message_id']} for edited event {event_row['zoho_uid']} already gone — skipping delete")

    new_msg = await send_placeholder_rsvp_message(channel, event["title"], event["start"])
    update_event(
        event_row["id"], new_msg.id, event["title"], event["start"], event["end"], event["last_modified_time"]
    )
    set_organizer(event_row["id"], raw_event.get("organizer", "Unknown"))
    await finalize_rsvp_message(new_msg, event_row["id"])

    await refresh_reference_box(event_row["id"])
    update_archive_at(event_row["id"], event["end"] + timedelta(days=3))
    await sync_roster(event_row)

    if event_row["discord_event_id"] is not None:
        await sync_discord_scheduled_event(channel.guild, event_row["discord_event_id"], get_event_by_id(event_row["id"]))

    unix_ts = int(event["start"].timestamp())
    for user_id in notify_ids:
        user = await resolve_user(user_id)
        if user is None:
            continue
        try:
            await user.send(
                f"**{event['title']}** was updated — new time: <t:{unix_ts}:F>\n"
                f"Please reconfirm: {new_msg.jump_url}"
            )
        except discord.Forbidden:
            print(f"Couldn't DM user {user_id} — their DMs are probably closed")

async def handle_event_cancellation(channel, event_row):
    try:
        msg = await channel.fetch_message(event_row["message_id"])
        start = datetime.fromisoformat(event_row["start_time"])
        cancelled_view = discord.ui.LayoutView(timeout=None)
        cancelled_view.add_item(discord.ui.Container(discord.ui.TextDisplay(
            f"~~**❌ Cancelled: {event_row['title']}**~~\n<t:{int(start.timestamp())}:F>"
        )))
        await edit_to_layout_view(msg, cancelled_view)
    except discord.NotFound:
        print(f"Message {event_row['message_id']} for cancelled event {event_row['zoho_uid']} already gone — skipping edit")

    for user_id in get_notifiable_rsvps(event_row["id"]):
        user = await resolve_user(user_id)
        if user is None:
            continue
        try:
            await user.send(f"**{event_row['title']}** has been cancelled.")
        except discord.Forbidden:
            print(f"Couldn't DM user {user_id} — their DMs are probably closed")

    mark_event_cancelled(event_row["id"])

    if event_row["thread_id"] is not None:
        try:
            thread = await client.fetch_channel(event_row["thread_id"])
            await thread.edit(archived=True)
        except discord.NotFound:
            print(f"Thread {event_row['thread_id']} for cancelled event {event_row['zoho_uid']} already gone — skipping archive")
        mark_thread_archived(event_row["id"])

    if event_row["discord_event_id"] is not None:
        await cancel_discord_scheduled_event(channel.guild, event_row["discord_event_id"])

@tree.command(name="set-thumbnail", description="Set (or clear) this stream's RSVP thumbnail image")
@app_commands.describe(url="Image URL to use as the thumbnail — omit to reset to the default logo")
async def set_thumbnail(interaction: discord.Interaction, url: Optional[str] = None):
    if not isinstance(interaction.channel, discord.Thread):
        await interaction.response.send_message("Run this inside a stream's RSVP thread.", ephemeral=True)
        return

    event_row = get_event_by_thread_id(interaction.channel.id)
    if event_row is None:
        await interaction.response.send_message("Couldn't find the stream this thread belongs to.", ephemeral=True)
        return

    set_thumbnail_url(event_row["id"], url)

    channel = client.get_channel(RSVP_CHANNEL_ID)
    try:
        msg = await channel.fetch_message(event_row["message_id"])
        await edit_to_layout_view(msg, build_rsvp_layout(get_event_by_id(event_row["id"])))
    except discord.NotFound:
        print(f"RSVP message {event_row['message_id']} for event {event_row['id']} not found — thumbnail saved but message not updated")

    if url:
        await interaction.response.send_message("Thumbnail updated.", ephemeral=True)
    else:
        await interaction.response.send_message("Thumbnail reset to default.", ephemeral=True)

@tree.command(name="add-log", description="Add or correct a map's logs.tf link for this stream")
@app_commands.describe(map_name="Map name", url="logs.tf URL")
async def add_log(interaction: discord.Interaction, map_name: str, url: str):
    if not isinstance(interaction.channel, discord.Thread):
        await interaction.response.send_message("Run this inside a stream's RSVP thread.", ephemeral=True)
        return

    event_row = get_event_by_thread_id(interaction.channel.id)
    if event_row is None:
        await interaction.response.send_message("Couldn't find the stream this thread belongs to.", ephemeral=True)
        return

    upsert_event_log(event_row["id"], map_name, url)
    await rebuild_reference_box(interaction.channel, event_row["id"])
    await interaction.response.send_message(f"Log for **{map_name}** saved.", ephemeral=True)

async def handle_match_info_submit(interaction, event_id, division, team_a, team_b, match_link, stream_link):
    await interaction.response.defer(ephemeral=True)

    set_match_info(event_id, division, team_a, team_b, match_link, stream_link)
    event_row = get_event_by_id(event_id)

    channel = client.get_channel(RSVP_CHANNEL_ID)
    try:
        msg = await channel.fetch_message(event_row["message_id"])
        await edit_to_layout_view(msg, build_rsvp_layout(event_row))
    except discord.NotFound:
        print(f"RSVP message {event_row['message_id']} for event {event_id} not found — match info saved but box not updated")

    await refresh_reference_box(event_id)

    if event_row["discord_event_id"] is not None:
        await sync_discord_scheduled_event(interaction.guild, event_row["discord_event_id"], event_row)

    if event_row["announced_at"] is not None:
        await post_or_update_announcement(event_id)

    await interaction.followup.send("Match info saved.", ephemeral=True)

class MatchInfoModal(discord.ui.Modal, title="Match Info"):
    division = discord.ui.TextInput(
        label="Division", style=discord.TextStyle.short, required=False, max_length=100,
        placeholder="e.g. RGL 6s Season 20 Grand Final",
    )
    team_a = discord.ui.TextInput(
        label="Team A", style=discord.TextStyle.short, required=False, max_length=100,
        placeholder="STARMAN KICK",
    )
    team_b = discord.ui.TextInput(
        label="Team B", style=discord.TextStyle.short, required=False, max_length=100,
        placeholder="STARMAN KICK",
    )
    match_link = discord.ui.TextInput(
        label="Match Link", style=discord.TextStyle.short, required=False, max_length=200,
        placeholder="e.g. https://tf.gg/65865",
    )
    stream_link = discord.ui.TextInput(
        label="Stream Link", style=discord.TextStyle.short, required=False, max_length=200,
        placeholder="firesidecasts2 or full URL",
    )

    def __init__(self, event_id, event_row):
        super().__init__()
        self.event_id = event_id
        self.division.default = event_row["match_division"] or ""
        self.team_a.default = event_row["team_a"] or ""
        self.team_b.default = event_row["team_b"] or ""
        self.match_link.default = event_row["match_link"] or ""
        self.stream_link.default = event_row["stream_link"] or ""

    async def on_submit(self, interaction):
        await handle_match_info_submit(
            interaction, self.event_id,
            self.division.value, self.team_a.value, self.team_b.value, self.match_link.value, self.stream_link.value,
        )

@tree.command(name="set-match-info", description="Set division/teams/match link for this stream")
async def set_match_info_command(interaction: discord.Interaction):
    if PRODUCER_ROLE_ID not in [role.id for role in interaction.user.roles]:
        await interaction.response.send_message("You need the Producer role to do this.", ephemeral=True)
        return

    if not isinstance(interaction.channel, discord.Thread):
        await interaction.response.send_message("Run this inside a stream's RSVP thread.", ephemeral=True)
        return

    event_row = get_event_by_thread_id(interaction.channel.id)
    if event_row is None:
        await interaction.response.send_message("Couldn't find the stream this thread belongs to.", ephemeral=True)
        return

    await interaction.response.send_modal(MatchInfoModal(event_row["id"], event_row))

async def handle_team_roster_submit(interaction, event_id, team_a_roster, team_b_roster):
    await interaction.response.defer(ephemeral=True)
    set_team_rosters(event_id, team_a_roster, team_b_roster)
    await refresh_reference_box(event_id)
    await interaction.followup.send("Team rosters saved.", ephemeral=True)

class TeamRosterModal(discord.ui.Modal, title="Team Rosters"):
    team_a_roster = discord.ui.TextInput(
        label="Team A Roster", style=discord.TextStyle.paragraph, required=False, max_length=4000,
        placeholder="Scout: Name (one player per line)",
    )
    team_b_roster = discord.ui.TextInput(
        label="Team B Roster", style=discord.TextStyle.paragraph, required=False, max_length=4000,
        placeholder="Scout: Name (one player per line)",
    )

    def __init__(self, event_id, event_row):
        super().__init__()
        self.event_id = event_id
        self.team_a_roster.label = f"{resolve_team_label(event_row, 'a')} Roster"
        self.team_b_roster.label = f"{resolve_team_label(event_row, 'b')} Roster"
        self.team_a_roster.default = event_row["team_a_roster"] or ""
        self.team_b_roster.default = event_row["team_b_roster"] or ""

    async def on_submit(self, interaction):
        await handle_team_roster_submit(
            interaction, self.event_id, self.team_a_roster.value, self.team_b_roster.value
        )

@tree.command(name="set-team-roster", description="Set each team's player roster for this stream")
async def set_team_roster_command(interaction: discord.Interaction):
    if PRODUCER_ROLE_ID not in [role.id for role in interaction.user.roles]:
        await interaction.response.send_message("You need the Producer role to do this.", ephemeral=True)
        return

    if not isinstance(interaction.channel, discord.Thread):
        await interaction.response.send_message("Run this inside a stream's RSVP thread.", ephemeral=True)
        return

    event_row = get_event_by_thread_id(interaction.channel.id)
    if event_row is None:
        await interaction.response.send_message("Couldn't find the stream this thread belongs to.", ephemeral=True)
        return

    await interaction.response.send_modal(TeamRosterModal(event_row["id"], event_row))

def parse_youtube_flag(raw_value):
    normalized = (raw_value or "").strip().lower()
    return normalized in {"1", "yes", "y", "true"}

async def handle_note_submit(interaction, event_id, text, raw_youtube_flag):
    await interaction.response.defer(ephemeral=True)
    set_production_notes(event_id, text, parse_youtube_flag(raw_youtube_flag))
    await refresh_reference_box(event_id)
    await interaction.followup.send("Note saved.", ephemeral=True)

class NoteModal(discord.ui.Modal, title="Production Note"):
    note = discord.ui.TextInput(
        label="Note", style=discord.TextStyle.paragraph, required=False, max_length=4000,
        placeholder="This week's tidbit — sponsor plug, callout, etc.",
    )
    include_in_youtube = discord.ui.TextInput(
        label="Include in YouTube?", style=discord.TextStyle.short, required=False, max_length=10,
        placeholder="0/blank for thread only, 1 for YouTube too",
    )

    def __init__(self, event_id, event_row):
        super().__init__()
        self.event_id = event_id
        self.note.default = event_row["production_notes"] or ""
        self.include_in_youtube.default = "1" if event_row["production_notes_in_youtube"] else ""

    async def on_submit(self, interaction):
        await handle_note_submit(interaction, self.event_id, self.note.value, self.include_in_youtube.value)

@tree.command(name="set-note", description="Set this stream's production note")
async def set_note_command(interaction: discord.Interaction):
    if PRODUCER_ROLE_ID not in [role.id for role in interaction.user.roles]:
        await interaction.response.send_message("You need the Producer role to do this.", ephemeral=True)
        return

    if not isinstance(interaction.channel, discord.Thread):
        await interaction.response.send_message("Run this inside a stream's RSVP thread.", ephemeral=True)
        return

    event_row = get_event_by_thread_id(interaction.channel.id)
    if event_row is None:
        await interaction.response.send_message("Couldn't find the stream this thread belongs to.", ephemeral=True)
        return

    await interaction.response.send_modal(NoteModal(event_row["id"], event_row))

class FooterModal(discord.ui.Modal, title="Description Footer"):
    text = discord.ui.TextInput(
        label="Footer",
        style=discord.TextStyle.paragraph,
        max_length=4000,
        required=False,
        placeholder="Fourthwall thank-yous, socials, Discord invite, etc.",
    )

    def __init__(self, current_text):
        super().__init__()
        self.text.default = current_text or ""

    async def on_submit(self, interaction):
        set_description_footer(self.text.value)
        await interaction.response.send_message("Footer updated.", ephemeral=True)

DESCRIPTION_EPHEMERAL_LIMIT = 1900  # safety margin under Discord's 2000-char message content cap

@tree.command(name="description", description="Show this stream's current YouTube description for copying")
async def description(interaction: discord.Interaction):
    if PRODUCER_ROLE_ID not in [role.id for role in interaction.user.roles]:
        await interaction.response.send_message("You need the Producer role to do this.", ephemeral=True)
        return

    if not isinstance(interaction.channel, discord.Thread):
        await interaction.response.send_message("Run this inside a stream's RSVP thread.", ephemeral=True)
        return

    event_row = get_event_by_thread_id(interaction.channel.id)
    if event_row is None:
        await interaction.response.send_message("Couldn't find the stream this thread belongs to.", ephemeral=True)
        return

    text = await build_youtube_description_text(interaction.guild, event_row)

    if len(text) <= DESCRIPTION_EPHEMERAL_LIMIT:
        await interaction.response.send_message(text, ephemeral=True)
    else:
        file = discord.File(io.BytesIO(text.encode("utf-8")), filename="description.txt")
        await interaction.response.send_message(
            "Description is long enough to hit Discord's message limit — attached as a file instead.",
            file=file,
            ephemeral=True,
        )

@tree.command(name="set-description-footer", description="Set the org-wide footer appended to every stream description")
async def set_description_footer_command(interaction: discord.Interaction):
    if PRODUCER_ROLE_ID not in [role.id for role in interaction.user.roles]:
        await interaction.response.send_message("You need the Producer role to do this.", ephemeral=True)
        return

    await interaction.response.send_modal(FooterModal(get_description_footer()))

@client.event
async def on_ready():
    print(f"Logged in as {client.user}")
    client.add_dynamic_items(RSVPButton, ProducerButton, AnnounceButton)
    global commands_synced
    if not commands_synced:
        await tree.sync()
        commands_synced = True
    if not poll_zoho.is_running():
        poll_zoho.start()
    if not archive_threads.is_running():
        archive_threads.start()
    if not send_morning_reminders.is_running():
        send_morning_reminders.start()
    if not update_streaming_presence.is_running():
        update_streaming_presence.start()

@tasks.loop(seconds=30)
async def poll_zoho():
    try:
        raw_events = get_upcoming_zoho_events()
        channel = client.get_channel(RSVP_CHANNEL_ID)
        seen_uids = set()
        changes = 0
        for raw_event in raw_events:
            zoho_uid = raw_event.get("uid")
            if zoho_uid is None:
                print("Unexpected shape — no 'uid' field:", json.dumps(raw_event, indent=2))
                continue
            seen_uids.add(zoho_uid)

            try:
                event_row = get_event_by_zoho_uid(zoho_uid)
                if event_row is None:
                    print("New Zoho event:", json.dumps(raw_event, indent=2))
                    await post_rsvp_call(channel, raw_event)
                    changes += 1
                elif raw_event.get("lastmodifiedtime") != event_row["last_modified_time"]:
                    print("Changed Zoho event:", json.dumps(raw_event, indent=2))
                    await handle_event_edit(channel, event_row, raw_event)
                    changes += 1
            except Exception:
                print(f"Failed to process Zoho event uid={zoho_uid}:")
                print(traceback.format_exc())

        for event_row in get_open_tracked_events():
            if event_row["zoho_uid"] not in seen_uids:
                try:
                    print(f"Cancelled Zoho event: {json.dumps(dict(event_row), indent=2, default=str)}")
                    await handle_event_cancellation(channel, event_row)
                    changes += 1
                except Exception:
                    print(f"Failed to process cancellation for event uid={event_row['zoho_uid']}:")
                    print(traceback.format_exc())

        if changes == 0:
            logger.info(f"Poll: {len(raw_events)} event(s) checked, no changes")
    except Exception:
        print("poll_zoho crashed:")
        print(traceback.format_exc())

@poll_zoho.before_loop
async def before_poll_zoho():
    await client.wait_until_ready()

@tasks.loop(minutes=30)
async def archive_threads():
    try:
        for event_row in get_threads_due_for_archive():
            try:
                thread = await client.fetch_channel(event_row["thread_id"])
                await thread.edit(archived=True)
            except discord.NotFound:
                print(f"Thread {event_row['thread_id']} for event {event_row['id']} already gone — marking archived anyway")
            except Exception:
                print(f"Failed to archive thread for event {event_row['id']}:")
                print(traceback.format_exc())
                continue
            mark_thread_archived(event_row["id"])

        for event_row in get_threads_not_yet_due():
            try:
                thread = await client.fetch_channel(event_row["thread_id"])
                if thread.archived:
                    await thread.edit(archived=False)
            except discord.NotFound:
                print(f"Thread {event_row['thread_id']} for event {event_row['id']} not found while checking premature archive")
            except Exception:
                print(f"Failed to check/un-archive thread for event {event_row['id']}:")
                print(traceback.format_exc())
    except Exception:
        print("archive_threads crashed:")
        print(traceback.format_exc())

@archive_threads.before_loop
async def before_archive_threads():
    await client.wait_until_ready()

@tasks.loop(minutes=5)
async def send_morning_reminders():
    try:
        for event_row in get_events_due_for_morning_reminder(MORNING_REMINDER_HOUR):
            try:
                roster = get_confirmed_roster(event_row["id"])
                recipient_ids = set(roster["✅"]) | set(roster["👀"])
                if event_row["producer_discord_id"] is not None:
                    recipient_ids.add(event_row["producer_discord_id"])

                for user_id in recipient_ids:
                    user = await resolve_user(user_id)
                    if user is None:
                        continue
                    await send_cast_reminder_dm(user, event_row)

                mark_reminder_sent(event_row["id"])
            except Exception:
                print(f"Failed to send morning reminder for event {event_row['id']}:")
                print(traceback.format_exc())
    except Exception:
        print("send_morning_reminders crashed:")
        print(traceback.format_exc())

@send_morning_reminders.before_loop
async def before_send_morning_reminders():
    await client.wait_until_ready()

_presence_synced_since_connect = False

@tasks.loop(minutes=5)
async def update_streaming_presence():
    """Decorative status indicator, not a formal notification — approximate
    timing is fine. current_event_id is persisted so a restart doesn't lose
    track of an active presence that still needs reverting later, but the
    actual Discord presence itself resets on every fresh connection, so the
    first tick after each process start always re-applies it regardless of
    whether the DB value already matches — otherwise a restart during an
    active stream would leave the bot showing no presence at all until the
    underlying event happened to change."""
    global _presence_synced_since_connect
    try:
        live_events = get_events_currently_live()
        current_id = get_current_presence_event_id()

        if live_events:
            live_events.sort(key=lambda e: datetime.fromisoformat(e["start_time"]), reverse=True)
            chosen = live_events[0]
            if current_id != chosen["id"] or not _presence_synced_since_connect:
                set_current_presence_event_id(chosen["id"])
                title = resolve_heading_title(chosen)
                await client.change_presence(
                    activity=discord.Streaming(name=title, url=resolve_stream_link(chosen))
                )
                logger.info(f"Presence: now showing {title}")
        else:
            if current_id is not None or not _presence_synced_since_connect:
                set_current_presence_event_id(None)
                await client.change_presence(activity=None)
                logger.info("Presence: no live event")

        _presence_synced_since_connect = True
    except Exception:
        print("update_streaming_presence crashed:")
        print(traceback.format_exc())

@update_streaming_presence.before_loop
async def before_update_streaming_presence():
    await client.wait_until_ready()

client.run(DISCORD_TOKEN, log_handler=None)