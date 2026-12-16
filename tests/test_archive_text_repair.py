"""Historical encoding damage must be repaired without rewriting dated evidence."""
import json
from pathlib import Path
import tempfile
import unittest

from record_market_conditions import check_archive_text_bounds, load_archive, validate
from scripts.repair_corrupt_archive_text import COMMENT_14, FED_URL, correct_archive


def source(day, title, url, fields):
    return {"title": title, "url": url, "asOf": f"{day}T09:46:00-05:00", "fields": fields}


class ArchiveTextRepairTest(unittest.TestCase):
    def test_archive_is_loaded_as_utf8_on_windows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "archive.json"
            expected = {"version": 1, "days": {"2026-12-14": {"mcComment": "9:30–10:00 AM"}}}
            path.write_text(json.dumps(expected, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(load_archive(path), expected)

    def test_repairs_only_documented_text_and_preserves_history(self):
        day14, day15 = "2026-12-14", "2026-12-15"
        archive = {"version": 1, "days": {
            day14: {
                "recordedAt": f"{day14}T17:37:00-05:00",
                "values": {"mcComment": "After the Fed's Dec 9 quarter-point hike" + "Ã" * 4000,
                           "mcRebalance": "Confirmed"},
                "sources": [
                    source(day14, "Fed Dec 9 statement" + "Ã" * 300, FED_URL, ["mcComment"]),
                    source(day14, "Nasdaq announcement", "https://www.nasdaq.com/press-release/example",
                           ["mcComment", "mcRebalance"]),
                ],
            },
            day15: {
                "recordedAt": f"{day15}T17:37:00-05:00",
                "values": {"mcComment": "PPI was mixed; use the saved plan."},
                "sources": [
                    source(day15, "Fed Dec 9 statement" + "Ã" * 300, FED_URL, ["mcComment"]),
                ],
            },
        }}
        original_times = {day: archive["days"][day]["recordedAt"] for day in (day14, day15)}

        self.assertEqual(correct_archive(archive), 3)
        self.assertEqual(correct_archive(archive), 0)
        self.assertEqual(len(archive["days"]), 2)
        self.assertEqual(archive["days"][day14]["values"]["mcComment"], COMMENT_14)
        self.assertEqual(archive["days"][day15]["values"]["mcComment"], "PPI was mixed; use the saved plan.")
        for day in (day14, day15):
            self.assertEqual(archive["days"][day]["recordedAt"], original_times[day])
            self.assertEqual(archive["days"][day]["sources"][0]["asOf"], f"{day}T09:46:00-05:00")
            self.assertLessEqual(len(archive["days"][day]["sources"][0]["title"]), 180)
            validate({"date": day, **archive["days"][day]})
        check_archive_text_bounds(archive)

    def test_rejects_unrecognized_or_remaining_oversized_text(self):
        day = "2026-12-14"
        archive = {"days": {day: {
            "recordedAt": f"{day}T17:37:00-05:00",
            "values": {"mcComment": "Unknown prose" + "X" * 4000},
            "sources": [source(day, "Fed Dec 9 statement", FED_URL, ["mcComment"])],
        }}}
        with self.assertRaisesRegex(ValueError, "does not match"):
            correct_archive(archive)
        with self.assertRaisesRegex(ValueError, "mcComment"):
            check_archive_text_bounds(archive)


if __name__ == "__main__":
    unittest.main()
