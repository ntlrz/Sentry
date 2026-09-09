from urllib.parse import quote


def make_google_calendar_link(title, start, end):
    fmt = "%Y%m%dT%H%M%SZ"
    dates = f"{start.strftime(fmt)}/{end.strftime(fmt)}"
    return f"https://calendar.google.com/calendar/render?action=TEMPLATE&text={quote(title)}&dates={dates}"


def make_ics_content(title, start, end):
    fmt = "%Y%m%dT%H%M%SZ"
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        f"SUMMARY:{title}\r\n"
        f"DTSTART:{start.strftime(fmt)}\r\n"
        f"DTEND:{end.strftime(fmt)}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )