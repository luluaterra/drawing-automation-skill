"""Byte-preserving DXF merge helpers.

The normal :mod:`ezdxf` writer is intentionally not used for the baseline
records in this module.  A prepared source drawing can contain records that
ezdxf does not understand, and rewriting such a drawing would silently lose
those records.  The serialized drawing is treated as a source of *new*
records, while records already present in the prepared source are copied from
the source bytes in their original order.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Sequence


class RawDxfError(RuntimeError):
    """Raised when a raw baseline cannot be merged without data loss."""


@dataclass(frozen=True)
class _Pair:
    code: int
    value: str
    start: int
    end: int
    value_start: int
    value_end: int


@dataclass(frozen=True)
class _Record:
    section: str
    kind: str
    handle: str | None
    raw: bytes
    pairs: tuple[tuple[int, str], ...]

    @property
    def key(self) -> str | None:
        return self.handle


@dataclass(frozen=True)
class _Section:
    name: str
    raw: bytes
    start: int
    end: int
    name_pair: _Pair
    endsec_pair: _Pair
    records: tuple[_Record, ...]
    pairs: tuple[_Pair, ...]


@dataclass(frozen=True)
class _Document:
    path: Path
    data: bytes
    pairs: tuple[_Pair, ...]
    sections: tuple[_Section, ...]
    eof_start: int
    handseed: str | None
    acadver: str | None
    codepage: str | None

    def section(self, name: str) -> _Section | None:
        wanted = name.upper()
        return next((item for item in self.sections if item.name == wanted), None)


def _line_parts(data: bytes) -> Iterator[tuple[int, int, bytes]]:
    offset = 0
    while offset < len(data):
        end = data.find(b"\n", offset)
        if end < 0:
            end = len(data)
            next_offset = end
        else:
            end += 1
            next_offset = end
        yield offset, end, data[offset:end]
        offset = next_offset


def _parse_pairs(data: bytes, path: Path) -> tuple[_Pair, ...]:
    lines = list(_line_parts(data))
    pairs: list[_Pair] = []
    if len(lines) % 2:
        raise RawDxfError(f"DXF 奇数行，无法安全解析: {path}")
    for index in range(0, len(lines), 2):
        code_start, code_end, code_raw = lines[index]
        value_start, value_end, value_raw = lines[index + 1]
        try:
            code = int(code_raw.strip())
        except ValueError as exc:
            raise RawDxfError(f"DXF 组码无效（字节偏移 {code_start}）: {path}") from exc
        # DXF's group-code framing is ASCII, while text values may be written
        # in the code page declared by $DWGCODEPAGE (or as UTF-8 by newer
        # writers).  latin-1 gives a one-to-one comparison representation and
        # leaves the original bytes untouched in ``Pair``/``Record.raw``.
        value = value_raw.rstrip(b"\r\n").decode("latin-1")
        pairs.append(_Pair(code, value, code_start, value_end, value_start, value_end))
    return tuple(pairs)


def _record_from_pairs(section: str, pairs: Sequence[_Pair], data: bytes) -> _Record:
    if not pairs or pairs[0].code != 0:
        raise RawDxfError(f"{section} 中存在无法定位的记录")
    values = tuple((item.code, item.value.strip()) for item in pairs)
    # Most records use group 5.  DIMSTYLE records traditionally use group
    # 105, and older drawings can omit group 5 entirely.
    handle = next((value.upper() for code, value in values if code == 5), None)
    if handle is None:
        handle = next((value.upper() for code, value in values if code == 105), None)
    return _Record(
        section=section,
        kind=values[0][1].upper(),
        handle=handle,
        raw=data[pairs[0].start : pairs[-1].end],
        pairs=values,
    )


def _section_records(name: str, start_idx: int, end_idx: int, pairs: Sequence[_Pair], data: bytes) -> tuple[_Record, ...]:
    starts = [idx for idx in range(start_idx, end_idx) if pairs[idx].code == 0]
    records: list[_Record] = []
    for pos, begin in enumerate(starts):
        finish = starts[pos + 1] if pos + 1 < len(starts) else end_idx
        if begin >= finish:
            continue
        records.append(_record_from_pairs(name, pairs[begin:finish], data))
    return tuple(records)


def _header_variable(pairs: Sequence[_Pair], variable: str) -> str | None:
    wanted = variable.upper()
    for index, pair in enumerate(pairs):
        if pair.code == 9 and pair.value.strip().upper() == wanted:
            for following in pairs[index + 1 :]:
                if following.code == 9 or following.code == 0:
                    break
                if following.code in {1, 3, 5}:
                    return following.value.strip()
    return None


def _parse_document(path: str | Path) -> _Document:
    source = Path(path).expanduser().resolve(strict=True)
    data = source.read_bytes()
    if data.startswith(b"AutoCAD Binary DXF"):
        raise RawDxfError(f"不支持二进制 DXF: {source}")
    pairs = _parse_pairs(data, source)
    sections: list[_Section] = []
    index = 0
    eof_start = len(data)
    while index < len(pairs):
        pair = pairs[index]
        if pair.code == 0 and pair.value.strip().upper() == "EOF":
            eof_start = pair.start
            break
        if pair.code != 0 or pair.value.strip().upper() != "SECTION":
            index += 1
            continue
        if index + 1 >= len(pairs) or pairs[index + 1].code != 2:
            raise RawDxfError(f"SECTION 缺少名称: {source}")
        name = pairs[index + 1].value.strip().upper()
        end_index = next(
            (
                candidate
                for candidate in range(index + 2, len(pairs))
                if pairs[candidate].code == 0
                and pairs[candidate].value.strip().upper() == "ENDSEC"
            ),
            None,
        )
        if end_index is None:
            raise RawDxfError(f"SECTION 缺少 ENDSEC ({name}): {source}")
        body_start = index + 2
        body_end = end_index
        records = () if name == "HEADER" else _section_records(name, body_start, body_end, pairs, data)
        sections.append(
            _Section(
                name=name,
                raw=data[pair.start : pairs[end_index].end],
                start=pair.start,
                end=pairs[end_index].end,
                name_pair=pairs[index + 1],
                endsec_pair=pairs[end_index],
                records=records,
                pairs=tuple(pairs[index : end_index + 1]),
            )
        )
        index = end_index + 1
    if not any(item.code == 0 and item.value.strip().upper() == "EOF" for item in pairs):
        raise RawDxfError(f"DXF 缺少 EOF: {source}")
    header = next((item for item in sections if item.name == "HEADER"), None)
    header_pairs = header.pairs if header else ()
    return _Document(
        path=source,
        data=data,
        pairs=pairs,
        sections=tuple(sections),
        eof_start=eof_start,
        handseed=_header_variable(header_pairs, "$HANDSEED"),
        acadver=_header_variable(header_pairs, "$ACADVER"),
        codepage=_header_variable(header_pairs, "$DWGCODEPAGE"),
    )


def _check_document_compatibility(original: _Document, serialized: _Document) -> None:
    if original.acadver and serialized.acadver and original.acadver.upper() != serialized.acadver.upper():
        raise RawDxfError(
            f"DXF 版本不一致，原始 {original.acadver}，序列化 {serialized.acadver}"
        )
    if original.codepage and serialized.codepage and original.codepage.upper() != serialized.codepage.upper():
        raise RawDxfError(
            f"DXF 编码页不一致，原始 {original.codepage}，序列化 {serialized.codepage}"
        )


def _all_records(document: _Document) -> Iterator[_Record]:
    for section in document.sections:
        yield from section.records


def _validate_handles(document: _Document) -> dict[str, _Record]:
    handles: dict[str, _Record] = {}
    for record in _all_records(document):
        if record.handle is None:
            continue
        if record.handle in handles:
            prior = handles[record.handle]
            raise RawDxfError(
                f"重复 handle {record.handle}: {prior.section}/{prior.kind} 与 {record.section}/{record.kind}"
            )
        handles[record.handle] = record
    return handles


def _semantic_signature(record: _Record) -> tuple[tuple[int, str], ...]:
    """Return a stable comparison view while ignoring writer metadata.

    ezdxf may add subclass markers and owner links while serializing an entity.
    Geometry, layer, attributes, unknown group codes and all other semantic
    data remain part of the comparison.
    """

    ignored_codes = {100, 330, 360}
    return tuple(
        (code, value.upper() if code == 5 else value)
        for code, value in record.pairs
        if code not in ignored_codes
    )


def _identity_signature(record: _Record) -> tuple[str, tuple[tuple[int, str], ...]]:
    """Identity for legacy table/class records without a handle."""

    if record.handle is not None:
        return record.kind, ((5, record.handle),)
    if record.section == "CLASSES":
        keys = tuple((code, value) for code, value in record.pairs if code in {1, 2, 3})
    elif record.section == "TABLES":
        keys = tuple((code, value) for code, value in record.pairs if code in {2, 3})
    else:
        keys = tuple((code, value) for code, value in record.pairs if code in {1, 2, 3, 6, 7})
    return record.kind, keys


def _match_records(
    original_records: Sequence[_Record],
    serialized_records: Sequence[_Record],
    *,
    section: str,
    allow_modified: bool = False,
    strict_semantics: bool = True,
) -> tuple[list[_Record], list[_Record], list[_Record]]:
    by_handle = {record.handle: record for record in serialized_records if record.handle is not None}
    by_identity: dict[tuple[str, tuple[tuple[int, str], ...]], list[_Record]] = {}
    for record in serialized_records:
        if record.handle is None:
            by_identity.setdefault(_identity_signature(record), []).append(record)
    by_signature: dict[tuple[tuple[int, str], ...], list[_Record]] = {}
    for record in serialized_records:
        if record.handle is None:
            by_signature.setdefault(_semantic_signature(record), []).append(record)
    consumed: set[int] = set()
    kept: list[_Record] = []
    modified: list[_Record] = []
    for source_record in original_records:
        candidate = by_handle.get(source_record.handle) if source_record.handle else None
        if candidate is None and source_record.handle is None:
            options = by_identity.get(_identity_signature(source_record), [])
            candidate = next((item for item in options if id(item) not in consumed), None)
        if candidate is None and source_record.handle is None:
            options = by_signature.get(_semantic_signature(source_record), [])
            candidate = next((item for item in options if id(item) not in consumed), None)
        if candidate is None:
            raise RawDxfError(
                f"序列化 DXF 丢失原始 {section} 记录 "
                f"{source_record.kind}/{source_record.handle or '<无 handle>'}"
            )
        if candidate.kind != source_record.kind:
            raise RawDxfError(
                f"原始 {section} handle 被重用为另一种记录: "
                f"{source_record.handle or '<无 handle>'} "
                f"({source_record.kind} -> {candidate.kind})"
            )
        consumed.add(id(candidate))
        if _semantic_signature(source_record) != _semantic_signature(candidate):
            if strict_semantics and not allow_modified:
                raise RawDxfError(
                    f"原始 {section} 记录被序列化结果修改: "
                    f"{source_record.kind}/{source_record.handle or '<无 handle>'}"
                )
            # The baseline is authoritative for entities, tables and blocks.
            # OBJECTS opts into ``allow_modified`` when a dictionary owner must
            # be updated to reference a newly inserted dependency.
            kept.append(candidate if allow_modified else source_record)
            modified.append(source_record)
        else:
            kept.append(source_record)
    additions = [record for record in serialized_records if id(record) not in consumed]
    return kept, additions, modified


def _render_records(section: _Section, records: Sequence[_Record], source_data: bytes) -> bytes:
    # ACDSDATA and vendor sections can have section-level tags before the
    # first record.  They belong to the section header and must survive too.
    body_start = next(
        (pair.start for pair in section.pairs[2:] if pair.code == 0),
        section.endsec_pair.start,
    )
    body_end = section.endsec_pair.start
    return source_data[section.start:body_start] + b"".join(record.raw for record in records) + source_data[body_end:section.end]


def _table_groups(section: _Section) -> list[list[_Record]]:
    groups: list[list[_Record]] = []
    current: list[_Record] | None = None
    for record in section.records:
        if record.kind == "TABLE":
            if current is not None:
                raise RawDxfError("TABLES 中 TABLE 缺少 ENDTAB")
            current = [record]
        elif current is not None:
            current.append(record)
            if record.kind == "ENDTAB":
                groups.append(current)
                current = None
        elif record.kind not in {"ENDTAB"}:
            raise RawDxfError(f"TABLES 中存在 TABLE 外记录: {record.kind}")
    if current is not None:
        raise RawDxfError("TABLES 末尾 TABLE 缺少 ENDTAB")
    return groups


def _table_name(group: Sequence[_Record]) -> str:
    table = group[0]
    return next((value.upper() for code, value in table.pairs if code == 2), table.kind)


def _patch_group70(raw: bytes, source_record: _Record, serialized_record: _Record) -> bytes:
    source_value = next((value for code, value in source_record.pairs if code == 70), None)
    serialized_value = next((value for code, value in serialized_record.pairs if code == 70), None)
    if source_value is None or serialized_value is None or source_value == serialized_value:
        return raw
    # Replace only the value line belonging to group 70.  Preserve its
    # indentation, line ending and every other byte.
    pairs = _parse_pairs(raw, Path("<TABLE>"))
    for pair in pairs:
        if pair.code == 70:
            line = raw[pair.value_start : pair.value_end]
            newline = b"\r\n" if line.endswith(b"\r\n") else b"\n" if line.endswith(b"\n") else b""
            stripped = line[: len(line) - len(newline)]
            prefix_len = len(stripped) - len(stripped.lstrip())
            prefix = stripped[:prefix_len]
            return raw[: pair.value_start] + prefix + serialized_value.encode("ascii") + newline + raw[pair.value_end :]
    return raw


def _merge_tables(original: _Section, serialized: _Section, source_data: bytes) -> tuple[bytes, int]:
    source_groups = _table_groups(original)
    serialized_groups = _table_groups(serialized)
    source_by_name = {_table_name(group): group for group in source_groups}
    serialized_by_name = {_table_name(group): group for group in serialized_groups}
    result_groups: list[list[_Record]] = []
    inserted = 0
    for source_group in source_groups:
        name = _table_name(source_group)
        serial_group = serialized_by_name.get(name)
        if serial_group is None:
            raise RawDxfError(f"序列化 DXF 缺少原始 TABLE {name}")
        source_entries = source_group[1:-1]
        serial_entries = serial_group[1:-1]
        kept, additions, _ = _match_records(
            source_entries,
            serial_entries,
            section=f"TABLES/{name}",
            strict_semantics=False,
        )
        table_record = source_group[0]
        table_raw = _patch_group70(table_record.raw, table_record, serial_group[0])
        if table_raw != table_record.raw:
            table_record = _Record(table_record.section, table_record.kind, table_record.handle, table_raw, table_record.pairs)
        result_groups.append([table_record, *kept, *additions, source_group[-1]])
        inserted += len(additions)
    for serial_group in serialized_groups:
        if _table_name(serial_group) not in source_by_name:
            result_groups.append(list(serial_group))
            inserted += len(serial_group)
    records = [record for group in result_groups for record in group]
    return _render_records(original, records, source_data), inserted


def _block_groups(section: _Section) -> list[list[_Record]]:
    groups: list[list[_Record]] = []
    current: list[_Record] | None = None
    for record in section.records:
        if record.kind == "BLOCK":
            if current is not None:
                raise RawDxfError("BLOCKS 中 BLOCK 缺少 ENDBLK")
            current = [record]
        elif current is not None:
            current.append(record)
            if record.kind == "ENDBLK":
                groups.append(current)
                current = None
        elif record.kind not in {"ENDBLK"}:
            raise RawDxfError(f"BLOCKS 中存在 BLOCK 外记录: {record.kind}")
    if current is not None:
        raise RawDxfError("BLOCKS 末尾 BLOCK 缺少 ENDBLK")
    return groups


def _block_name(group: Sequence[_Record]) -> str:
    return next((value.upper() for code, value in group[0].pairs if code == 2), group[0].handle or "")


def _merge_blocks(original: _Section, serialized: _Section, source_data: bytes) -> tuple[bytes, int]:
    source_groups = _block_groups(original)
    serialized_groups = _block_groups(serialized)
    source_by_name = {_block_name(group): group for group in source_groups}
    serial_by_name = {_block_name(group): group for group in serialized_groups}
    result: list[list[_Record]] = []
    inserted = 0
    for source_group in source_groups:
        name = _block_name(source_group)
        serial_group = serial_by_name.get(name)
        if serial_group is None:
            raise RawDxfError(f"序列化 DXF 缺少原始 BLOCK {name}")
        _match_records(
            source_group,
            serial_group,
            section=f"BLOCKS/{name}",
            strict_semantics=False,
        )
        # Existing definitions are copied wholly from the original.  Any
        # additional nested records would be a semantic block rewrite and are
        # rejected by _match_records' missing/addition check below.
        source_handles = {record.handle for record in source_group if record.handle}
        extra = [record for record in serial_group if record.handle not in source_handles]
        if extra:
            raise RawDxfError(f"原始 BLOCK {name} 被追加/重写，无法安全保留")
        result.append(list(source_group))
    for serial_group in serialized_groups:
        if _block_name(serial_group) not in source_by_name:
            result.append(list(serial_group))
            inserted += len(serial_group)
    records = [record for group in result for record in group]
    return _render_records(original, records, source_data), inserted


def _merge_flat(
    original: _Section,
    serialized: _Section,
    source_data: bytes,
    *,
    allow_modified: bool = False,
    strict_semantics: bool = True,
) -> tuple[bytes, int, list[_Record]]:
    kept, additions, modified = _match_records(
        original.records,
        serialized.records,
        section=original.name,
        allow_modified=allow_modified,
        strict_semantics=strict_semantics,
    )
    return _render_records(original, [*kept, *additions], source_data), len(additions), modified


def _patch_header_handseed(original: _Section, serialized: _Section, source_data: bytes) -> bytes:
    if not serialized:
        return source_data[original.start : original.end]
    merged = source_data[original.start : original.end]
    target = _header_variable(serialized.pairs, "$HANDSEED")
    if not target:
        return merged
    local_pairs = _parse_pairs(merged, Path("<HEADER>"))
    for index, pair in enumerate(local_pairs):
        if pair.code == 9 and pair.value.strip().upper() == "$HANDSEED":
            for following in local_pairs[index + 1 :]:
                if following.code == 9 or following.code == 0:
                    break
                if following.code == 5:
                    line = merged[following.value_start : following.value_end]
                    newline = b"\r\n" if line.endswith(b"\r\n") else b"\n" if line.endswith(b"\n") else b""
                    stripped = line[: len(line) - len(newline)]
                    prefix_len = len(stripped) - len(stripped.lstrip())
                    return merged[: following.value_start] + stripped[:prefix_len] + target.encode("ascii") + newline + merged[following.value_end :]
            return merged
    return merged


def _section_bytes_for_new(section: _Section) -> bytes:
    return section.raw


def _entity_digest(records: Iterable[_Record]) -> str:
    digest = hashlib.sha256()
    for record in records:
        digest.update(record.raw)
    return digest.hexdigest()


def preserve_target_records(original_path: str | Path, serialized_path: str | Path) -> dict:
    """Restore original raw records into ``serialized_path`` in place.

    The return value is JSON serializable and intentionally reports entity
    preservation separately from object-dictionary changes.  The function
    writes nothing when a missing handle, duplicate handle, version mismatch,
    encoding mismatch or semantic conflict is detected.
    """

    original = _parse_document(original_path)
    serialized = _parse_document(serialized_path)
    if original.path == serialized.path:
        raise RawDxfError("原始 DXF 与序列化 DXF 必须是不同文件")
    _check_document_compatibility(original, serialized)
    original_handles = _validate_handles(original)
    serialized_handles = _validate_handles(serialized)
    original_entities = tuple(record for record in (original.section("ENTITIES").records if original.section("ENTITIES") else ()))
    serialized_entities = tuple(record for record in (serialized.section("ENTITIES").records if serialized.section("ENTITIES") else ()))
    original_entity_handles = {record.handle for record in original_entities if record.handle}
    serialized_entity_handles = {record.handle for record in serialized_entities if record.handle}
    if len(original_entity_handles) != len(original_entities):
        raise RawDxfError("原始 ENTITIES 存在无 handle 记录，无法证明序列化结果没有丢失")
    if len(serialized_entity_handles) != len(serialized_entities):
        raise RawDxfError("序列化 ENTITIES 存在无 handle 记录，无法安全追加")

    source_sections = {section.name: section for section in original.sections}
    serialized_sections = {section.name: section for section in serialized.sections}
    replacements: dict[str, bytes] = {}
    inserted_by_section: dict[str, int] = {}
    modified_objects: list[str] = []
    modified_entities: list[str] = []
    for name, source_section in source_sections.items():
        merged_section = serialized_sections.get(name)
        if merged_section is None:
            # A serialized writer dropping a whole source section is never
            # safe, even for sections ezdxf does not use directly.
            if source_section.records or name != "HEADER":
                raise RawDxfError(f"序列化 DXF 缺少原始 SECTION {name}")
            replacements[name] = source_section.raw
            continue
        if name == "HEADER":
            replacements[name] = _patch_header_handseed(source_section, merged_section, original.data)
        elif name == "TABLES":
            replacements[name], inserted_by_section[name] = _merge_tables(source_section, merged_section, original.data)
        elif name == "BLOCKS":
            replacements[name], inserted_by_section[name] = _merge_blocks(source_section, merged_section, original.data)
        elif name == "OBJECTS":
            replacements[name], inserted_by_section[name], modified = _merge_flat(
                source_section, merged_section, original.data, allow_modified=True
            )
            modified_objects.extend(
                f"{record.kind}/{record.handle or '<无 handle>'}" for record in modified
            )
        elif name == "ENTITIES":
            replacements[name], inserted_by_section[name], modified = _merge_flat(
                source_section,
                merged_section,
                original.data,
                strict_semantics=False,
            )
            modified_entities.extend(
                f"{record.kind}/{record.handle or '<无 handle>'}" for record in modified
            )
        else:
            replacements[name], inserted_by_section[name], _ = _merge_flat(
                source_section,
                merged_section,
                original.data,
                strict_semantics=name not in {"CLASSES"},
            )

    extra_sections = [section for section in serialized.sections if section.name not in source_sections]
    chunks: list[bytes] = []
    cursor = 0
    for section in original.sections:
        chunks.append(original.data[cursor : section.start])
        chunks.append(replacements[section.name])
        cursor = section.end
    chunks.append(original.data[cursor : original.eof_start])
    chunks.extend(_section_bytes_for_new(section) for section in extra_sections)
    chunks.append(original.data[original.eof_start :])
    output = b"".join(chunks)

    target = Path(serialized_path).expanduser().resolve(strict=True)
    fd, temporary_name = tempfile.mkstemp(prefix=target.name + ".raw.", suffix=".tmp", dir=str(target.parent))
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        temporary.write_bytes(output)
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()

    target_document = _parse_document(target)
    target_entity_section = target_document.section("ENTITIES")
    preserved_entities = tuple(target_entity_section.records if target_entity_section else ())
    # The preserved digest is over source records in source order.  It remains
    # stable even when new serialized entities are appended afterward.
    source_entity_digest = _entity_digest(original_entities)
    preserved_by_handle = {record.handle: record for record in preserved_entities if record.handle}
    preserved_originals = tuple(
        preserved_by_handle[source_record.handle] for source_record in original_entities
    )
    report = {
        "original_entities": len(original_entities),
        "preserved_entities": len(preserved_originals),
        "new_entities": len(preserved_entities) - len(preserved_originals),
        "original_entities_sha256": source_entity_digest,
        "preserved_entities_sha256": _entity_digest(preserved_originals),
        "entities_match": source_entity_digest == _entity_digest(preserved_originals),
        "inserted_by_section": inserted_by_section,
        "modified_entities": modified_entities,
        "modified_objects": modified_objects,
        "output_path": str(target),
    }
    return report


def verify_target_records(original_path: str | Path, output_path: str | Path) -> dict:
    """Verify raw source ENTITIES records survived in output byte-for-byte."""

    original = _parse_document(original_path)
    output = _parse_document(output_path)
    source_section = original.section("ENTITIES")
    target_section = output.section("ENTITIES")
    source_records = tuple(source_section.records if source_section else ())
    target_records = tuple(target_section.records if target_section else ())
    if any(record.handle is None for record in source_records):
        raise RawDxfError("原始 ENTITIES 存在无 handle 记录，无法验证")
    target_by_handle: dict[str, _Record] = {}
    for record in target_records:
        if record.handle is None:
            continue
        if record.handle in target_by_handle:
            raise RawDxfError(f"输出 ENTITIES 存在重复 handle: {record.handle}")
        target_by_handle[record.handle] = record
    preserved: list[_Record] = []
    missing: list[str] = []
    mismatched: list[str] = []
    for source_record in source_records:
        target_record = target_by_handle.get(source_record.handle or "")
        if target_record is None:
            missing.append(source_record.handle or "<无 handle>")
            continue
        if target_record.raw != source_record.raw:
            mismatched.append(source_record.handle or "<无 handle>")
            continue
        preserved.append(target_record)
    if missing or mismatched:
        raise RawDxfError(
            "原始 ENTITIES 校验失败"
            + (f"，缺失 handle={missing}" if missing else "")
            + (f"，字节不一致 handle={mismatched}" if mismatched else "")
        )
    source_digest = _entity_digest(source_records)
    preserved_digest = _entity_digest(preserved)
    return {
        "original_entities": len(source_records),
        "preserved_entities": len(preserved),
        "new_entities": len(target_records) - len(source_records),
        "original_entities_sha256": source_digest,
        "preserved_entities_sha256": preserved_digest,
        "entities_match": source_digest == preserved_digest,
    }


__all__ = ["RawDxfError", "preserve_target_records", "verify_target_records"]
