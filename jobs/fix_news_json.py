"""Repair NaN values in existing data files without re-running the job.

Stories without a summary used to be saved as a bare NaN, which is not valid
JSON and made /v1/news return a 500. This replaces those values with "", as
the job now does. Safe to run repeatedly; files are only rewritten (after a
.bak copy is made) if something needs fixing.

Run from the repo root, while the job is not running:
    ./.conda/bin/python -m jobs.fix_news_json
"""
import json
import os
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()  # before importing datalog, which reads DATA_DIR

from jobs.datalog import DATA_DIR


def repair_json(text: str, separators=None) -> tuple[str, int]:
    """Return (text, number of values replaced); text is untouched if that is 0."""
    count = 0

    def blank(_constant):  # called only for bare NaN / Infinity / -Infinity
        nonlocal count
        count += 1
        return ""

    obj = json.loads(text, parse_constant=blank)
    if count:
        text = json.dumps(obj, separators=separators, allow_nan=False)
    return text, count


def replace_file(path: Path, tmp: Path, before: os.stat_result):
    """Back up path, then atomically swap in tmp, unless path changed meanwhile."""
    shutil.copymode(path, tmp)
    shutil.copy2(path, path.with_name(path.name + ".bak"))
    now = path.stat()
    if (now.st_size, now.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise RuntimeError(f"{path} changed during the repair (is the job running?); try again")
    os.replace(tmp, path)


def fix_news_logs(path: Path = DATA_DIR / "news_logs.jsonl") -> bool:
    """Fix every line of the log. Unparseable lines are kept as is and reported."""
    if not path.exists():
        print(f"{path}: not found, skipped")
        return False
    before = path.stat()
    tmp = path.with_name(path.name + ".fix.tmp")
    lines = values = bad = 0
    try:
        with open(path, encoding="utf-8", newline="\n") as src, \
                open(tmp, "w", encoding="utf-8", newline="\n") as dst:
            for number, line in enumerate(src, 1):
                if line.strip():
                    try:
                        fixed, count = repair_json(line, separators=(",", ":"))
                    except json.JSONDecodeError as e:
                        bad += 1
                        print(f"{path}:{number}: not parseable, left unchanged ({e})")
                    else:
                        if count:
                            line = fixed + ("\n" if line.endswith("\n") else "")
                            lines += 1
                            values += count
                dst.write(line)
        if values:
            replace_file(path, tmp, before)
    finally:
        tmp.unlink(missing_ok=True)
    print(f"{path}: fixed {values} value(s) on {lines} line(s)")
    return bad == 0


def fix_news_json(path: Path = DATA_DIR / "news.json") -> bool:
    """Fix the latest stories file served by the API."""
    if not path.exists():
        print(f"{path}: not found, skipped")
        return False
    before = path.stat()
    try:
        fixed, count = repair_json(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"{path}: not parseable, left unchanged ({e})")
        return False
    if count:
        tmp = path.with_name(path.name + ".fix.tmp")
        try:
            tmp.write_text(fixed, encoding="utf-8")
            replace_file(path, tmp, before)
        finally:
            tmp.unlink(missing_ok=True)
    print(f"{path}: fixed {count} value(s)")
    return True


def main() -> int:
    results = [fix_news_json(), fix_news_logs()]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
