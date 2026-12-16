#!/usr/bin/env python3
"""Repair two historical source labels and a briefing damaged by repeated encoding.

The dated facts and source links remain intact. This is deliberately narrow: an
unrecognized oversized field raises rather than being silently truncated.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "market-conditions.json"
sys.path.insert(0, str(ROOT))
from record_market_conditions import check_archive_text_bounds, validate

FED_URL = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm"
COMMENT_14 = (
    "After the Fed's Dec 9 quarter-point hike to 4.00%-4.25%, Tuesday's 8:30 AM "
    "New York PPI is the next inflation checkpoint; Wednesday's 8:30 AM retail "
    "sales tests demand. Either release may shift rate expectations, but neither "
    "determines NQ direction. Use today's saved 9:30-10:00 AM window only if price "
    "action is clean, and keep Tuesday's pre-release red restriction. Nasdaq "
    "announced index changes effective before Dec 21, not observed flows today."
)


def correct_archive(archive):
    corrected = 0
    entries = archive.get("days", {})
    day14 = entries.get("2026-12-14")
    if day14:
        comment = day14.get("values", {}).get("mcComment", "")
        if isinstance(comment, str) and len(comment) > 3000:
            if not comment.startswith("After the Fed's Dec 9 quarter-point hike"):
                raise ValueError("Dec 14 oversized comment does not match the documented corruption")
            day14["values"]["mcComment"] = COMMENT_14
            corrected += 1

    for day in ("2026-12-14", "2026-12-15"):
        entry = entries.get(day)
        if not entry:
            continue
        for source in entry.get("sources", []):
            if source.get("url") != FED_URL or len(str(source.get("title", ""))) <= 180:
                continue
            if not str(source["title"]).startswith("Fed Dec 9"):
                raise ValueError(f"{day}: oversized Fed title does not match the documented corruption")
            source["title"] = f"Federal Reserve Dec 9, 2026 FOMC statement; verified {day}"
            corrected += 1
        if corrected:
            validate({"date": day, **entry})

    check_archive_text_bounds(archive)
    if corrected:
        archive["updatedAt"] = datetime.now(timezone.utc).isoformat()
    return corrected


if __name__ == "__main__":
    archive = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    count = correct_archive(archive)
    if count:
        temp = ARCHIVE.with_suffix(".json.tmp")
        temp.write_text(json.dumps(archive, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temp.replace(ARCHIVE)
    print(f"Repaired {count} historical archive text fields")
