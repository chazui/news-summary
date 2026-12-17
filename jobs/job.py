import json
import os
import sys
from pathlib import Path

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

DEFAULT_RATING = {"priority": 0, "breadth": "none", "rationale": ""}

RATING_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "priority": {"type": "integer"},
            "breadth": {
                "type": "string",
                "enum": ["none", "company", "industry", "national", "global"],
            },
            "rationale": {"type": "string"},
        },
        "required": ["priority", "breadth", "rationale"],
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


def parse_ratings(text: str, expected: int) -> list[dict]:
    """Parse a rating array; raise ValueError unless it is a list of `expected` dicts."""
    ratings = json.loads(text)
    if not isinstance(ratings, list) or len(ratings) != expected:
        raise ValueError(f"expected list of {expected} ratings")
    if not all(isinstance(r, dict) for r in ratings):
        raise ValueError("ratings must be objects")
    return ratings


def rate_chunk(chunk: list[dict], system_prompt: str, retries: int = RATE_RETRIES) -> list[dict]:
    attempts = retries + 1
    for attempt in range(1, attempts + 1):
        try:
            text = generate(system_prompt, json.dumps(chunk), RATING_SCHEMA)
            print(f"RAW RESPONSE: {text[:300]}")
            return parse_ratings(text, len(chunk))
        except Exception as e:
            print(f"Rating attempt {attempt}/{attempts} failed: {e}")
    return [dict(DEFAULT_RATING) for _ in chunk]


def rate_all(entries: list[dict]) -> list[dict]:
    system_prompt = load_prompt("rate_entry")
    rated = []
    for i in range(0, len(entries), RATE_BATCH_SIZE):
        chunk = entries[i:i + RATE_BATCH_SIZE]
        print(f"Rating entries {i + 1}-{i + len(chunk)} of {len(entries)}...")
        for entry, rating in zip(chunk, rate_chunk(chunk, system_prompt)):
            rated.append({**entry, **DEFAULT_RATING, **rating})
    return rated


def sort_entries(entries: list[dict]) -> list[dict]:
    def key(x):
        try:
            return int(x.get("priority", 0))
        except (TypeError, ValueError):
            return 0
    return sorted(entries, key=key, reverse=True)


def summarize(entries: list[dict], top_n: int = 20) -> str:
    candidates = entries[:top_n]  # already sorted by priority descending
    if not candidates:
        return "No stories available for summarization."
    return generate(load_prompt("summarize"), json.dumps(candidates))


def write_data(data: str, name: str):
    """Atomically write to DATA_DIR so the API never reads a partial file."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DATA_DIR / f"{name}.tmp"
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, DATA_DIR / name)
    print(f"Wrote {DATA_DIR / name}")


def run():
    print("Fetching feeds...")
    raw_json = readnews.run()
    entries = json.loads(raw_json)

    print(f"Rating {len(entries)} entries...")
    rated = rate_all(entries)

    print("Sorting by priority...")
    sorted_entries = sort_entries(rated)

    print("Generating report...")
    report = summarize(sorted_entries)

    print("Writing data...")
    write_data(json.dumps(sorted_entries, allow_nan=False), "news.json")
    write_data(json.dumps({"report": report}), "report.json")

    print("Done.")


if __name__ == "__main__":
    run()
