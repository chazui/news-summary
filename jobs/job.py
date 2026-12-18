import html
import json
import os
import re
import sys
from datetime import datetime, time, timezone
from difflib import SequenceMatcher
from pathlib import Path
from zoneinfo import ZoneInfo

import ollama
from dotenv import load_dotenv

load_dotenv()

sys.path.append(str(Path(__file__).parent.parent))
from jobs import readnews

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:26b")
NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", 16384))
TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", 900))
RATE_BATCH_SIZE = int(os.environ.get("RATE_BATCH_SIZE", 15))
RATE_RETRIES = int(os.environ.get("RATE_RETRIES", 4))  # retries after the first attempt
DATA_DIR = Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parent.parent / "data")

# In the container prompts/ sits next to job.py; locally it is at the repo root.
_here = Path(__file__).parent
PROMPTS_DIR = _here / "prompts" if (_here / "prompts").is_dir() else _here.parent / "prompts"
FRONTEND_DIR = Path(os.environ.get("FRONTEND_DIR") or _here.resolve().parent / "frontend")
R2_ENV_VARS = ("CLOUDFLARE_S3_ENDPOINT", "CLOUDFLARE_ACCESS_KEY_ID", "CLOUDFLARE_SECRET")

EASTERN = ZoneInfo("America/New_York")
BREADTHS = ["none", "company", "industry", "national", "global"]
DIRECTIONS = ["positive", "negative", "mixed", "unclear"]

GROUP_CANDIDATES = 80   # top-rated stories considered for the report
REPORT_STORIES = 20     # stories the report is written from
MAX_PER_TOPIC = 2       # so one subject can't crowd out the rest
MARKET_MOVE_PLACES = 4  # weekday places held for stories about actual price moves

DEFAULT_RATING = {
    "priority": 0,
    "breadth": "none",
    "direction": "unclear",
    "market_move": False,
    "rationale": "",
}

# The model fills fields in this order: it identifies the story, then reasons, then scores.
RATING_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "title": {"type": "string"},
            "rationale": {"type": "string"},
            "direction": {"type": "string", "enum": DIRECTIONS},
            "breadth": {"type": "string", "enum": BREADTHS},
            "market_move": {"type": "boolean"},
            "priority": {"type": "integer"},
        },
        "required": ["id", "title", "rationale", "direction", "breadth", "market_move", "priority"],
    },
}

GROUP_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "topic": {"type": "string"},
            "ids": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["topic", "ids"],
    },
}

client = ollama.Client(host=OLLAMA_HOST, timeout=TIMEOUT)


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def generate(system: str, user: str, schema: dict | None = None) -> str:
    """Single non-streaming Ollama generate call; returns the response text."""
    response = client.generate(
        model=MODEL,
        system=system,
        prompt=user,
        format=schema,
        stream=False,
        think=False,
        options={"num_ctx": NUM_CTX, "temperature": 0.2},
    )
    return response["response"]


def title_match(a: str, b: str) -> float:
    """Similarity of two titles, 0 to 1, ignoring case and punctuation."""
    a, b = (re.sub(r"[^a-z0-9]+", " ", t.lower()).strip() for t in (a, b))
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= 20 and (a.startswith(b) or b.startswith(a)):
        return 0.99  # truncated copy
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def clean_rating(item) -> dict | None:
    """Return just the rating fields, or None if any is missing or invalid."""
    if not isinstance(item, dict):
        return None
    rating = {k: item.get(k) for k in DEFAULT_RATING}
    if (type(rating["priority"]) is not int
            or rating["breadth"] not in BREADTHS
            or rating["direction"] not in DIRECTIONS
            or type(rating["market_move"]) is not bool
            or not isinstance(rating["rationale"], str)):
        return None
    rating["priority"] = max(0, min(100, rating["priority"]))
    return rating


def parse_ratings(text: str, stories: dict[int, dict]) -> dict[int, dict]:
    """Return the valid ratings by story id.

    The model can shuffle its answers while still numbering them in order, so a
    rating counts only if the title it echoes matches the story with that id, and
    matches no other story in the batch better.
    """
    items = json.loads(text)
    if not isinstance(items, list):
        raise ValueError("expected a list of ratings")
    ratings = {}
    for item in items:
        rating = clean_rating(item)
        if rating is None:
            continue
        scores = {i: title_match(str(item.get("title", "")), str(story.get("title", "")))
                  for i, story in stories.items()}
        own = scores.get(item.get("id"), 0)
        if own >= 0.8 and own == max(scores.values()):
            ratings.setdefault(item["id"], rating)
    return ratings


def rate_chunk(chunk: list[dict], system_prompt: str, retries: int = RATE_RETRIES) -> list[dict]:
    """Rate a batch, retrying only the stories that did not get a valid rating."""
    pending = dict(enumerate(chunk, 1))
    ratings: dict[int, dict] = {}
    attempts = retries + 1
    for attempt in range(1, attempts + 1):
        items = [{"id": i, **{k: story.get(k, "") for k in ("published", "title", "summary")}}
                 for i, story in pending.items()]
        try:
            text = generate(system_prompt, json.dumps(items), RATING_SCHEMA)
            print(f"RAW RESPONSE: {text[:300]}")
            ratings.update(parse_ratings(text, pending))
        except Exception as e:
            print(f"Rating attempt {attempt}/{attempts} failed: {e}")
        pending = {i: story for i, story in pending.items() if i not in ratings}
        if not pending:
            break
        print(f"Rating attempt {attempt}/{attempts}: {len(pending)} of {len(chunk)} stories still unrated")
    return [ratings.get(i) or dict(DEFAULT_RATING) for i in range(1, len(chunk) + 1)]


def rate_all(entries: list[dict]) -> list[dict]:
    system_prompt = load_prompt("rate_entry")
    rated = []
    for i in range(0, len(entries), RATE_BATCH_SIZE):
        chunk = entries[i:i + RATE_BATCH_SIZE]
        print(f"Rating entries {i + 1}-{i + len(chunk)} of {len(entries)}...")
        for entry, rating in zip(chunk, rate_chunk(chunk, system_prompt)):
            rated.append({**entry, **rating})
    return rated


def published_at(entry: dict) -> datetime | None:
    try:
        return readnews._parse_published(entry)
    except (KeyError, TypeError, ValueError):
        return None


def sort_entries(entries: list[dict]) -> list[dict]:
    """Highest priority first; the newer story wins a tie."""
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(entries, key=lambda x: (x["priority"], published_at(x) or oldest), reverse=True)


def market_period(now: datetime) -> str:
    """Where `now` falls in the US stock trading week (holidays are not detected)."""
    now = now.astimezone(EASTERN)
    if now.weekday() >= 5:
        return "weekend"
    if now.time() < time(9, 30):
        return "pre_market"
    if now.time() < time(16, 0):
        return "open"
    return "after_close"


def group_topics(candidates: list[dict], retries: int = RATE_RETRIES) -> list[str]:
    """Return a topic for each story. Any story left ungrouped is its own topic."""
    topics: dict[int, str] = {}
    items = [{"id": i, "title": story.get("title", "")} for i, story in enumerate(candidates, 1)]
    for attempt in range(1, retries + 2):
        if not items:
            break
        try:
            groups = json.loads(generate(load_prompt("group_stories"), json.dumps(items), GROUP_SCHEMA))
            found: dict[int, str] = {}
            for group in groups:
                for i in group["ids"]:
                    if 1 <= i <= len(candidates):
                        found.setdefault(i, group["topic"].strip())
            if not found:
                raise ValueError("no stories were grouped")
            topics = found
            break
        except Exception as e:
            print(f"Grouping attempt {attempt}/{retries + 1} failed: {e}")
    return [topics.get(i) or story.get("title") or f"story {i}"
            for i, story in enumerate(candidates, 1)]


def pick_stories(candidates: list[dict], topics: list[str], period: str) -> list[dict]:
    """Choose the report's stories from candidates sorted by priority."""
    used: dict[str, int] = {}
    picked: list[int] = []

    def take(indexes, limit):
        for i in indexes:
            if len(picked) >= limit:
                return
            topic = topics[i].lower()
            if i not in picked and used.get(topic, 0) < MAX_PER_TOPIC:
                used[topic] = used.get(topic, 0) + 1
                picked.append(i)

    if period != "weekend":
        take([i for i, s in enumerate(candidates) if s["market_move"]], MARKET_MOVE_PLACES)
    take(range(len(candidates)), REPORT_STORIES)
    return [{**candidates[i], "topic": topics[i]} for i in sorted(picked)]


def summarize(picks: list[dict], now: datetime) -> str:
    if not picks:
        return "No stories available for summarization."

    def eastern(moment):
        return moment.astimezone(EASTERN).strftime("%a, %d %b %Y %H:%M %Z")

    stories = []
    for pick in picks:
        published = published_at(pick)
        story = {k: v for k, v in pick.items() if k != "category"}
        stories.append({**story, "published": eastern(published) if published else pick.get("published", "")})
    briefing = {"now": eastern(now), "market_period": market_period(now), "stories": stories}
    return generate(load_prompt("summarize"), json.dumps(briefing))


def process(entries: list[dict], now: datetime) -> tuple[list[dict], list[dict], str]:
    """Rate, sort, pick and summarize. Returns (all rated stories, report's stories, report)."""
    print(f"Rating {len(entries)} entries...")
    rated = sort_entries(rate_all(entries))

    print("Grouping stories by topic...")
    candidates = rated[:GROUP_CANDIDATES]
    picks = pick_stories(candidates, group_topics(candidates), market_period(now))
    for pick in picks:
        move = " [market move]" if pick["market_move"] else ""
        print(f"  P{pick['priority']} {pick['direction']}{move} | {pick['topic']} | {pick.get('title', '')}")

    print("Generating report...")
    return rated, picks, summarize(picks, now)


def write_data(data: str, name: str, directory: Path = DATA_DIR):
    """Atomically write to the data directory so the API never reads a partial file."""
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / f"{name}.tmp"
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, directory / name)
    print(f"Wrote {directory / name}")


BREADTH_CLASSES = {"global", "national", "industry", "company", "none"}


def simple_markdown(text: str) -> str:
    """Python copy of simpleMarkdown() in frontend/index.html; keep the two in step."""
    for pattern, repl in [
        (r"^#### (.+)$", r"<h4>\1</h4>"),
        (r"^### (.+)$", r"<h3>\1</h3>"),
        (r"^## (.+)$", r"<h2>\1</h2>"),
        (r"^# (.+)$", r"<h1>\1</h1>"),
    ]:
        text = re.sub(pattern, repl, text, flags=re.M)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*(.+?)\*", r"<em>\1</em>", text)
    text = re.sub(r"^- (.+)$", r"<li>\1</li>", text, flags=re.M)
    text = re.sub(r"(<li>[\s\S]+?</li>)(\n(?!<li>)|\Z)", r"<ul>\1</ul>", text)
    text = re.sub(r"\n{2,}", "</p><p>", text)
    return text.replace("\n", " ").strip()


def render_story(story: dict) -> str:
    """One story, in the markup renderStories() builds in frontend/index.html."""
    def esc(value) -> str:
        return html.escape(str(value), quote=True)

    breadth = story.get("breadth")
    badge = f"breadth-{breadth}" if breadth in BREADTH_CLASSES else "breadth-none"
    published = published_at(story)
    shown = (published.astimezone(EASTERN).strftime("%a, %d %b %Y %H:%M:%S %Z")
             if published else story.get("published") or "")
    priority = story.get("priority")
    rationale = story.get("rationale")
    return f"""
          <article>
          <div class="article-meta">
            <span class="priority-score">P{esc(priority if priority is not None else '--')}</span>
            <span class="breadth-badge {badge}">{esc(breadth or 'unknown')}</span>
          </div>
          <h3>{esc(story.get('title') or '')}</h3>
          <time>{esc(shown)}</time>
          <p class="summary">{esc(story.get('summary') or '')}</p>
          {f'<p class="rationale">{esc(rationale)}</p>' if rationale else ''}
          </article>"""


def render_html(stories: list[dict], report: str) -> str:
    """The frontend's Home view as a static page with no scripts."""
    page = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")

    def swap(old: str, new: str, count: int = 1) -> None:
        nonlocal page
        if page.count(old) != count:
            raise ValueError(f"frontend/index.html no longer contains {old!r}")
        page = page.replace(old, new)

    page = re.sub(r"\s*<script>.*?</script>", "", page, flags=re.S)
    page = re.sub(r'\s*<div id="nav-buttons">.*?</div>', "", page, flags=re.S)
    swap("padding-top: 7rem;", "padding-top: 4.5rem;")  # the navbar has no button row now

    swap('<div id="report-body" class="loading"><p>Loading report...</p></div>',
         f'<div id="report-body">{simple_markdown(report or "No report available.")}</div>')
    swap('<div id="news-status"></div>', f'<div id="news-status">{len(stories)} stories</div>')
    if stories:
        articles = f'<div id="news-container">{"".join(render_story(s) for s in stories)}\n        </div>'
    else:
        articles = '<div id="news-container" class="loading">No stories in this category.</div>'
    swap('<div id="news-container" class="loading">Loading stories...</div>', articles)
    return page


def publish_page() -> None:
    """Upload data/index.html to R2. Skipped when the credentials are not set."""
    missing = [name for name in R2_ENV_VARS if not os.environ.get(name)]
    if missing:
        print(f"Skipping R2 upload: {', '.join(missing)} not set")
        return
    try:
        from jobs import push_to_r2
        push_to_r2.push(DATA_DIR / "index.html")
    except Exception as e:
        print(f"R2 upload failed: {e}")


def run():
    print("Fetching feeds...")
    raw_json = readnews.run()
    entries = json.loads(raw_json)

    rated, _, report = process(entries, datetime.now(timezone.utc))

    print("Writing data...")
    write_data(json.dumps(rated, allow_nan=False), "news.json")
    write_data(json.dumps({"report": report}), "report.json")
    write_data(render_html(rated, report), "index.html")

    print("Uploading page...")
    publish_page()

    print("Done.")


if __name__ == "__main__":
    run()
