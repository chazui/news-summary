"""Re-run rating, grouping and the report on a saved news.json.

Use it to compare prompt changes on the same stories. Feeds are not fetched and
the live data files are not touched. Run from the repo root:

    ./.conda/bin/python -m jobs.replay --input data/news.json
    ./.conda/bin/python -m jobs.replay --input data/news.json --now 2026-12-19T12:00
"""
import argparse
import json
from datetime import datetime
from pathlib import Path

START_DIR = Path.cwd()  # importing readnews (via job) changes the working directory

from jobs import job


def parse_args():
    parser = argparse.ArgumentParser(description="Re-run the report on a saved news.json.")
    parser.add_argument("--input", type=Path, default=job.DATA_DIR / "news.json")
    parser.add_argument("--out", type=Path, default=job.DATA_DIR / "replay")
    parser.add_argument("--now", type=datetime.fromisoformat,
                        help="time to simulate, US Eastern, e.g. 2026-12-17T08:00; stories published "
                             "later are left out (default: when the newest story was published)")
    args = parser.parse_args()
    args.input = (START_DIR / args.input).resolve()
    args.out = (START_DIR / args.out).resolve()
    if args.out in (job.DATA_DIR.resolve(), args.input.parent):
        parser.error("--out must not be the folder holding the live or input files")
    return args


def main():
    args = parse_args()
    stories = json.loads(args.input.read_text(encoding="utf-8"))
    # Drop the old ratings so they can't influence the new ones.
    entries = [{k: v for k, v in s.items() if k not in job.DEFAULT_RATING} for s in stories]

    if args.now:
        now = args.now if args.now.tzinfo else args.now.replace(tzinfo=job.EASTERN)
        entries = [e for e in entries if (job.published_at(e) or now) <= now]
    else:
        now = max(t for t in map(job.published_at, entries) if t)
    print(f"Replaying {len(entries)} of {len(stories)} stories as of "
          f"{now.astimezone(job.EASTERN):%a %d %b %Y %H:%M %Z} ({job.market_period(now)})")

    rated, picks, report = job.process(entries, now)
    job.write_data(json.dumps(rated, allow_nan=False), "news.json", args.out)
    job.write_data(json.dumps(picks, allow_nan=False, indent=2), "picks.json", args.out)
    job.write_data(json.dumps({"report": report}), "report.json", args.out)
    print(f"\n{report}")


if __name__ == "__main__":
    main()
