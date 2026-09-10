import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

DB_PATH = "firesidecasts.db"

DM_RESPONSES = ("✅", "👀")
EASTERN = ZoneInfo("America/New_York")


def init_db():
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                zoho_uid TEXT UNIQUE,
                message_id INTEGER UNIQUE NOT NULL,
                title TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                last_modified_time TEXT,
                status TEXT NOT NULL DEFAULT 'scheduled',
                thread_id INTEGER,
                reference_message_id INTEGER,
                archive_at TEXT,
                thread_archived INTEGER NOT NULL DEFAULT 0,
                thumbnail_url TEXT,
                organizer TEXT,
                producer_discord_id INTEGER,
                discord_event_id INTEGER,
                announced_at TEXT,
                announcement_message_id INTEGER,
                reminder_sent_at TEXT,
                production_notes TEXT,
                production_notes_in_youtube INTEGER NOT NULL DEFAULT 0,
                description_message_id INTEGER,
                match_division TEXT,
                team_a TEXT,
                team_b TEXT,
                match_link TEXT,
                stream_link TEXT,
                team_a_roster TEXT,
                team_b_roster TEXT,
                match_maps TEXT,
                match_vetoes TEXT,
                reference_links TEXT,
                crew_notice_message_id INTEGER,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        existing_columns = {row[1] for row in conn.execute("PRAGMA table_info(events)")}
        if "last_modified_time" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN last_modified_time TEXT")
        if "status" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN status TEXT NOT NULL DEFAULT 'scheduled'")
        if "thread_id" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN thread_id INTEGER")
        if "reference_message_id" not in existing_columns:
            if "roster_message_id" in existing_columns:
                conn.execute("ALTER TABLE events RENAME COLUMN roster_message_id TO reference_message_id")
            else:
                conn.execute("ALTER TABLE events ADD COLUMN reference_message_id INTEGER")
        if "archive_at" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN archive_at TEXT")
        if "thread_archived" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN thread_archived INTEGER NOT NULL DEFAULT 0")
        if "thumbnail_url" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN thumbnail_url TEXT")
        if "organizer" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN organizer TEXT")
        if "producer_discord_id" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN producer_discord_id INTEGER")
        if "discord_event_id" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN discord_event_id INTEGER")
        if "announce_offset_minutes" in existing_columns:
            conn.execute("ALTER TABLE events DROP COLUMN announce_offset_minutes")
        if "announced_at" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN announced_at TEXT")
        if "announcement_message_id" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN announcement_message_id INTEGER")
        if "reminder_sent_at" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN reminder_sent_at TEXT")
        if "production_notes" not in existing_columns:
            if "youtube_description" in existing_columns:
                conn.execute("ALTER TABLE events RENAME COLUMN youtube_description TO production_notes")
            else:
                conn.execute("ALTER TABLE events ADD COLUMN production_notes TEXT")
        if "production_notes_in_youtube" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN production_notes_in_youtube INTEGER NOT NULL DEFAULT 0")
        if "description_message_id" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN description_message_id INTEGER")
        if "logs_message_id" in existing_columns:
            conn.execute("ALTER TABLE events DROP COLUMN logs_message_id")
        if "match_division" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN match_division TEXT")
        if "team_a" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN team_a TEXT")
        if "team_b" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN team_b TEXT")
        if "match_link" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN match_link TEXT")
        if "stream_link" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN stream_link TEXT")
        if "team_a_roster" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN team_a_roster TEXT")
        if "team_b_roster" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN team_b_roster TEXT")
        if "match_maps" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN match_maps TEXT")
        if "match_vetoes" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN match_vetoes TEXT")
        if "reference_links" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN reference_links TEXT")
        if "crew_notice_message_id" not in existing_columns:
            conn.execute("ALTER TABLE events ADD COLUMN crew_notice_message_id INTEGER")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS rsvps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL REFERENCES events(id),
                discord_user_id INTEGER NOT NULL,
                response TEXT NOT NULL,
                notified_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(event_id, discord_user_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS description_footer (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                footer_text TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS event_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL REFERENCES events(id),
                map_name TEXT NOT NULL,
                logs_url TEXT NOT NULL,
                added_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(event_id, map_name)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_presence (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                current_event_id INTEGER
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS crew_notice (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                notice_text TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.commit()


def upsert_event(zoho_uid, message_id, title, start_time, end_time, last_modified_time):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("""
            INSERT INTO events (zoho_uid, message_id, title, start_time, end_time, last_modified_time)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO NOTHING
        """, (zoho_uid, message_id, title, start_time.isoformat(), end_time.isoformat(), last_modified_time))
        conn.commit()
        row = conn.execute("SELECT id FROM events WHERE message_id = ?", (message_id,)).fetchone()
        return row[0]


def update_event(event_id, message_id, title, start_time, end_time, last_modified_time):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("""
            UPDATE events
            SET message_id = ?, title = ?, start_time = ?, end_time = ?, last_modified_time = ?
            WHERE id = ?
        """, (message_id, title, start_time.isoformat(), end_time.isoformat(), last_modified_time, event_id))
        conn.commit()


def mark_event_cancelled(event_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET status = 'cancelled' WHERE id = ?", (event_id,))
        conn.commit()


def get_event_by_message_id(message_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM events WHERE message_id = ?", (message_id,)).fetchone()
        return dict(row) if row else None


def get_event_by_zoho_uid(zoho_uid):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM events WHERE zoho_uid = ?", (zoho_uid,)).fetchone()
        return dict(row) if row else None


def get_event_by_id(event_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return dict(row) if row else None


def get_event_by_thread_id(thread_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM events WHERE thread_id = ?", (thread_id,)).fetchone()
        return dict(row) if row else None


def set_thumbnail_url(event_id, thumbnail_url):
    """thumbnail_url may be None to reset the RSVP message back to the default logo."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET thumbnail_url = ? WHERE id = ?", (thumbnail_url, event_id))
        conn.commit()


def set_organizer(event_id, organizer):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET organizer = ? WHERE id = ?", (organizer, event_id))
        conn.commit()


def set_producer(event_id, discord_user_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET producer_discord_id = ? WHERE id = ?", (discord_user_id, event_id))
        conn.commit()


def clear_producer(event_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET producer_discord_id = NULL WHERE id = ?", (event_id,))
        conn.commit()


def set_discord_event_id(event_id, discord_event_id):
    """discord_event_id may be None to clear it (e.g. on producer release)."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET discord_event_id = ? WHERE id = ?", (discord_event_id, event_id))
        conn.commit()


def mark_announced(event_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "UPDATE events SET announced_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), event_id),
        )
        conn.commit()


def set_announcement_message_id(event_id, message_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET announcement_message_id = ? WHERE id = ?", (message_id, event_id))
        conn.commit()


def mark_reminder_sent(event_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "UPDATE events SET reminder_sent_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), event_id),
        )
        conn.commit()


def get_events_due_for_morning_reminder(reminder_hour):
    """Scheduled events not yet reminded whose stream-day, in America/New_York
    (DST-aware), is today and it's currently at or past reminder_hour:00
    Eastern. Also guards against firing retroactively/immediately for a
    stream first tracked (created_at) after the window already opened today
    — e.g. a same-day evening stream added to Zoho mid-afternoon — since this
    is meant as a morning-planning nudge, not a catch-up notice."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM events WHERE status = 'scheduled' AND reminder_sent_at IS NULL"
        ).fetchall()
    now_eastern = datetime.now(EASTERN)
    if now_eastern.hour < reminder_hour:
        return []
    window_open = now_eastern.replace(hour=reminder_hour, minute=0, second=0, microsecond=0)

    due = []
    for row in rows:
        start_eastern = datetime.fromisoformat(row["start_time"]).astimezone(EASTERN)
        if start_eastern.date() != now_eastern.date():
            continue
        created_at_eastern = datetime.fromisoformat(row["created_at"]).replace(tzinfo=timezone.utc).astimezone(EASTERN)
        if created_at_eastern >= window_open:
            continue  # only started being tracked after the window opened — no retroactive fire
        due.append(dict(row))
    return due


def get_open_tracked_events():
    """Events still marked scheduled whose start time hasn't passed yet — the
    comparison set for cancellation detection. Past events are excluded since
    aging out of the poll's date range because they already happened is
    normal, not a cancellation."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM events WHERE status = 'scheduled'").fetchall()
    now = datetime.now(timezone.utc)
    return [dict(row) for row in rows if datetime.fromisoformat(row["start_time"]) > now]


def record_rsvp(event_id, discord_user_id, response):
    """Returns the user's previous response for this event, or None if this is their first."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        existing = conn.execute(
            "SELECT response FROM rsvps WHERE event_id = ? AND discord_user_id = ?",
            (event_id, discord_user_id),
        ).fetchone()
        previous = existing[0] if existing else None
        if existing:
            conn.execute(
                "UPDATE rsvps SET response = ? WHERE event_id = ? AND discord_user_id = ?",
                (response, event_id, discord_user_id),
            )
        else:
            conn.execute(
                "INSERT INTO rsvps (event_id, discord_user_id, response) VALUES (?, ?, ?)",
                (event_id, discord_user_id, response),
            )
        conn.commit()
        return previous


def get_notifiable_rsvps(event_id):
    """discord_user_ids who reacted ✅ or 👀 — the DM-worthy set for edit/cancel notices."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        rows = conn.execute(
            f"SELECT discord_user_id FROM rsvps WHERE event_id = ? AND response IN ({','.join('?' * len(DM_RESPONSES))})",
            (event_id, *DM_RESPONSES),
        ).fetchall()
        return [row[0] for row in rows]


def clear_confirmed_rsvps(event_id):
    """Deletes ✅/👀 rsvps for this event so a fresh reaction on the replacement
    message reads as new. Leaves ❌ rows alone — those users already said
    they're unavailable."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            f"DELETE FROM rsvps WHERE event_id = ? AND response IN ({','.join('?' * len(DM_RESPONSES))})",
            (event_id, *DM_RESPONSES),
        )
        conn.commit()


def clear_rsvp(event_id, discord_user_id):
    """Deletes a user's rsvp row entirely — used when a reaction is removed,
    putting them back to 'no response' rather than any particular emoji state."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "DELETE FROM rsvps WHERE event_id = ? AND discord_user_id = ?",
            (event_id, discord_user_id),
        )
        conn.commit()


def get_rsvp_counts(event_id):
    """Counts of each RSVP response (✅/👀/❌) for this event, for the live
    counts line on the RSVP message."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        rows = conn.execute(
            "SELECT response, COUNT(*) FROM rsvps WHERE event_id = ? GROUP BY response",
            (event_id,),
        ).fetchall()
    counts = {"✅": 0, "👀": 0, "❌": 0}
    for response, count in rows:
        if response in counts:
            counts[response] = count
    return counts


def get_confirmed_roster(event_id):
    """discord_user_ids currently confirmed for this event, grouped by response (✅/👀 only)."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        rows = conn.execute(
            f"SELECT response, discord_user_id FROM rsvps WHERE event_id = ? AND response IN ({','.join('?' * len(DM_RESPONSES))})",
            (event_id, *DM_RESPONSES),
        ).fetchall()
    roster = {response: [] for response in DM_RESPONSES}
    for response, discord_user_id in rows:
        roster[response].append(discord_user_id)
    return roster


def set_thread_info(event_id, thread_id, reference_message_id, archive_at):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("""
            UPDATE events
            SET thread_id = ?, reference_message_id = ?, archive_at = ?, thread_archived = 0
            WHERE id = ?
        """, (thread_id, reference_message_id, archive_at.isoformat(), event_id))
        conn.commit()


def set_reference_message_id(event_id, message_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET reference_message_id = ? WHERE id = ?", (message_id, event_id))
        conn.commit()


def update_archive_at(event_id, archive_at):
    """Recomputes archive_at for a rescheduled event and re-opens the archive
    decision — a thread archived under the old date shouldn't stay archived
    against a new one."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "UPDATE events SET archive_at = ?, thread_archived = 0 WHERE id = ?",
            (archive_at.isoformat(), event_id),
        )
        conn.commit()


def mark_thread_archived(event_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET thread_archived = 1 WHERE id = ?", (event_id,))
        conn.commit()


def get_threads_due_for_archive():
    """Tracked threads whose archive_at (event end + 3 days) has passed and
    that we haven't archived yet."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM events WHERE thread_archived = 0 AND thread_id IS NOT NULL AND archive_at IS NOT NULL"
        ).fetchall()
    now = datetime.now(timezone.utc)
    return [dict(row) for row in rows if datetime.fromisoformat(row["archive_at"]) <= now]


def get_threads_not_yet_due():
    """Tracked threads whose archive_at is still in the future — checked each
    archive cycle for premature native archiving by Discord's own idle timer."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM events WHERE thread_archived = 0 AND thread_id IS NOT NULL AND archive_at IS NOT NULL"
        ).fetchall()
    now = datetime.now(timezone.utc)
    return [dict(row) for row in rows if datetime.fromisoformat(row["archive_at"]) > now]


def set_production_notes(event_id, text, include_in_youtube):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "UPDATE events SET production_notes = ?, production_notes_in_youtube = ? WHERE id = ?",
            (text, 1 if include_in_youtube else 0, event_id),
        )
        conn.commit()


def set_description_message_id(event_id, message_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET description_message_id = ? WHERE id = ?", (message_id, event_id))
        conn.commit()


def get_description_footer():
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute("SELECT footer_text FROM description_footer WHERE id = 1").fetchone()
        return row[0] if row else ""


def set_description_footer(text):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "INSERT INTO description_footer (id, footer_text) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET footer_text = excluded.footer_text",
            (text,),
        )
        conn.commit()


def get_crew_notice():
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute("SELECT notice_text FROM crew_notice WHERE id = 1").fetchone()
        return row[0] if row else ""


def set_crew_notice(text):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "INSERT INTO crew_notice (id, notice_text) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET notice_text = excluded.notice_text",
            (text,),
        )
        conn.commit()


def set_crew_notice_message_id(event_id, message_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET crew_notice_message_id = ? WHERE id = ?", (message_id, event_id))
        conn.commit()



def upsert_event_log(event_id, map_name, logs_url):
    """Re-adding the same map's log overwrites the previous entry (and bumps
    added_at) rather than duplicating."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("""
            INSERT INTO event_logs (event_id, map_name, logs_url)
            VALUES (?, ?, ?)
            ON CONFLICT(event_id, map_name) DO UPDATE SET logs_url = excluded.logs_url, added_at = datetime('now')
        """, (event_id, map_name, logs_url))
        conn.commit()


def set_match_info(event_id, division, team_a, team_b, match_link, stream_link):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "UPDATE events SET match_division = ?, team_a = ?, team_b = ?, match_link = ?, stream_link = ? WHERE id = ?",
            (division, team_a, team_b, match_link, stream_link, event_id),
        )
        conn.commit()


def set_match_maps(event_id, match_maps, match_vetoes):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "UPDATE events SET match_maps = ?, match_vetoes = ? WHERE id = ?",
            (match_maps, match_vetoes, event_id),
        )
        conn.commit()


def set_reference_links(event_id, reference_links):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE events SET reference_links = ? WHERE id = ?", (reference_links, event_id))
        conn.commit()


def set_team_rosters(event_id, team_a_roster, team_b_roster):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "UPDATE events SET team_a_roster = ?, team_b_roster = ? WHERE id = ?",
            (team_a_roster, team_b_roster, event_id),
        )
        conn.commit()


def get_event_logs(event_id):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        rows = conn.execute(
            "SELECT map_name, logs_url FROM event_logs WHERE event_id = ? ORDER BY added_at ASC",
            (event_id,),
        ).fetchall()
        return [{"map_name": row[0], "logs_url": row[1]} for row in rows]


def get_events_currently_live():
    """Scheduled events whose window (start_time..end_time) contains right
    now — the candidate set for the bot's Streaming presence. Approximate
    by design; this is a decorative indicator, not a formal notification."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM events WHERE status = 'scheduled'").fetchall()
    now = datetime.now(timezone.utc)
    return [
        dict(row) for row in rows
        if datetime.fromisoformat(row["start_time"]) <= now <= datetime.fromisoformat(row["end_time"])
    ]


def get_current_presence_event_id():
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute("SELECT current_event_id FROM bot_presence WHERE id = 1").fetchone()
        return row[0] if row else None


def set_current_presence_event_id(event_id):
    """event_id may be None to clear the presence record."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            "INSERT INTO bot_presence (id, current_event_id) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET current_event_id = excluded.current_event_id",
            (event_id,),
        )
        conn.commit()
