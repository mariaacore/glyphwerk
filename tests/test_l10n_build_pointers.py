"""Pointer gates of ``l10n build`` (#86, #88). Synthetic data only."""
from __future__ import annotations

import json
import struct

from glyphwerk.demo_data import ROM_BASE, build_synthetic_rom
from glyphwerk.l10n_build import build_rom


def catalog(*entries: dict) -> dict:
    return {"schema_version": 1, "source_language": "en", "language": "de", "entries": list(entries)}


def manifest(*entries: dict) -> dict:
    return {"schema_version": 1, "entries": list(entries)}


def item(entry_id: str, source: str, target: str, offset: int, sites: list[int]) -> tuple[dict, dict]:
    return (
        {"id": entry_id, "source": source, "target": target},
        {"id": entry_id, "offset": offset,
         "sites": [{"offset": site, "kind": "aligned", "aligned": site % 4 == 0} for site in sites]},
    )


def _inplace_with_inner_pointer(layout):
    rom = bytearray(layout.rom)
    inner = layout.strcpy_str_offset + 3  # "back now" inside "Go back now"
    struct.pack_into("<I", rom, 0x5080, ROM_BASE + inner)
    cat_entry, man_entry = item("demo.inplace", "Go back now", "Zurück", layout.strcpy_str_offset, [0x210C])
    return rom, inner, catalog(cat_entry), manifest(man_entry)


def test_pointer_into_inplace_copy_blocks_the_build(synthetic_rom):
    rom, inner, cat, man = _inplace_with_inner_pointer(synthetic_rom)

    result = build_rom(rom, cat, man)

    assert not result.ok
    hit, = result.report["interior_references"]
    assert hit == {
        "entry": "demo.inplace",
        "copy": f"0x{synthetic_rom.strcpy_str_offset:X}",
        "site": "0x5080",
        "target": f"0x{inner:X}",
        "state": "inplace",
        "classification": "unknown",
    }
    assert any("0x5080" in problem and "unknown" in problem for problem in result.problems)
    assert result.report["counts"]["interior_references"] == 1


def test_reviewed_incidental_data_passes_but_real_readers_still_block(synthetic_rom):
    rom, inner, cat, man = _inplace_with_inner_pointer(synthetic_rom)

    passed = build_rom(rom, cat, man, pointer_review={(0x5080, inner): "data"})
    assert passed.ok
    assert passed.report["interior_references"][0]["classification"] == "data"

    for kind in ("script", "table", "literal", "entry"):
        blocked = build_rom(rom, cat, man, pointer_review={(0x5080, inner): kind})
        assert not blocked.ok, kind
        assert blocked.report["interior_references"][0]["classification"] == kind


def test_stale_or_invalid_review_is_a_problem(synthetic_rom):
    rom, inner, cat, man = _inplace_with_inner_pointer(synthetic_rom)

    stale = build_rom(rom, cat, man, pointer_review={(0x5080, inner): "data", (0x5090, inner): "data"})
    assert not stale.ok
    assert any("no longer matches" in problem and "0x5090" in problem for problem in stale.problems)

    invalid = build_rom(rom, cat, man, pointer_review={(0x5080, inner): "maybe"})
    assert not invalid.ok
    assert any("invalid pointer class" in problem for problem in invalid.problems)


def test_copy_left_behind_by_a_relocation_is_scanned_too(synthetic_rom):
    rom = bytearray(synthetic_rom.rom)
    inner = synthetic_rom.dialog_str_offset + 6
    struct.pack_into("<I", rom, 0x5090, ROM_BASE + inner)
    cat_entry, man_entry = item("demo.grow", "Hello [#FD01]!", "Hallo [#FD01], willkommen!",
                                synthetic_rom.dialog_str_offset, [synthetic_rom.dialog_aligned_ptr])

    result = build_rom(rom, catalog(cat_entry), manifest(man_entry))

    assert not result.ok
    hit, = result.report["interior_references"]
    assert (hit["site"], hit["state"]) == ("0x5090", "relocated")


def test_unchanged_layout_has_no_interior_findings(synthetic_rom):
    first_entry, first_manifest = item("demo.inplace", "Go back now", "Zurück", synthetic_rom.strcpy_str_offset, [0x210C])
    second_entry, second_manifest = item("demo.grow", "Hello [#FD01]!", "Hallo [#FD01], willkommen!",
                                         synthetic_rom.dialog_str_offset,
                                         [synthetic_rom.dialog_aligned_ptr, synthetic_rom.dialog_xse_ptr])

    result = build_rom(synthetic_rom.rom, catalog(first_entry, second_entry), manifest(first_manifest, second_manifest))

    assert result.ok
    assert result.report["interior_references"] == []
    assert result.report["missing_relocations"] == []


def _grown_with_table_literal(layout):
    rom = bytearray(layout.rom)
    struct.pack_into("<I", rom, layout.table_literal_site, ROM_BASE + layout.dialog_str_offset)
    cat_entry, man_entry = item("demo.grow", "Hello [#FD01]!", "Hallo [#FD01], willkommen!",
                                layout.dialog_str_offset, [layout.dialog_aligned_ptr, layout.table_literal_site])
    return rom, catalog(cat_entry), manifest(man_entry)


def test_skipped_reader_is_listed_as_missing_relocation(synthetic_rom):
    rom, cat, man = _grown_with_table_literal(synthetic_rom)

    result = build_rom(rom, cat, man)

    assert result.ok  # default: reported, not fatal
    site = f"0x{synthetic_rom.table_literal_site:X}"
    assert result.report["missing_relocations"] == [
        {"entry": "demo.grow", "site": site, "reason": "table_base",
         "copy": f"0x{synthetic_rom.dialog_str_offset:X}"}
    ]
    assert result.report["relocations"]["demo.grow"]["skipped"] == [{"site": site, "reason": "table_base"}]
    assert result.report["counts"]["missing_relocations"] == 1


def test_strict_relocations_turn_missing_relocations_into_problems(synthetic_rom):
    rom, cat, man = _grown_with_table_literal(synthetic_rom)

    result = build_rom(rom, cat, man, strict_relocations=True)

    assert not result.ok
    assert any("table_base" in problem and "source text" in problem for problem in result.problems)


def test_skip_reasons_separate_readers_from_graphics_and_stale_words(synthetic_rom):
    rom = bytearray(synthetic_rom.rom)
    expected = ROM_BASE + synthetic_rom.dialog_str_offset
    struct.pack_into("<I", rom, 0x100, expected)  # header
    struct.pack_into("<I", rom, synthetic_rom.table_literal_site, expected)  # table base
    struct.pack_into("<I", rom, 0x5060, 0)  # no ROM address: never a copy, never a site to skip
    sites = [synthetic_rom.dialog_aligned_ptr, 0x100, synthetic_rom.table_literal_site, 0x4017, 0x5060]
    cat_entry, man_entry = item("demo.grow", "Hello [#FD01]!", "Hallo [#FD01], willkommen!",
                                synthetic_rom.dialog_str_offset, sites)

    result = build_rom(rom, catalog(cat_entry), manifest(man_entry))

    reasons = {row["site"]: row["reason"] for row in result.report["relocations"]["demo.grow"]["skipped"]}
    assert reasons == {"0x100": "header", f"0x{synthetic_rom.table_literal_site:X}": "table_base", "0x4017": "gfx"}
    missing = {row["site"] for row in result.report["missing_relocations"]}
    assert missing == {"0x100", f"0x{synthetic_rom.table_literal_site:X}"}  # graphics words are not readers


def test_cli_pointer_review_and_strict_switch(tmp_path, capsys):
    from glyphwerk.cli import main

    layout = build_synthetic_rom()
    rom, inner, cat, man = _inplace_with_inner_pointer(layout)
    rom_path, cat_path, man_path, out_path = (tmp_path / n for n in ("in.gba", "cat.json", "man.json", "out.gba"))
    rom_path.write_bytes(rom)
    cat_path.write_text(json.dumps(cat), encoding="utf-8")
    man_path.write_text(json.dumps(man), encoding="utf-8")
    cmd = ["l10n", "build", "--catalog", str(cat_path), "--rom", str(rom_path), "--manifest", str(man_path),
           "--out", str(out_path)]

    assert main(cmd) == 1 and not out_path.exists()
    review = tmp_path / "review.json"
    review.write_text(json.dumps({"references": [
        {"source": "0x5080", "target": f"0x{inner:X}", "classification": "data"}]}), encoding="utf-8")
    assert main(cmd + ["--pointer-review", str(review)]) == 0 and out_path.exists()
    capsys.readouterr()

    grown_rom, grown_cat, grown_man = _grown_with_table_literal(layout)
    rom_path.write_bytes(grown_rom)
    cat_path.write_text(json.dumps(grown_cat), encoding="utf-8")
    man_path.write_text(json.dumps(grown_man), encoding="utf-8")
    strict_out = tmp_path / "strict.gba"
    strict = ["l10n", "build", "--catalog", str(cat_path), "--rom", str(rom_path), "--manifest", str(man_path),
              "--out", str(strict_out), "--strict-relocations"]
    assert main(strict) == 1 and not strict_out.exists()
    assert json.loads(capsys.readouterr().out.splitlines()[0])["missing_relocations"] == 1


def test_shared_suffix_entry_is_not_an_interior_reference(synthetic_rom):
    """A second entry that starts inside a grown string owns that word."""
    rom, inner, _cat, _man = _inplace_with_inner_pointer(synthetic_rom)
    outer, outer_manifest = item("demo.outer", "Go back now", "Komm bitte zurück",
                                 synthetic_rom.strcpy_str_offset, [0x210C])
    suffix, suffix_manifest = item("demo.suffix", "back now", "zurück", inner, [0x5080])

    result = build_rom(rom, catalog(outer, suffix), manifest(outer_manifest, suffix_manifest))

    assert result.report["interior_references"] == []
    assert result.ok


def test_shared_suffix_copy_inside_another_string_is_relocated(synthetic_rom):
    """The tail of a longer message can be an entry of its own: it moves aside."""
    rom = bytearray(synthetic_rom.rom)
    inner = synthetic_rom.strcpy_str_offset + 3  # "back now" inside "Go back now"
    struct.pack_into("<I", rom, 0x5080, ROM_BASE + inner)
    outer, outer_manifest = item(
        "demo.outer", "Go back now", "Komm zurück", synthetic_rom.strcpy_str_offset, [0x210C]
    )
    suffix, suffix_manifest = item("demo.suffix", "back now", "zurück", inner, [0x5080])

    result = build_rom(rom, catalog(outer, suffix), manifest(outer_manifest, suffix_manifest))

    assert result.ok, result.problems
    assert "demo.outer" not in result.report["relocations"]
    relocation = result.report["relocations"]["demo.suffix"]
    assert int(relocation["destination"], 16) != inner
    assert relocation["sites_updated"] == 1
    assert struct.unpack_from("<I", result.rom, 0x5080)[0] == ROM_BASE + int(relocation["destination"], 16)


def test_unchanged_shared_suffix_inside_a_changed_string_blocks_the_build(synthetic_rom):
    """An untranslated suffix nested in a translated string must not pass.

    The outer text shrinks and is written back with padding over its whole
    footprint, so the suffix bytes inside it are overwritten. The word that
    points at the suffix then reads a cut German fragment; the build has to
    report it instead of treating the suffix start as a reader of its own.
    """
    rom, inner, _cat, _man = _inplace_with_inner_pointer(synthetic_rom)
    outer, outer_manifest = item("demo.outer", "Go back now", "Geh jetzt",
                                 synthetic_rom.strcpy_str_offset, [0x210C])
    suffix = {"id": "demo.suffix", "source": "back now", "target": ""}
    suffix_manifest = {"id": "demo.suffix", "offset": inner,
                       "sites": [{"offset": 0x5080, "kind": "aligned", "aligned": True}]}

    result = build_rom(rom, catalog(outer, suffix), manifest(outer_manifest, suffix_manifest))

    assert not result.ok
    assert result.report["interior_references"]
    assert any("0x5080" in problem for problem in result.problems)


def test_reader_starts_lists_only_copies_that_got_the_new_bytes() -> None:
    from glyphwerk.l10n_build import _reader_starts

    work = [
        {"id": "inplace", "changed": True, "copies": {0x10: [0x100], 0x20: [0x200]},
         "written": [0x10]},
        {"id": "relocated", "changed": True, "copies": {0x30: [0x300]}, "written": []},
        {"id": "skipped", "changed": True, "copies": {0x40: [0x400]}, "written": []},
        {"id": "unchanged", "changed": False, "copies": {0x50: [0x500]}, "written": []},
    ]
    relocations = {
        "relocated": {"sites_updated": [0x300]},
        "skipped": {"sites_updated": []},
    }

    assert _reader_starts(work, relocations) == {0x10, 0x30}


def test_a_growing_outer_string_moves_its_shared_suffix(synthetic_rom):
    """Both strings move; neither may be mistaken for a cut of the other."""
    rom = bytearray(synthetic_rom.rom)
    inner = synthetic_rom.strcpy_str_offset + 3  # "back now" inside "Go back now"
    struct.pack_into("<I", rom, 0x5080, ROM_BASE + inner)
    outer, outer_manifest = item(
        "demo.outer", "Go back now", "Bitte geh jetzt zurück", synthetic_rom.strcpy_str_offset, [0x210C]
    )
    suffix, suffix_manifest = item("demo.suffix", "back now", "zurück", inner, [0x5080])

    result = build_rom(rom, catalog(outer, suffix), manifest(outer_manifest, suffix_manifest))

    assert result.ok, result.problems
    assert set(result.report["relocations"]) == {"demo.outer", "demo.suffix"}
    assert result.report["interior_references"] == []
    moved = int(result.report["relocations"]["demo.suffix"]["destination"], 16)
    assert struct.unpack_from("<I", result.rom, 0x5080)[0] == ROM_BASE + moved
