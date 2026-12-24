"""Conservative assignment of device points to room polygons.

The module deliberately keeps the geometry small and dependency free.  A point
on a room edge, or close to a wall, remains a review item unless an explicit
side vector can place a probe in exactly one nearby room.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

try:
    from scripts.floor_naming import norm_floor
except ImportError:  # pragma: no cover - cwd is scripts/
    from floor_naming import norm_floor


_EPS = 1e-9
_SINGLE_FLOOR = re.compile(r"^(?:B\d+|M\d+|-?\d+)$", re.I)


class _Room:
    __slots__ = ("index", "floor", "location_id", "name", "outer", "holes", "edges")

    def __init__(self, index: int, floor: str, location_id: str, name: str,
                 outer: list[tuple[float, float]], holes: list[list[tuple[float, float]]]):
        self.index = index
        self.floor = floor
        self.location_id = location_id
        self.name = name
        self.outer = outer
        self.holes = holes
        self.edges = _ring_edges(outer)
        for hole in holes:
            self.edges.extend(_ring_edges(hole))


def _finite_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _point(value: Any) -> tuple[float, float] | None:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) < 2:
        return None
    if not _finite_number(value[0]) or not _finite_number(value[1]):
        return None
    return float(value[0]), float(value[1])


def _ring(value: Any) -> list[tuple[float, float]] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    points = [_point(item) for item in value]
    if any(item is None for item in points):
        return None
    result = [item for item in points if item is not None]
    if len(result) >= 2 and result[0] == result[-1]:
        result.pop()
    if len(result) < 3 or abs(_signed_area(result)) <= _EPS or not _ring_is_simple(result):
        return None
    return result


def _signed_area(ring: Sequence[tuple[float, float]]) -> float:
    return sum(
        ring[i][0] * ring[(i + 1) % len(ring)][1]
        - ring[(i + 1) % len(ring)][0] * ring[i][1]
        for i in range(len(ring))
    ) / 2.0


def _ring_edges(ring: Sequence[tuple[float, float]]) -> list[tuple[float, float, float, float]]:
    return [
        (ring[i][0], ring[i][1], ring[(i + 1) % len(ring)][0], ring[(i + 1) % len(ring)][1])
        for i in range(len(ring))
    ]


def _cross(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a: tuple[float, float], b: tuple[float, float], p: tuple[float, float]) -> bool:
    return (min(a[0], b[0]) - _EPS <= p[0] <= max(a[0], b[0]) + _EPS and
            min(a[1], b[1]) - _EPS <= p[1] <= max(a[1], b[1]) + _EPS and
            abs(_cross(a, b, p)) <= _EPS)


def _edges_intersect(first: tuple[float, float, float, float],
                     second: tuple[float, float, float, float]) -> bool:
    a, b = (first[0], first[1]), (first[2], first[3])
    c, d = (second[0], second[1]), (second[2], second[3])
    ab_c, ab_d = _cross(a, b, c), _cross(a, b, d)
    cd_a, cd_b = _cross(c, d, a), _cross(c, d, b)
    if ((ab_c > _EPS and ab_d < -_EPS) or (ab_c < -_EPS and ab_d > _EPS)) and \
            ((cd_a > _EPS and cd_b < -_EPS) or (cd_a < -_EPS and cd_b > _EPS)):
        return True
    return (_on_segment(a, b, c) or _on_segment(a, b, d) or
            _on_segment(c, d, a) or _on_segment(c, d, b))


def _ring_is_simple(ring: Sequence[tuple[float, float]]) -> bool:
    edges = _ring_edges(ring)
    for first in range(len(edges)):
        for second in range(first + 1, len(edges)):
            if second in (first - 1, first + 1):
                continue
            if first == 0 and second == len(edges) - 1:
                continue
            if _edges_intersect(edges[first], edges[second]):
                return False
    return True


def _polygon_rings(value: Any) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]] | None:
    """Accept a plain ring, nested rings, or ``{'outer', 'holes'}``."""
    if isinstance(value, Mapping):
        outer_value = value.get("outer", value.get("shell"))
        outer = _ring(outer_value)
        if outer is None:
            return None
        holes_value = value.get("holes", ())
        if holes_value is None:
            holes_value = ()
        if not isinstance(holes_value, Sequence) or isinstance(holes_value, (str, bytes)):
            return None
        holes = []
        for hole_value in holes_value:
            hole = _ring(hole_value)
            if hole is None:
                return None
            holes.append(hole)
        return (outer, holes) if _valid_polygon_topology(outer, holes) else None
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    if not value:
        return None
    first = _point(value[0])
    if first is not None:
        outer = _ring(value)
        return (outer, []) if outer is not None and _valid_polygon_topology(outer, []) else None
    rings = [_ring(item) for item in value]
    if not rings or any(item is None for item in rings):
        return None
    holes = [item for item in rings[1:] if item is not None]
    return (rings[0], holes) if _valid_polygon_topology(rings[0], holes) else None


def _canonical_floor(value: Any) -> str:
    if value is None or not str(value).strip():
        return ""
    source = str(value).strip()
    if re.fullmatch(r"F\s*\d+", source, re.I):
        source = source[1:]
    result = norm_floor(source)
    return result if _SINGLE_FLOOR.match(result) else ""


def _rooms_for_floor(rooms: Iterable[Mapping[str, Any]], floor: Any) -> tuple[str, list[_Room], int]:
    wanted = _canonical_floor(floor)
    if not wanted:
        return "", [], 0
    selected: list[_Room] = []
    invalid = 0
    for index, raw in enumerate(rooms):
        if not isinstance(raw, Mapping):
            invalid += 1
            continue
        room_floor = _canonical_floor(raw.get("floor"))
        if room_floor != wanted:
            continue
        location_id = raw.get("location_id")
        if not isinstance(location_id, str) or not location_id.strip():
            invalid += 1
            continue
        location_id = location_id.strip()
        parsed = _polygon_rings(raw.get("polygon"))
        if parsed is None:
            invalid += 1
            continue
        outer, holes = parsed
        selected.append(_Room(index, wanted, location_id, str(raw.get("name", "")), outer, holes))
    return wanted, selected, invalid


def _segment_distance(point: tuple[float, float], segment: tuple[float, float, float, float]) -> float:
    px, py = point
    ax, ay, bx, by = segment
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= _EPS:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / length_sq
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _parse_segments(value: Any, wanted_floor: str) -> list[tuple[float, float, float, float]]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        outer_floor = value.get("floor")
        if outer_floor is not None:
            canonical_outer_floor = _canonical_floor(outer_floor)
            if not canonical_outer_floor:
                raise ValueError("invalid wall floor")
            if canonical_outer_floor != wanted_floor:
                return []
        if "segments" in value:
            value = value["segments"]
        elif "walls" in value:
            value = value["walls"]
        else:
            # Also accept a floor keyed object, for example
            # ``{"1F": [[x1, y1, x2, y2]], "2F": [...]}``.
            keyed = value.get(wanted_floor)
            if keyed is None:
                for key, candidate in value.items():
                    if _canonical_floor(key) == wanted_floor:
                        keyed = candidate
                        break
                    if not _canonical_floor(key):
                        raise ValueError("invalid wall floor key")
            value = keyed if keyed is not None else ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError("wall segments must be an array")
    result: list[tuple[float, float, float, float]] = []
    for item in value:
        if isinstance(item, Mapping):
            item_floor = item.get("floor")
            if item_floor is not None:
                canonical_item_floor = _canonical_floor(item_floor)
                if not canonical_item_floor:
                    raise ValueError("invalid wall segment floor")
                if canonical_item_floor != wanted_floor:
                    continue
            if "segments" in item:
                result.extend(_parse_segments(item["segments"], wanted_floor))
                continue
            if {"x1", "y1", "x2", "y2"}.issubset(item):
                raw = [item["x1"], item["y1"], item["x2"], item["y2"]]
            else:
                raise ValueError("wall segment object must contain x1/y1/x2/y2")
        else:
            raw = item
        if isinstance(raw, Sequence) and len(raw) == 2 and _point(raw[0]) and _point(raw[1]):
            a, b = _point(raw[0]), _point(raw[1])
            raw = [a[0], a[1], b[0], b[1]]  # type: ignore[index]
        if not isinstance(raw, Sequence) or len(raw) != 4 or not all(_finite_number(x) for x in raw):
            raise ValueError("wall segment must contain four finite coordinates")
        x1, y1, x2, y2 = (float(x) for x in raw)
        if math.hypot(x2 - x1, y2 - y1) <= _EPS:
            raise ValueError("wall segment must have nonzero length")
        result.append((x1, y1, x2, y2))
    return result


def _point_ring_state(point: tuple[float, float], ring: Sequence[tuple[float, float]]) -> tuple[bool, bool]:
    """Return (inside, boundary) for one ring."""
    x, y = point
    inside = False
    for ax, ay, bx, by in _ring_edges(ring):
        if _segment_distance(point, (ax, ay, bx, by)) <= _EPS:
            return True, True
        if (ay > y) != (by > y):
            cross_x = (bx - ax) * (y - ay) / (by - ay) + ax
            if x < cross_x:
                inside = not inside
    return inside, False


def _valid_polygon_topology(
    outer: Sequence[tuple[float, float]],
    holes: Sequence[Sequence[tuple[float, float]]],
) -> bool:
    """Reject self-intersections and holes outside or crossing the shell."""
    if not _ring_is_simple(outer):
        return False
    outer_edges = _ring_edges(outer)
    for hole_index, hole in enumerate(holes):
        if not _ring_is_simple(hole):
            return False
        for vertex in hole:
            inside, boundary = _point_ring_state(vertex, outer)
            if not inside or boundary:
                return False
        if any(_edges_intersect(edge, outer_edge)
               for edge in _ring_edges(hole) for outer_edge in outer_edges):
            return False
        for previous in holes[:hole_index]:
            if any(_edges_intersect(edge, previous_edge)
                   for edge in _ring_edges(hole) for previous_edge in _ring_edges(previous)):
                return False
            if _point_ring_state(hole[0], previous)[0] or _point_ring_state(previous[0], hole)[0]:
                return False
    return True


def _room_state(point: tuple[float, float], room: _Room) -> tuple[bool, bool]:
    outer_inside, outer_boundary = _point_ring_state(point, room.outer)
    if outer_boundary:
        return True, True
    if not outer_inside:
        return False, False
    for hole in room.holes:
        inside, boundary = _point_ring_state(point, hole)
        if boundary:
            return True, True
        if inside:
            return False, False
    return True, False


def _room_distance(point: tuple[float, float], room: _Room) -> float:
    return min(_segment_distance(point, edge) for edge in room.edges)


def _candidate(room: _Room, distance: float) -> dict[str, Any]:
    return {
        "location_id": room.location_id,
        "name": room.name,
        "floor": room.floor,
        "distance": round(float(distance), 9),
    }


def _ordered_candidates(rooms: Iterable[_Room], point: tuple[float, float]) -> list[dict[str, Any]]:
    candidates = [_candidate(room, _room_distance(point, room)) for room in rooms]
    candidates.sort(key=lambda item: (item["location_id"], item["name"], item["distance"]))
    return candidates


def _valid_hint(value: Any) -> tuple[float, float] | None:
    point = _point(value)
    if point is None:
        return None
    length = math.hypot(point[0], point[1])
    if length <= _EPS:
        return None
    return point[0] / length, point[1] / length


def assign_room(
    point: Sequence[float],
    rooms: Iterable[Mapping[str, Any]],
    *,
    floor: Any,
    wall_segments: Iterable[Any] = (),
    wall_tolerance: float = 100.0,
    side_hint: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Assign a point conservatively and return a serialisable result."""
    p = _point(point)
    if p is None:
        return {"status": "unmatched", "location_id": "", "candidates": [], "reason": "invalid_point"}
    try:
        tolerance = float(wall_tolerance)
    except (TypeError, ValueError):
        tolerance = -1.0
    if not math.isfinite(tolerance) or tolerance < 0:
        return {"status": "review", "location_id": "", "candidates": [], "reason": "invalid_wall_tolerance"}
    wanted, floor_rooms, invalid_count = _rooms_for_floor(rooms, floor)
    if not wanted:
        return {"status": "unmatched", "location_id": "", "candidates": [], "reason": "unknown_floor"}
    if not floor_rooms:
        reason = "invalid_geometry" if invalid_count else "no_floor_match"
        return {"status": "unmatched", "location_id": "", "candidates": [], "reason": reason}
    hint = None if side_hint is None else _valid_hint(side_hint)
    if side_hint is not None and hint is None:
        return {"status": "review", "location_id": "", "candidates": [], "reason": "invalid_side_hint"}
    segments = _parse_segments(wall_segments, wanted)
    wall_distance = min((_segment_distance(p, segment) for segment in segments), default=float("inf"))
    states = [_room_state(p, room) for room in floor_rooms]
    containing = [room for room, (inside, _boundary) in zip(floor_rooms, states) if inside]
    boundary = any(boundary for _inside, boundary in states)
    near_room_edge = min((_room_distance(p, room) for room in floor_rooms), default=float("inf")) <= tolerance + _EPS
    near_wall = wall_distance <= tolerance + _EPS
    needs_review = boundary or near_room_edge or near_wall or len(containing) != 1

    # A side hint is allowed to resolve only a nearby wall ambiguity.  The
    # original point must be no farther from the selected polygon than the
    # configured tolerance, preventing a jump across a distant room.
    if needs_review and hint is not None and not invalid_count:
        probe_epsilon = max(_EPS, 1e-6)
        probe = (p[0] + hint[0] * (tolerance + probe_epsilon),
                 p[1] + hint[1] * (tolerance + probe_epsilon))
        probe_hits = [room for room in floor_rooms if _room_state(probe, room) == (True, False)]
        nearby_hits = [room for room in probe_hits if _room_distance(p, room) <= tolerance + _EPS]
        if len(nearby_hits) == 1:
            selected = nearby_hits[0]
            # Exclude the starting boundary, then refuse probes that cross
            # another room.  A wide tolerance must not skip a narrow room.
            probe_path = (p[0] + hint[0] * probe_epsilon,
                          p[1] + hint[1] * probe_epsilon, probe[0], probe[1])
            crosses_other_room = any(
                _edges_intersect(probe_path, edge)
                for room in floor_rooms if room is not selected
                for edge in room.edges
            )
            if not crosses_other_room:
                return {
                    "status": "confirmed",
                    "location_id": selected.location_id,
                    "candidates": _ordered_candidates(nearby_hits, p),
                    "reason": "side_hint_selected",
                }

    candidate_rooms = [room for room in floor_rooms if _room_distance(p, room) <= tolerance + _EPS]
    if not needs_review and len(containing) == 1 and not invalid_count:
        selected = containing[0]
        return {
            "status": "confirmed",
            "location_id": selected.location_id,
            "candidates": _ordered_candidates([selected], p),
            "reason": "strict_room_match",
        }
    if not candidate_rooms and containing:
        candidate_rooms = containing
    candidates = _ordered_candidates(candidate_rooms, p)
    if invalid_count:
        return {"status": "review", "location_id": "", "candidates": candidates,
                "reason": "invalid_geometry"}
    if candidates:
        reason = "ambiguous_rooms" if len(candidates) > 1 else "boundary_or_wall"
        return {"status": "review", "location_id": "", "candidates": candidates, "reason": reason}
    return {"status": "unmatched", "location_id": "", "candidates": [], "reason": "outside_rooms"}

