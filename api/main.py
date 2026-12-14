import json
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

load_dotenv()

DATA_DIR = Path(os.environ.get("DATA_DIR", "data"))
FRONTEND_DIR = Path(os.environ.get("FRONTEND_DIR", Path(__file__).parent / "frontend"))
if not FRONTEND_DIR.is_dir():  # running from the repo checkout
    FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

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


@app.get("/v1/news")
def get_news():
    data = read_data("news.json")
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
