import json
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

load_dotenv()

DATA_DIR = Path(os.environ.get("DATA_DIR", "data"))
FRONTEND_DIR = Path(os.environ.get("FRONTEND_DIR", Path(__file__).parent / "frontend"))
if not FRONTEND_DIR.is_dir():  # running from the repo checkout
    FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

# Stored timestamps are GMT; stories are displayed in US Eastern (EST/EDT).
PUBLISHED_FMT = "%a, %d %b %Y %H:%M:%S GMT"
DISPLAY_FMT = "%a, %d %b %Y %H:%M:%S %Z"
DISPLAY_TZ = ZoneInfo("America/New_York")

app = FastAPI()

# Cache parsed files keyed on mtime, so a new job run is picked up immediately.
_cache: dict[str, tuple[float, object]] = {}


def read_data(name: str):
    path = DATA_DIR / name
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        raise HTTPException(status_code=503, detail=f"{name} not yet available.")
    cached = _cache.get(name)
    if cached is None or cached[0] != mtime:
        cached = (mtime, json.loads(path.read_text(encoding="utf-8")))
        _cache[name] = cached
    return cached[1]


def to_eastern(published: str) -> str:
    """Convert a stored GMT timestamp to Eastern; return it as is if unparseable."""
    try:
        parsed = datetime.strptime(published, PUBLISHED_FMT)
    except (TypeError, ValueError):
        return published
    return parsed.replace(tzinfo=timezone.utc).astimezone(DISPLAY_TZ).strftime(DISPLAY_FMT)


@app.get("/v1/news")
def get_news():
    # Build new dicts: read_data returns the cached objects, which must stay in GMT.
    data = [{**story, "published": to_eastern(story.get("published", ""))}
            for story in read_data("news.json")]
    return {"status": "ok", "count": len(data), "data": data}


@app.get("/v1/report")
def get_report():
    data = read_data("report.json")
    return {"status": "ok", "report": data.get("report", "")}


@app.get("/v1/health")
def health():
    return {"status": "ok"}


@app.get("/")
def index():
    return FileResponse(FRONTEND_DIR / "index.html")
