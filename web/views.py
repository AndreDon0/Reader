import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates


ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo(os.getenv("READER_TIMEZONE", "Europe/Moscow"))
STATUSES = ("planning", "reading", "dropped", "completed")

templates = Jinja2Templates(directory=ROOT / "templates")
templates.env.globals.update(statuses=STATUSES)


def date_label(day):
    return f"{day:%b} {day.day}, {day.year}"


def relative_label(time):
    """Short '5 min' / '3 hours' style label; absolute date once beyond a month."""
    moment = time.astimezone(TZ)
    delta = (datetime.now(TZ) - moment).total_seconds()
    if delta < 60:
        return "just now"
    minutes = int(delta // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours = int(delta // 3600)
    if hours < 24:
        return f"{hours} hour" + ("s" if hours > 1 else "")
    days = int(delta // 86400)
    if days < 30:
        return f"{days} day" + ("s" if days > 1 else "")
    return date_label(moment)


templates.env.filters["read_date"] = lambda time: date_label(time.astimezone(TZ))
templates.env.filters["relative"] = relative_label


def render(request, name, status_code=200, **context):
    return templates.TemplateResponse(
        request, name + ".html", context, status_code=status_code, headers={"Cache-Control": "no-store"}
    )
