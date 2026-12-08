import json
import traceback
import discord
import sentry_sdk
from datetime import datetime
from discord.ext import tasks

from db import (
    get_event_by_zoho_uid,
    get_open_tracked_events,
    mark_thread_archived,
    get_threads_due_for_archive,
    get_threads_not_yet_due,
    get_events_due_for_morning_reminder,
    get_confirmed_roster,
    mark_reminder_sent,
    get_events_currently_live,
    get_current_presence_event_id,
    set_current_presence_event_id,
)
from zoho import get_upcoming_zoho_events
from bot import (
    client,
    logger,
    RSVP_CHANNEL_ID,
    MORNING_REMINDER_HOUR,
    post_rsvp_call,
    handle_event_edit,
    handle_event_cancellation,
    resolve_user,
    send_cast_reminder_dm,
    resolve_heading_title,
    resolve_stream_link,
)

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
                sentry_sdk.capture_exception()

        for event_row in get_open_tracked_events():
            if event_row["zoho_uid"] not in seen_uids:
                try:
                    print(f"Cancelled Zoho event: {json.dumps(dict(event_row), indent=2, default=str)}")
                    await handle_event_cancellation(channel, event_row)
                    changes += 1
                except Exception:
                    print(f"Failed to process cancellation for event uid={event_row['zoho_uid']}:")
                    print(traceback.format_exc())
                    sentry_sdk.capture_exception()

        if changes == 0:
            # Keep the heartbeat available for troubleshooting without filling
            # journald during normal INFO-level operation.
            logger.debug(f"Poll: {len(raw_events)} event(s) checked, no changes")
    except Exception:
        print("poll_zoho crashed:")
        print(traceback.format_exc())
        sentry_sdk.capture_exception()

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
                sentry_sdk.capture_exception()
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
                sentry_sdk.capture_exception()
    except Exception:
        print("archive_threads crashed:")
        print(traceback.format_exc())
        sentry_sdk.capture_exception()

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
                sentry_sdk.capture_exception()
    except Exception:
        print("send_morning_reminders crashed:")
        print(traceback.format_exc())
        sentry_sdk.capture_exception()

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
        sentry_sdk.capture_exception()

@update_streaming_presence.before_loop
async def before_update_streaming_presence():
    await client.wait_until_ready()
