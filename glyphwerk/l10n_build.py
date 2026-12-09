"""Deterministic in-place-first build of a translated catalog into a ROM.

This is the write step that follows extraction, translation and ``l10n check``.
It is deliberately policy-light: the caller supplies a base ROM, a catalog and
the pointer manifest produced by :mod:`glyphwerk.extract`. The builder then

1. verifies that every pointer-derived copy still contains the exact source
   bytes recorded in the catalog,
2. writes translations that fit their *own* source footprint in place, padding
   only inside that footprint,
3. allocates one shared relocated stream per grown entry and retargets only
   pointer sites that still hold the expected ROM address,
4. refuses to touch the ROM header, LZ77 graphics or detected table bases,
5. verifies every placed string by reading it back,
6. refuses ROM words that point *into* a changed string (interior references)
   unless a review classifies them as incidental ``data``, and lists every
   skipped pointer site with its reason; skipped sites that a reader still
   uses (header, table base) are reported as ``missing_relocations``, and
7. optionally runs the binary safety gates.

The output is a plain ``bytes`` ROM; nothing is written to disk here. The
command-line wrapper lives in :mod:`glyphwerk.cli`.

The builder never trusts a manifest ``max_bytes``/``inplace_budget`` for
in-place writes. For merged duplicate strings those budgets can come from a
larger copy and reach into the next string. Only the encoded source length is
used, so a write can never spill into a neighbour.
"""
from __future__ import annotations

import bisect
import hashlib
import itertools
import struct
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from glyphwerk.codec.pcs import TERMINATOR, encode
from glyphwerk.gates.gfx_pointers import check_gfx_pointers
from glyphwerk.gates.pool_targets import check_pool_targets
from glyphwerk.gates.rom_header import check_rom_header_pointers
from glyphwerk.rom.operations import POINTER_CLASSES, pointer_words
from glyphwerk.rom.relocate import PoolAllocator, graphic_lock_ranges
from glyphwerk.rom.table_guard import detect_table_base_literals

ROM_BASE = 0x08000000
HEADER_GUARD_END = 0x200
# Skipped pointer sites whose word is still read by the game. They keep showing
# the old copy, which still holds the source text.
READER_SKIP_REASONS = ("header", "table_base")


@dataclass(frozen=True)
class BuildResult:
    """Patched ROM bytes plus a machine-readable build report."""

    rom: bytes
    report: dict
    problems: list[str]

    @property
    def ok(self) -> bool:
        return not self.problems


def _u32(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def _sha256(data: bytes | bytearray) -> str:
    return hashlib.sha256(data).hexdigest()


def _reader_starts(work: list[dict], relocations: dict[str, dict]) -> set[int]:
    """Return the copies that really read a changed entry's new bytes.

    A relocated copy only owns its start while at least one of its pointer
    sites was retargeted; an in-place copy only after it was written. Copies
    that kept the source text stay out, so a word into them is still reported
    as an interior reference.
    """
    starts: set[int] = set()
    for entry in work:
        if not entry["changed"]:
            continue
        relocation = relocations.get(entry["id"])
        if relocation is None:
            starts.update(entry.get("written", ()))
            continue
        updated = set(relocation["sites_updated"])
        starts.update(
            copy for copy, sites in entry["copies"].items() if updated.intersection(sites)
        )
    return starts


def build_rom(
    rom: bytes | bytearray,
    catalog: dict,
    manifest: dict,
    *,
    min_run: int = 64,
    gates: bool = True,
    manifest_sha_check: bool = True,
    pointer_review: Mapping[tuple[int, int], str] | None = None,
    strict_relocations: bool = False,
) -> BuildResult:
    """Patch ``rom`` with the translations in ``catalog``.

    ``manifest`` is the pointer-site manifest from ``glyphwerk extract``. Every
    catalog entry must have a manifest entry and at least one pointer site.
    Grown entries need at least one mutable site; otherwise the entry is
    reported in ``skipped_entries`` and in ``problems``.

    ``pointer_review`` maps ``(site, target)`` file offsets of interior
    references to a class from :data:`glyphwerk.rom.operations.POINTER_CLASSES`.
    Only ``data`` (a proven incidental byte pattern) lets the build pass; real
    readers (``table``, ``script``, ``literal``) and unreviewed words block it.
    ``strict_relocations`` turns every missing relocation into a problem, which
    release builds should use.
    """
    base = bytes(rom)
    patched = bytearray(base)
    problems: list[str] = []
    counts: Counter[str] = Counter({
        "entries": len(catalog.get("entries", [])),
        "untranslated_entries": 0,
        "unchanged_entries": 0,
        "grow_entries": 0,
        "shared_suffix_entries": 0,
        "inplace_entries": 0,
        "inplace_copies": 0,
        "relocated_entries": 0,
        "relocated_copies": 0,
        "relocated_sites": 0,
        "relocated_sites_skipped": 0,
        "relocated_bytes": 0,
        "relocation_skipped_entries": 0,
        "no_space_entries": 0,
        "interior_references": 0,
        "missing_relocations": 0,
    })

    if manifest_sha_check and manifest.get("rom_sha256") and manifest["rom_sha256"] != _sha256(base):
        problems.append(
            f"manifest rom_sha256 {manifest['rom_sha256']} does not match input {_sha256(base)}"
        )

    manifest_by_id = {entry["id"]: entry for entry in manifest.get("entries", [])}
    work: list[dict] = []
    for entry in catalog.get("entries", []):
        entry_id = entry["id"]
        manifest_entry = manifest_by_id.get(entry_id)
        if manifest_entry is None:
            problems.append(f"{entry_id}: no manifest entry")
            continue
        target_text = entry.get("target", "")
        if not target_text:
            counts["untranslated_entries"] += 1
            continue
        source, bad_source = encode(entry["source"], terminate=True)
        target, bad_target = encode(target_text, terminate=True)
        if bad_source or bad_target:
            problems.append(f"{entry_id}: unencodable source={bad_source} target={bad_target}")
            continue

        copies: dict[int, list[int]] = {}
        for site in manifest_entry.get("sites", []):
            site_offset = site["offset"]
            if site_offset < 0 or site_offset + 4 > len(base):
                problems.append(f"{entry_id}: pointer site 0x{site_offset:X} outside ROM")
                continue
            word = _u32(base, site_offset)
            if ROM_BASE <= word < ROM_BASE + len(base):
                copies.setdefault(word - ROM_BASE, []).append(site_offset)
        if not copies:
            problems.append(f"{entry_id}: no ROM-address pointer site")
            continue
        bad_copy = False
        for copy in copies:
            if copy < HEADER_GUARD_END or copy + len(source) > len(base):
                problems.append(f"{entry_id}: copy 0x{copy:X} outside writable ROM")
                bad_copy = True
            elif base[copy : copy + len(source)] != source:
                problems.append(f"{entry_id}: copy 0x{copy:X} does not match source bytes")
                bad_copy = True
        if bad_copy:
            continue

        work.append(
            {
                "id": entry_id,
                "offset": manifest_entry["offset"],
                "source": source,
                "target": target,
                "copies": copies,
                "changed": target != source,
            }
        )

    # Strings must never be read from or written into an LZ77 graphic payload.
    gfx_locks = graphic_lock_ranges(base)
    gfx_starts = [start for start, _ in gfx_locks]

    def in_gfx(offset: int) -> bool:
        index = bisect.bisect_right(gfx_starts, offset) - 1
        return index >= 0 and offset < gfx_locks[index][1]

    def overlaps_gfx(start: int, end: int) -> bool:
        return in_gfx(start) or (end > start and in_gfx(end - 1))

    # A copy that starts inside another changed copy is a shared suffix: the game
    # reuses the tail of a longer message as a message of its own. Writing both
    # where they are would make one overwrite the other, so the inner entry always
    # takes a relocated copy while the containing string may stay in place.
    spans = sorted(
        (copy, copy + len(item["source"]), item["id"])
        for item in work
        if item["changed"]
        for copy in item["copies"]
    )
    nested: set[tuple[str, int]] = set()
    widest_start = widest_end = -1
    for start, end, entry_id in spans:
        if widest_start < start < widest_end:
            nested.add((entry_id, start))
        if end > widest_end:
            widest_start, widest_end = start, end

    # 1. In-place writes, only inside the entry's own source footprint.
    inplace_ranges: list[tuple[int, int]] = []
    counts["entries"] = len(catalog.get("entries", []))
    for item in work:
        if not item["changed"]:
            counts["unchanged_entries"] += 1
            continue
        source: bytes = item["source"]
        target: bytes = item["target"]
        if len(target) > len(source):
            counts["grow_entries"] += 1
            continue
        if any((item["id"], copy) in nested for copy in item["copies"]):
            item["shared_suffix"] = True
            counts["shared_suffix_entries"] += 1
            continue
        padding = bytes([TERMINATOR]) * (len(source) - len(target))
        item["written"] = []
        for copy in item["copies"]:
            if overlaps_gfx(copy, copy + len(source)):
                problems.append(f"{item['id']}: copy 0x{copy:X} intersects a graphics block")
                continue
            patched[copy : copy + len(source)] = target + padding
            inplace_ranges.append((copy, copy + len(source)))
            item["written"].append(copy)
        counts["inplace_entries"] += 1
        counts["inplace_copies"] += len(item["copies"])

    inplace_ranges.sort()
    for previous, current in itertools.pairwise(inplace_ranges):
        if current[0] < previous[1]:
            problems.append(
                f"in-place ranges overlap: 0x{previous[0]:X}-0x{previous[1]:X} "
                f"and 0x{current[0]:X}-0x{current[1]:X}"
            )

    # 2. One shared relocated stream per grown entry; retarget safe sites only.
    allocator = PoolAllocator(base, min_run=min_run, reserved_ranges=gfx_locks)
    free_at_start = allocator.free_bytes
    pools_at_start = [(start, end) for start, end in allocator.blocks]
    no_space: list[dict] = []
    site_offsets = sorted(
        {
            site["offset"]
            for entry in catalog.get("entries", [])
            for site in manifest_by_id.get(entry["id"], {}).get("sites", [])
        }
    )
    table_bases = detect_table_base_literals(base, site_offsets)
    relocations: dict[str, dict] = {}
    skipped_entries: list[str] = []
    missing_relocations: list[dict] = []
    for item in work:
        if not item["changed"] or (
            len(item["target"]) <= len(item["source"]) and not item.get("shared_suffix")
        ):
            continue
        mutable: list[int] = []
        skipped: list[int] = []
        skip_rows: list[dict] = []
        reader_skips: list[tuple[int, str, int]] = []
        for copy, sites in item["copies"].items():
            expected_word = ROM_BASE + copy
            for site_offset in sites:
                if site_offset < HEADER_GUARD_END:
                    reason = "header"
                elif site_offset in table_bases:
                    reason = "table_base"
                elif in_gfx(site_offset):
                    reason = "gfx"
                elif _u32(base, site_offset) != expected_word:
                    reason = "stale"
                else:
                    mutable.append(site_offset)
                    continue
                skipped.append(site_offset)
                skip_rows.append({"site": f"0x{site_offset:X}", "reason": reason})
                if reason in READER_SKIP_REASONS:
                    reader_skips.append((site_offset, reason, copy))
        if not mutable:
            skipped_entries.append(item["id"])
            counts["relocation_skipped_entries"] += 1
            problems.append(f"{item['id']}: grew but has no mutable pointer site")
            continue
        try:
            destination = allocator.alloc(len(item["target"]))
        except MemoryError:
            # A full pool is a finding for this entry, not a crash: the run goes on so
            # one build lists every entry that needs space (#87). No ROM is written.
            no_space.append({"entry": item["id"], "bytes": len(item["target"])})
            problems.append(f"{item['id']}: no free space for {len(item['target'])} bytes")
            continue
        patched[destination : destination + len(item["target"])] = item["target"]
        new_word = ROM_BASE + destination
        for site_offset in mutable:
            struct.pack_into("<I", patched, site_offset, new_word)
        relocations[item["id"]] = {
            "destination": destination,
            "length": len(item["target"]),
            "copies": sorted(item["copies"]),
            "sites_updated": sorted(mutable),
            "sites_skipped": sorted(skipped),
            "skipped": sorted(skip_rows, key=lambda row: int(row["site"], 16)),
        }
        for site_offset, reason, copy in sorted(reader_skips):
            missing_relocations.append(
                {"entry": item["id"], "site": f"0x{site_offset:X}", "reason": reason, "copy": f"0x{copy:X}"}
            )
            if strict_relocations:
                problems.append(
                    f"{item['id']}: site 0x{site_offset:X} ({reason}) still points at copy 0x{copy:X}, "
                    "which keeps the source text"
                )
        counts["relocated_entries"] += 1
        counts["relocated_copies"] += len(item["copies"])
        counts["relocated_sites"] += len(mutable)
        counts["relocated_sites_skipped"] += len(skipped)
        counts["relocated_bytes"] += len(item["target"])

    counts["missing_relocations"] = len(missing_relocations)

    # 2b. Interior references (#86): a ROM word that points into a changed string,
    # not at its first byte, reads a cut or untranslated tail. Scan the input ROM
    # at every alignment, like ``glyphwerk operations`` does.
    scan_ranges: list[tuple[int, int, str, int, str]] = []
    footprint = bytearray(len(base))
    for item in work:
        if not item["changed"]:
            continue
        length = len(item["source"])
        for copy in item["copies"]:
            footprint[copy : copy + length] = b"\x01" * length
        if item["id"] in relocations:
            scan_ranges += [(copy + 1, copy + length, item["id"], copy, "relocated") for copy in item["copies"]]
        else:
            scan_ranges += [(copy + 1, copy + length, item["id"], copy, "inplace") for copy in item.get("written", [])]
    # The first byte of a *changed* catalog entry is that entry's own reader,
    # not a cut into the string that happens to contain it (shared suffixes).
    # Only copies that really receive the new bytes count: an in-place copy
    # whose write was skipped, or a nested copy whose pointer was never
    # retargeted, still holds the source text and must not hide an interior
    # reference. Unchanged entries stay out for the same reason.
    entry_starts = _reader_starts(work, relocations)
    review = dict(pointer_review or {})
    used_reviews: set[tuple[int, int]] = set()
    interior: list[dict] = []
    if scan_ranges:
        scan_ranges.sort()
        range_starts = [row[0] for row in scan_ranges]
        for site, target in pointer_words(base, ROM_BASE):
            # Words inside graphics or inside a string being changed are not readers.
            if in_gfx(site) or any(footprint[site : site + 4]):
                continue
            index = bisect.bisect_right(range_starts, target) - 1
            hit = next(
                (scan_ranges[j] for j in range(index, max(index - 8, -1), -1) if target < scan_ranges[j][1]),
                None,
            )
            if hit is None or target in entry_starts:
                continue
            _, _, entry_id, copy, state = hit
            classification = review.get((site, target), "unknown")
            if (site, target) in review:
                used_reviews.add((site, target))
            interior.append({
                "entry": entry_id,
                "copy": f"0x{copy:X}",
                "site": f"0x{site:X}",
                "target": f"0x{target:X}",
                "state": state,
                "classification": classification,
            })
            if classification != "unknown" and classification not in POINTER_CLASSES:
                problems.append(f"{entry_id}: invalid pointer class {classification!r} for 0x{site:X} -> 0x{target:X}")
            elif classification != "data":
                problems.append(
                    f"{entry_id}: pointer at 0x{site:X} reaches into 0x{target:X} inside {state} copy "
                    f"0x{copy:X} ({classification})"
                )
    for site, target in sorted(review.keys() - used_reviews):
        problems.append(f"pointer review no longer matches: source 0x{site:X} target 0x{target:X}")
    counts["interior_references"] = len(interior)

    # 3. Readback: every changed entry must carry its exact target bytes.
    for item in work:
        if not item["changed"]:
            continue
        target: bytes = item["target"]
        if len(target) <= len(item["source"]) and item["id"] not in relocations:
            for copy in item["copies"]:
                got = bytes(patched[copy : copy + len(target)])
                if got != target:
                    problems.append(f"{item['id']}: in-place readback at 0x{copy:X} -> {got!r}")
            continue
        relocation = relocations.get(item["id"])
        if relocation is None:
            continue
        destination = relocation["destination"]
        got = bytes(patched[destination : destination + len(target)])
        if got != target:
            problems.append(f"{item['id']}: relocated readback at 0x{destination:X} -> {got!r}")
        for site_offset in relocation["sites_updated"]:
            if _u32(patched, site_offset) != ROM_BASE + destination:
                problems.append(f"{item['id']}: site 0x{site_offset:X} not retargeted")

    # 4. Binary gates.
    counts["no_space_entries"] = len(no_space)
    gate_counts: dict[str, int] = {"gfx_pointers": 0, "rom_header": 0, "pool_targets": 0}
    if gates:
        pool_findings = check_pool_targets(
            base,
            patched,
            [site for relocation in relocations.values() for site in relocation["sites_updated"]],
            pools_at_start,
        )
        gate_counts["pool_targets"] = len(pool_findings)
        for finding in pool_findings:
            problems.append(f"pool target {finding.reason} at 0x{finding.site:X} -> 0x{finding.target:X}")
        gfx_findings = check_gfx_pointers(base, patched)
        header_findings = check_rom_header_pointers(base, patched)
        gate_counts["gfx_pointers"] = len(gfx_findings)
        gate_counts["rom_header"] = len(header_findings)
        for finding in gfx_findings:
            problems.append(f"gfx pointer changed at 0x{finding.offset:X}")
        for offset in header_findings:
            problems.append(f"header pointer changed at 0x{offset:X}")

    report = {
        "input_sha256": _sha256(base),
        "output_sha256": _sha256(patched),
        "coverage": {
            "total": len(catalog.get("entries", [])),
            "translated": sum(1 for entry in catalog.get("entries", []) if entry.get("target")),
        },
        "counts": dict(sorted(counts.items())),
        "allocator": {
            "free_bytes_at_start": free_at_start,
            "used_bytes": counts["relocated_bytes"],
            "remaining_bytes": allocator.free_bytes,
        },
        "table_base_sites": {f"0x{offset:X}": reason for offset, reason in sorted(table_bases.items())},
        "skipped_entries": skipped_entries,
        "no_space_entries": no_space,
        "interior_references": interior,
        "missing_relocations": missing_relocations,
        "gates": gate_counts,
        "problems": problems,
        "relocations": {
            entry_id: {
                "destination": f"0x{relocation['destination']:X}",
                "length": relocation["length"],
                "copies": [f"0x{copy:X}" for copy in relocation["copies"]],
                "sites_updated": len(relocation["sites_updated"]),
                "sites_skipped": len(relocation["sites_skipped"]),
                "skipped": relocation["skipped"],
            }
            for entry_id, relocation in sorted(relocations.items())
        },
    }
    return BuildResult(rom=bytes(patched), report=report, problems=problems)


def empty_manifest_entry(entry_id: str, offset: int, sites: Iterable[int]) -> dict:
    """Small helper for tests and hand-written manifests (synthetic data only)."""
    return {
        "id": entry_id,
        "offset": offset,
        "sites": [{"offset": site, "kind": "aligned", "aligned": site % 4 == 0} for site in sites],
    }
