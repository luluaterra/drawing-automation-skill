import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from skillcore.room_assignment import assign_room


def room(location_id, polygon, floor="1F", name=""):
    return {"floor": floor, "location_id": location_id, "name": name, "polygon": polygon}


class RoomAssignmentTests(unittest.TestCase):
    def test_shared_base_plane_is_filtered_by_floor(self):
        rooms = [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]], "1F"),
                 room("B", [[0, 0], [10, 0], [10, 10], [0, 10]], "2F")]
        result = assign_room((5, 5), rooms, floor="1", wall_tolerance=1)
        self.assertEqual((result["status"], result["location_id"]), ("confirmed", "A"))

    def test_f1_matches_1f_and_range_floor_is_not_exact(self):
        rooms = [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]], "F1"),
                 room("RANGE", [[0, 0], [10, 0], [10, 10], [0, 10]], "1-2F")]
        result = assign_room((5, 5), rooms, floor="1F", wall_tolerance=1)
        self.assertEqual((result["status"], result["location_id"]), ("confirmed", "A"))
        range_only = assign_room((5, 5), [rooms[1]], floor="1F", wall_tolerance=1)
        self.assertEqual(range_only["reason"], "no_floor_match")

    def test_boundary_between_two_rooms_requires_review(self):
        rooms = [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]]),
                 room("B", [[10, 0], [20, 0], [20, 10], [10, 10]])]
        result = assign_room((10, 5), rooms, floor="1F", wall_tolerance=1)
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["location_id"], "")
        self.assertEqual([item["location_id"] for item in result["candidates"]], ["A", "B"])

    def test_thick_wall_point_is_review(self):
        rooms = [room("A", [[0, 0], [20, 0], [20, 10], [0, 10]])]
        result = assign_room((10, 5), rooms, floor="1F", wall_segments=[(9, -5, 9, 15)], wall_tolerance=2)
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["location_id"], "")

    def test_unknown_floor_is_rejected(self):
        result = assign_room((1, 1), [room("A", [[0, 0], [2, 0], [2, 2], [0, 2]])], floor="屋顶")
        self.assertEqual(result["reason"], "unknown_floor")
        self.assertEqual(result["status"], "unmatched")

    def test_invalid_geometry_is_rejected(self):
        result = assign_room((1, 1), [room("A", [[0, 0], [1, 1]])], floor="1F")
        self.assertEqual(result["reason"], "invalid_geometry")
        self.assertEqual(result["status"], "unmatched")

    def test_invalid_competing_room_blocks_confirmation(self):
        rooms = [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]]),
                 room("BROKEN", [[0, 0], [1, 1]])]
        result = assign_room((5, 5), rooms, floor="1F", wall_tolerance=1)
        self.assertEqual((result["status"], result["location_id"], result["reason"]),
                         ("review", "", "invalid_geometry"))

    def test_location_id_must_be_a_nonempty_string(self):
        for location_id in (None, True, 123, 1.5, "", " "):
            with self.subTest(location_id=location_id):
                result = assign_room(
                    (5, 5), [room(location_id, [[0, 0], [10, 0], [10, 10], [0, 10]])],
                    floor="1F", wall_tolerance=1,
                )
                self.assertEqual((result["status"], result["location_id"], result["reason"]),
                                 ("unmatched", "", "invalid_geometry"))

    def test_malformed_holes_are_invalid_geometry(self):
        for holes in (5, "invalid", {}):
            with self.subTest(holes=holes):
                polygon = {"outer": [[0, 0], [10, 0], [10, 10], [0, 10]], "holes": holes}
                result = assign_room((5, 5), [room("A", polygon)], floor="1F", wall_tolerance=1)
                self.assertEqual((result["status"], result["location_id"], result["reason"]),
                                 ("unmatched", "", "invalid_geometry"))

    def test_invalid_wall_segment_is_rejected(self):
        with self.assertRaises(ValueError):
            assign_room((5, 5), [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]])],
                        floor="1F", wall_segments=[[1, 2, 3]], wall_tolerance=1)

    def test_self_intersecting_and_external_hole_are_rejected(self):
        bowtie = room("X", [[0, 0], [10, 10], [0, 10], [10, 0]])
        external_hole = room("Y", {"outer": [[0, 0], [10, 0], [10, 10], [0, 10]],
                                    "holes": [[[11, 11], [12, 11], [12, 12], [11, 12]]]})
        for bad in (bowtie, external_hole):
            result = assign_room((5, 5), [bad], floor="1F", wall_tolerance=1)
            self.assertEqual((result["status"], result["reason"]), ("unmatched", "invalid_geometry"))

    def test_explicit_hint_selects_side_without_distant_jump(self):
        rooms = [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]]),
                 room("B", [[10, 0], [20, 0], [20, 10], [10, 10]])]
        result = assign_room((10, 5), rooms, floor="1F", wall_tolerance=1, side_hint=[1, 0])
        self.assertEqual((result["status"], result["location_id"]), ("confirmed", "B"))

    def test_side_hint_cannot_skip_a_narrow_adjacent_room(self):
        rooms = [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]]),
                 room("B", [[10, 0], [10.5, 0], [10.5, 10], [10, 10]]),
                 room("C", [[10.5, 0], [20, 0], [20, 10], [10.5, 10]])]
        result = assign_room((10, 5), rooms, floor="1F", wall_tolerance=1, side_hint=[1, 0])
        self.assertEqual((result["status"], result["location_id"]), ("review", ""))

    def test_walls_from_other_floor_do_not_override_room_match(self):
        rooms = [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]])]
        walls = {"2F": [[5, 0, 5, 10]], "1F": [[0, 0, 0, 10]]}
        result = assign_room((5, 5), rooms, floor="F1", wall_tolerance=1, wall_segments=walls)
        self.assertEqual((result["status"], result["location_id"]), ("confirmed", "A"))

    def test_zero_hint_is_rejected(self):
        result = assign_room((5, 5), [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]])], floor="1F", side_hint=[0, 0])
        self.assertEqual(result["reason"], "invalid_side_hint")


class AssignDeviceSpacesCliTests(unittest.TestCase):
    def test_cli_accepts_omitted_optional_direction_values(self):
        project = Path(__file__).resolve().parents[2]
        script = project / "scripts" / "assign_device_spaces.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rooms_path = root / "rooms.json"
            devices_path = root / "devices.csv"
            output_path = root / "out.csv"
            rooms_path.write_text(json.dumps({"rooms": [
                room("A", [[0, 0], [10, 0], [10, 10], [0, 10]])
            ]}), encoding="utf-8")
            devices_path.write_text("device_id,floor,x,y,side_x,side_y\nd1,1F,5,5\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(script), str(rooms_path), str(devices_path), str(output_path),
                 "--wall-tolerance", "1"],
                cwd=project, capture_output=True, text=True, encoding="utf-8",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with output_path.open(encoding="utf-8-sig", newline="") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual((row["status"], row["location_id"]), ("confirmed", "A"))
            self.assertEqual((row["side_x"], row["side_y"]), ("", ""))

    def test_cli_writes_csv_and_report(self):
        project = Path(__file__).resolve().parents[2]
        script = project / "scripts" / "assign_device_spaces.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rooms_path = root / "rooms.json"
            devices_path = root / "devices.csv"
            output_path = root / "out.csv"
            report_path = root / "report.json"
            rooms_path.write_text(json.dumps({"rooms": [room("A", [[0, 0], [10, 0], [10, 10], [0, 10]])]}, ensure_ascii=False), encoding="utf-8")
            devices_path.write_text("device_id,floor,x,y\nd1,1F,5,5\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(script), str(rooms_path), str(devices_path), str(output_path),
                 "--wall-tolerance", "1", "--report-json", str(report_path)],
                cwd=project, capture_output=True, text=True, encoding="utf-8",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with output_path.open(encoding="utf-8-sig", newline="") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual((row["status"], row["location_id"]), ("confirmed", "A"))
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(len(report["assignments"]), 1)


if __name__ == "__main__":
    unittest.main()
