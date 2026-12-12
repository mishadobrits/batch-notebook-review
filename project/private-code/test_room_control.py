#!/usr/bin/env python3

import tempfile
import unittest
from pathlib import Path

from room_control import ControlError, normalize_position, student_handle


class RoomControlTests(unittest.TestCase):
    def test_normalize_position_accepts_json_and_compact_form(self):
        self.assertEqual(
            normalize_position('{"logicalIndex": 4, "progress": 0.25}'),
            {"logicalIndex": 4, "progress": 0.25},
        )
        self.assertEqual(
            normalize_position("8:0.5"),
            {"logicalIndex": 8, "progress": 0.5},
        )

    def test_normalize_position_rejects_out_of_range_values(self):
        with self.assertRaises(ControlError):
            normalize_position('{"logicalIndex": -1}')
        with self.assertRaises(ControlError):
            normalize_position('{"logicalIndex": 1, "progress": 2}')

    def test_student_path_resolves_to_opaque_handle(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alice.ipynb"
            path.write_text("{}", encoding="utf-8")
            session = {
                "notebooks": [
                    {"role": "base", "path": str(Path(directory) / "base.ipynb")},
                    {"role": "student", "path": str(path), "submission_handle": "opaque-a"},
                ],
            }
            self.assertEqual(student_handle(session, str(path)), "opaque-a")
            with self.assertRaises(ControlError):
                student_handle(session, str(Path(directory) / "missing.ipynb"))


if __name__ == "__main__":
    unittest.main()
