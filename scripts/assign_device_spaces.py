#!/usr/bin/env python3
"""Assign device CSV coordinates to room polygons from a JSON source."""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target
from skillcore.room_assignment import assign_room


def _load_json(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _float(value: str):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _write_json(path: Path, data, inputs: list[Path], output: Path) -> None:
    assert_distinct_paths([*inputs, output], path)
    with atomic_target(path) as temporary:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="按房间多边形保守分配设备位置")
    parser.add_argument("rooms_json", type=Path, help="JSON：{\"rooms\":[...]}")
    parser.add_argument("devices_csv", type=Path, help="CSV：device_id,floor,x,y[,side_x,side_y]")
    parser.add_argument("output_csv", type=Path)
    parser.add_argument("--walls-json", type=Path, help="JSON：{\"segments\":[[x1,y1,x2,y2],...]}")
    parser.add_argument("--wall-tolerance", type=float, default=100.0)
    parser.add_argument("--report-json", type=Path)
    args = parser.parse_args(argv)
    inputs = [args.rooms_json, args.devices_csv]
    if args.walls_json:
        inputs.append(args.walls_json)
    try:
        assert_distinct_paths(inputs, args.output_csv)
        if args.report_json:
            assert_distinct_paths([*inputs, args.output_csv], args.report_json)
        source = _load_json(args.rooms_json)
        if not isinstance(source, dict) or not isinstance(source.get("rooms"), list):
            raise ValueError("rooms JSON 必须包含 rooms 数组")
        walls = _load_json(args.walls_json) if args.walls_json else ()
        if args.walls_json and not isinstance(walls, (dict, list)):
            raise ValueError("walls JSON 必须是对象或数组")
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError, UnsafeOutputError) as exc:
        print(f"[X] 输入或路径错误：{exc}", file=sys.stderr)
        return 2

    rows = []
    report = []
    try:
        with args.devices_csv.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {"device_id", "floor", "x", "y"}
            if not required.issubset(reader.fieldnames or ()):
                missing = ",".join(sorted(required - set(reader.fieldnames or ())))
                raise ValueError(f"设备 CSV 缺少列：{missing}")
            input_fields = list(reader.fieldnames or ())
            for row in reader:
                x, y = _float(row.get("x", "")), _float(row.get("y", ""))
                hint = None
                side_x, side_y = row.get("side_x") or "", row.get("side_y") or ""
                if side_x.strip() or side_y.strip():
                    hint = [_float(side_x), _float(side_y)]
                result = assign_room((x, y), source["rooms"], floor=row.get("floor", ""),
                                     wall_segments=walls, wall_tolerance=args.wall_tolerance,
                                     side_hint=hint)
                output_row = dict(row)
                output_row.update({
                    "status": result["status"],
                    "location_id": result["location_id"],
                    "reason": result["reason"],
                    "candidates": json.dumps(result["candidates"], ensure_ascii=False, separators=(",", ":")),
                })
                rows.append(output_row)
                report.append({"device_id": row.get("device_id", ""), **result})
    except (OSError, ValueError, UnicodeError, csv.Error) as exc:
        print(f"[X] 设备 CSV 错误：{exc}", file=sys.stderr)
        return 2

    fields = list(rows[0].keys()) if rows else input_fields + ["status", "location_id", "reason", "candidates"]
    try:
        with atomic_target(args.output_csv) as temporary:
            with temporary.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
        if args.report_json:
            _write_json(args.report_json, {"assignments": report}, inputs, args.output_csv)
    except (OSError, UnsafeOutputError) as exc:
        print(f"[X] 输出失败：{exc}", file=sys.stderr)
        return 2
    print(f"已处理 {len(rows)} 台设备：{args.output_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

