"""Content-geometry translation registration for two ezdxf documents.

The registration is deliberately scoped to explicit source and target windows.  It
uses line geometry only, including linework exposed by transformed INSERT virtual
entities.  Candidate translations are voted from compatible segments and then
refined by a one-to-one target matching pass.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple


Point = Tuple[float, float]
BBox = Tuple[float, float, float, float]
Signature = Tuple[int, int, int]


@dataclass(frozen=True)
class _Segment:
    start: Point
    end: Point
    layer: str

    @property
    def vector(self) -> Point:
        return self.end[0] - self.start[0], self.end[1] - self.start[1]

    @property
    def length(self) -> float:
        dx, dy = self.vector
        return math.hypot(dx, dy)


def _point(value: Any) -> Point:
    return float(value.x), float(value.y)


def _finite_point(point: Point) -> bool:
    return math.isfinite(point[0]) and math.isfinite(point[1])


def _normalise_bbox(bbox: Optional[BBox]) -> Optional[BBox]:
    if bbox is None:
        return None
    try:
        values = tuple(float(value) for value in bbox)
    except (TypeError, ValueError):
        raise ValueError("bbox must contain four finite numbers")
    if len(values) != 4 or not all(math.isfinite(value) for value in values):
        raise ValueError("bbox must contain four finite numbers")
    return values  # type: ignore[return-value]


def _inside(point: Point, bbox: Optional[BBox]) -> bool:
    if bbox is None:
        return True
    x0, y0, x1, y1 = bbox
    lo_x, hi_x = sorted((float(x0), float(x1)))
    lo_y, hi_y = sorted((float(y0), float(y1)))
    return lo_x <= point[0] <= hi_x and lo_y <= point[1] <= hi_y


def _line_allowed(layer: str, layers: Optional[Set[str]]) -> bool:
    if layers is None or layer in layers:
        return True
    # Bound XREF blocks commonly retain the source layer as
    # ``xref-name$0$WALL``.  Match the explicit requested suffix while keeping
    # similarly named layers such as WALL-MOVE distinct.
    if "$0$" in layer and layer.rsplit("$0$", 1)[1] in layers:
        return True
    return False


def _canonical(start: Point, end: Point) -> Tuple[Point, Point]:
    return (start, end) if start <= end else (end, start)


def _segments_from_entity(
    entity: Any,
    inherited_layer: Optional[str] = None,
    issues: Optional[List[str]] = None,
) -> Iterable[Tuple[Point, Point, str]]:
    """Yield WCS XY line segments from one entity.

    INSERT entities are expanded with ``virtual_entities`` so insertion point,
    scale and rotation are already applied.  Layer ``0`` in a block inherits the
    INSERT layer, matching CAD display semantics.
    """
    entity_type = entity.dxftype()
    entity_layer = str(getattr(entity.dxf, "layer", "0"))
    effective_layer = inherited_layer if entity_layer == "0" and inherited_layer else entity_layer
    try:
        if entity_type == "INSERT":
            for virtual in entity.virtual_entities():
                yield from _segments_from_entity(virtual, effective_layer, issues)
            return
        if entity_type == "LINE":
            yield _point(entity.dxf.start), _point(entity.dxf.end), effective_layer
            return
        if entity_type in ("LWPOLYLINE", "POLYLINE"):
            # virtual_entities applies OCS, elevation, extrusion and bulge
            # transforms.  Registration intentionally consumes only straight LINE
            # pieces.  POLYLINE has a WCS vertex fallback for older ezdxf objects.
            try:
                virtual_lines = list(entity.virtual_entities())
                for virtual in virtual_lines:
                    if virtual.dxftype() == "LINE":
                        yield _point(virtual.dxf.start), _point(virtual.dxf.end), effective_layer
                return
            except Exception as exc:
                if issues is not None:
                    issues.append("%s virtual_entities: %s" % (entity_type, exc))
                if entity_type == "LWPOLYLINE":
                    return
                vertices = list(entity.vertices)
                points = [_point(vertex.dxf.location) for vertex in vertices]
                if getattr(entity, "is_closed", False) and points:
                    points.append(points[0])
                for first, second in zip(points, points[1:]):
                    yield first, second, effective_layer
            return
    except Exception:
        if issues is not None and entity_type in ("INSERT", "LINE", "LWPOLYLINE", "POLYLINE"):
            issues.append("%s extraction failed" % entity_type)
        return


def _collect(
    doc: Any,
    bbox: Optional[BBox],
    layers: Optional[Set[str]],
    issues: List[str],
) -> List[_Segment]:
    segments: List[_Segment] = []
    for entity in doc.modelspace():
        for start, end, layer in _segments_from_entity(entity, issues=issues):
            canonical_start, canonical_end = _canonical(start, end)
            if canonical_start == canonical_end:
                continue
            if not (_finite_point(canonical_start) and _finite_point(canonical_end)):
                issues.append("%s non-finite coordinates" % entity.dxftype())
                continue
            if not (_inside(canonical_start, bbox) and _inside(canonical_end, bbox)):
                continue
            if _line_allowed(layer, layers):
                segments.append(_Segment(canonical_start, canonical_end, layer))
    return segments


def _signature(segment: _Segment, scale: float) -> Signature:
    dx, dy = segment.vector
    return (
        int(round(dx / scale)),
        int(round(dy / scale)),
        int(round(segment.length / scale)),
    )


def _signature_neighbours(signature: Signature) -> Iterable[Signature]:
    # One cell of tolerance is enough because candidates are subsequently checked
    # with the exact endpoint residual.  Keeping this local avoids an O(N*M) scan.
    dx, dy, length = signature
    for ix in (-1, 0, 1):
        for iy in (-1, 0, 1):
            for il in (-1, 0, 1):
                yield dx + ix, dy + iy, length + il


def _residual(source: _Segment, target: _Segment, offset: Point) -> float:
    expected_start = source.start[0] + offset[0], source.start[1] + offset[1]
    expected_end = source.end[0] + offset[0], source.end[1] + offset[1]
    first = math.hypot(expected_start[0] - target.start[0], expected_start[1] - target.start[1])
    second = math.hypot(expected_end[0] - target.end[0], expected_end[1] - target.end[1])
    return max(first, second)


def _matches(
    source: Sequence[_Segment],
    target: Sequence[_Segment],
    target_spatial: Dict[Tuple[int, int], List[int]],
    offset: Point,
    tolerance: float,
) -> Tuple[List[float], int]:
    edges: List[Tuple[float, int, int]] = []
    for source_index, source_segment in enumerate(source):
        expected_start = source_segment.start[0] + offset[0], source_segment.start[1] + offset[1]
        center_cell = (math.floor(expected_start[0] / tolerance), math.floor(expected_start[1] / tolerance))
        seen_targets: Set[int] = set()
        for ix in (-1, 0, 1):
            for iy in (-1, 0, 1):
                key = center_cell[0] + ix, center_cell[1] + iy
                for target_index_value in target_spatial.get(key, ()):
                    if target_index_value in seen_targets:
                        continue
                    seen_targets.add(target_index_value)
                    target_segment = target[target_index_value]
                    residual = _residual(source_segment, target_segment, offset)
                    if residual <= tolerance:
                        edges.append((residual, source_index, target_index_value))

    # A target line can satisfy several coincident source lines.  Greedy matching
    # over the globally smallest residual gives a deterministic one-to-one count.
    edges.sort(key=lambda item: (item[0], item[1], item[2]))
    used_source: Set[int] = set()
    used_target: Set[int] = set()
    residuals: List[float] = []
    for residual, source_index, target_index_value in edges:
        if source_index in used_source or target_index_value in used_target:
            continue
        used_source.add(source_index)
        used_target.add(target_index_value)
        residuals.append(residual)
    return residuals, len(residuals)


def register_translation(
    source_doc: Any,
    target_doc: Any,
    source_bbox: Optional[BBox],
    target_bbox: Optional[BBox],
    *,
    layers: Optional[Iterable[str]] = None,
    tolerance: float = 1.0,
    min_matches: int = 3,
) -> Dict[str, Any]:
    """Register a source window against a target window by a 2D translation.

    ``offset`` is returned only for an unambiguous ``ok`` result.  Equal-scoring
    translations remain ``ambiguous`` and require an explicit caller decision.
    """
    try:
        tolerance = float(tolerance)
    except (TypeError, ValueError):
        raise ValueError("tolerance must be a finite positive number")
    if tolerance <= 0:
        raise ValueError("tolerance must be positive")
    if not math.isfinite(tolerance):
        raise ValueError("tolerance must be finite")
    if min_matches < 1:
        raise ValueError("min_matches must be at least 1")
    source_bbox = _normalise_bbox(source_bbox)
    target_bbox = _normalise_bbox(target_bbox)
    layer_set = None if layers is None else {str(layer) for layer in layers}
    extraction_issues: List[str] = []
    source = _collect(source_doc, source_bbox, layer_set, extraction_issues)
    target = _collect(target_doc, target_bbox, layer_set, extraction_issues)
    signature_scale = max(tolerance, 1e-9)
    target_index: Dict[Signature, List[int]] = defaultdict(list)
    target_spatial: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for index, segment in enumerate(target):
        target_index[_signature(segment, signature_scale)].append(index)
        target_spatial[(math.floor(segment.start[0] / tolerance), math.floor(segment.start[1] / tolerance))].append(index)

    # Each compatible source/target segment contributes one offset vote.  Keep
    # pair identities so duplicate geometry cannot inflate a single vote bucket.
    buckets: Dict[Tuple[int, int], List[Tuple[float, float, int, int]]] = defaultdict(list)
    seen_pairs: Set[Tuple[Tuple[int, int], int, int]] = set()
    source_groups: Dict[Signature, List[int]] = defaultdict(list)
    for source_index, source_segment in enumerate(source):
        source_groups[_signature(source_segment, signature_scale)].append(source_index)
    for source_signature, source_indices in source_groups.items():
        target_indices: List[int] = []
        seen_target_indices: Set[int] = set()
        for key in _signature_neighbours(source_signature):
            for target_index_value in target_index.get(key, ()):
                if target_index_value not in seen_target_indices:
                    seen_target_indices.add(target_index_value)
                    target_indices.append(target_index_value)
        if not target_indices:
            continue
        # Repeated architectural dimensions can create a Cartesian product of
        # thousands of lines.  Evenly sample source anchors while retaining all
        # target lines, which keeps the true translation represented without
        # allowing one common length to dominate memory/time.
        pair_budget = 32768
        source_limit = max(1, pair_budget // len(target_indices))
        source_limit = min(source_limit, len(source_indices))
        if source_limit < len(source_indices):
            positions = [int(i * (len(source_indices) - 1) / max(1, source_limit - 1)) for i in range(source_limit)]
            sampled_sources = [source_indices[position] for position in positions]
        else:
            sampled_sources = source_indices
        for source_index in sampled_sources:
            source_segment = source[source_index]
            for target_index_value in target_indices:
                target_segment = target[target_index_value]
                dx = target_segment.start[0] - source_segment.start[0]
                dy = target_segment.start[1] - source_segment.start[1]
                vote_key = (int(round(dx / signature_scale)), int(round(dy / signature_scale)))
                pair_key = (vote_key, source_index, target_index_value)
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                buckets[vote_key].append((dx, dy, source_index, target_index_value))

    # Adjacent vote cells can represent one noisy translation.  Merge those
    # cells before refining and retain only the strongest candidates.  This
    # bounds matching work on large floors while preserving genuinely distant
    # alternatives for ambiguity reporting.
    merged_votes: List[Tuple[float, float, List[Tuple[float, float, int, int]]]] = []
    ranked_buckets = sorted(buckets.values(), key=len, reverse=True)[:64]
    for votes in ranked_buckets:
        center_x = median(vote[0] for vote in votes)
        center_y = median(vote[1] for vote in votes)
        matching_bucket = None
        for index, existing in enumerate(merged_votes):
            existing_x, existing_y, existing_votes = existing
            if abs(center_x - existing_x) <= tolerance and abs(center_y - existing_y) <= tolerance:
                matching_bucket = index
                break
        if matching_bucket is None:
            merged_votes.append((center_x, center_y, list(votes)))
        else:
            existing_x, existing_y, existing_votes = merged_votes[matching_bucket]
            existing_votes.extend(votes)
            merged_votes[matching_bucket] = (
                median(vote[0] for vote in existing_votes),
                median(vote[1] for vote in existing_votes),
                existing_votes,
            )

    candidate_results: List[Dict[str, Any]] = []
    for _, _, votes in merged_votes[:32]:
        candidate_offset = (float(median(vote[0] for vote in votes)), float(median(vote[1] for vote in votes)))
        residuals, matches = _matches(
            source,
            target,
            target_spatial,
            candidate_offset,
            tolerance,
        )
        max_residual = max(residuals) if residuals else None
        rms_residual = math.sqrt(sum(value * value for value in residuals) / len(residuals)) if residuals else None
        candidate_results.append(
            {
                "offset": [candidate_offset[0], candidate_offset[1]],
                "matches": matches,
                "max_residual": max_residual,
                "rms_residual": rms_residual,
                "votes": len({(vote[2], vote[3]) for vote in votes}),
            }
        )

    candidate_results.sort(
        key=lambda candidate: (
            -int(candidate["matches"]),
            float(candidate["rms_residual"]) if candidate["rms_residual"] is not None else float("inf"),
            -int(candidate["votes"]),
        )
    )
    best = candidate_results[0] if candidate_results else None
    runner_up_matches = int(candidate_results[1]["matches"]) if len(candidate_results) > 1 else 0
    if best is None or int(best["matches"]) < min_matches:
        status = "insufficient"
        offset = None
        matches = int(best["matches"]) if best else 0
        max_residual = best["max_residual"] if best else None
        rms_residual = best["rms_residual"] if best else None
    elif runner_up_matches == int(best["matches"]):
        status = "ambiguous"
        offset = None
        matches = int(best["matches"])
        max_residual = best["max_residual"]
        rms_residual = best["rms_residual"]
    else:
        status = "ok"
        offset = [float(best["offset"][0]), float(best["offset"][1])]
        matches = int(best["matches"])
        max_residual = best["max_residual"]
        rms_residual = best["rms_residual"]

    return {
        "offset": offset,
        "matches": matches,
        "runner_up_matches": runner_up_matches,
        "max_residual": max_residual,
        "rms_residual": rms_residual,
        "status": status,
        "candidates": candidate_results,
        "unsupported": len(extraction_issues),
        "failures": extraction_issues[:20],
    }

