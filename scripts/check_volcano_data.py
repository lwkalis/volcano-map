#!/usr/bin/env python3
"""Sanity-check a freshly built volcano-data.js before it replaces the committed one.

Usage:  python3 scripts/check_volcano_data.py NEW_FILE [OLD_FILE]

Exits 0 when every check passes, 1 when any check fails. The weekly workflow runs this
and only replaces volcano-data.js when it exits 0.

Checks:
  - the file parses and has an asOf date and a volcano list
  - at least MIN_VOLCANOES volcanoes
  - the count is within MAX_COUNT_CHANGE of the committed file (when OLD_FILE is given)
  - asOf is a valid date, not earlier than the committed file's asOf
  - every entry has the expected fields, valid coordinates, a unique number, and a known status
  - sleeping volcanoes are the majority, and erupting/waking counts are not implausibly large
"""
import datetime
import json
import sys
from collections import Counter
from pathlib import Path

MIN_VOLCANOES = 1000
MAX_COUNT_CHANGE = 0.05      # allow up to 5% more or fewer volcanoes than the committed snapshot
MAX_ERUPTING = 150
MAX_WAKING = 200
STATUSES = {"erupting", "waking", "sleeping"}
REQUIRED = ["n", "name", "country", "region", "lat", "lon", "elev", "type", "lastYear", "status", "history"]


def load(path):
    text = Path(path).read_text(encoding="utf-8")
    prefix = "window.VOLCANO_DATA = "
    if not text.startswith("// Generated") or prefix not in text:
        raise ValueError(f"{path}: not a generated volcano-data.js file")
    body = text[text.index(prefix) + len(prefix):].rstrip().rstrip(";")
    return json.loads(body)


def check(new_path, old_path=None):
    problems = []
    new = load(new_path)
    volcanoes = new.get("volcanoes")
    if not isinstance(volcanoes, list):
        return ["no volcano list"]
    count = len(volcanoes)
    print(f"new file: {count} volcanoes, asOf {new.get('asOf')}")

    if count < MIN_VOLCANOES:
        problems.append(f"only {count} volcanoes (expected at least {MIN_VOLCANOES})")

    try:
        as_of = datetime.date.fromisoformat(new.get("asOf", ""))
    except (TypeError, ValueError):
        as_of = None
        problems.append(f"asOf is not a date: {new.get('asOf')!r}")

    seen = set()
    counts = Counter()
    for i, v in enumerate(volcanoes):
        missing = [k for k in REQUIRED if k not in v]
        if missing:
            problems.append(f"entry {i} ({v.get('name')!r}) is missing {missing}")
            continue
        if v["n"] in seen:
            problems.append(f"duplicate volcano number {v['n']} ({v['name']!r})")
        seen.add(v["n"])
        if not (-90 <= float(v["lat"]) <= 90 and -180 <= float(v["lon"]) <= 180):
            problems.append(f"bad coordinates for {v['name']!r}: {v['lat']}, {v['lon']}")
        if v["status"] not in STATUSES:
            problems.append(f"unknown status {v['status']!r} for {v['name']!r}")
        counts[v["status"]] += 1

    print("status counts:", dict(counts))
    if count and counts["sleeping"] * 2 <= count:
        problems.append(f"sleeping is not the majority ({counts['sleeping']} of {count})")
    if counts["erupting"] > MAX_ERUPTING:
        problems.append(f"{counts['erupting']} erupting is implausibly high (limit {MAX_ERUPTING})")
    if counts["waking"] > MAX_WAKING:
        problems.append(f"{counts['waking']} waking is implausibly high (limit {MAX_WAKING})")

    if old_path:
        old = load(old_path)
        old_count = len(old["volcanoes"])
        change = abs(count - old_count) / old_count
        print(f"committed file: {old_count} volcanoes, asOf {old.get('asOf')}; change {change:.1%}")
        if change > MAX_COUNT_CHANGE:
            problems.append(f"count changed by {change:.1%} (limit {MAX_COUNT_CHANGE:.0%}): {old_count} to {count}")
        try:
            old_as_of = datetime.date.fromisoformat(old.get("asOf", ""))
            if as_of and as_of < old_as_of:
                problems.append(f"asOf {as_of} is earlier than the committed {old_as_of}")
        except (TypeError, ValueError):
            pass
    return problems


def main(argv):
    if len(argv) not in (2, 3):
        print(__doc__)
        return 2
    problems = check(argv[1], argv[2] if len(argv) == 3 else None)
    if problems:
        print("CHECKS FAILED:")
        for p in problems:
            print("  -", p)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
