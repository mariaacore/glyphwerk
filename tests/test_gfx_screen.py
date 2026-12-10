"""Tests for the full-screen baked-text job (``glyphwerk.gfx.screen``).

Every fixture is synthetic: two 256x256 palette-index images, a two-colour
baked alphabet with a one-pixel drop shadow, a compressed tile block, a 32x32
tilemap and a 256-KB ROM of free ``FF`` space. No game data is involved.
"""
from __future__ import annotations

import json
import struct

import pytest

from glyphwerk.gfx.lz77 import compress_lz77
from glyphwerk.gfx.png import read_png
from glyphwerk.gfx.screen import (
    TILE_BYTES,
    Line,
    ScreenJob,
    _expect_pointer,
    _verify_pointers,
    advances,
    alphabet_from_dict,
    alphabet_to_dict,
    apply,
    compose_tiles,
    core_runs,
    decode_screen,
    find_screens,
    harvest,
    load_jobs_from_dict,
    main,
    merge,
    preview_path,
    render_line,
    replay,
    screen_png,
    transcribe,
)
from glyphwerk.gfx.screen import main as screen_main

GBA_BASE = 0x08000000
SIZE = 256
BACKGROUND = 1
GREY, GREY_SHADOW = 2, 3
RED, RED_SHADOW = 4, 5


def _art(pattern: list[str], *, width: int | None = None) -> tuple[str, ...]:
    """Turn a core-only ``#`` sketch into 16-row art with a right drop shadow."""
    height = 16
    wide = width or max(len(row) for row in pattern) + 1
    grid = [["."] * wide for _ in range(height)]
    for y, row in enumerate(pattern):
        for x, cell in enumerate(row):
            if cell == "#":
                grid[y][x] = "1"
    for y in range(len(pattern)):
        for x in range(len(pattern[y])):
            if pattern[y][x] == "#" and x + 1 < wide and grid[y][x + 1] == ".":
                grid[y][x + 1] = "2"
    return tuple("".join(row) for row in grid)


LETTERS = {
    "A": _art(["##", "#.", "##"]),
    "B": _art(["##", "##", "##"]),
    ".": _art(["#"]),
    "F": _art(["##"]),          # the wide sentence period (harvested as ".final")
}


def _draw(pixels: bytearray, top: int, text: str, core: int, shadow: int,
          *, start: int = 8, space: int = 6) -> int:
    x = start
    for char in text:
        if char == " ":
            x += space
            continue
        art = LETTERS[char]
        for dy, row in enumerate(art):
            for dx, cell in enumerate(row):
                if cell == "1":
                    pixels[(top + dy) * SIZE + x + dx] = core
                elif cell == "2":
                    pixels[(top + dy) * SIZE + x + dx] = shadow
        x += len(art[0]) + 1
    return x


def _blank_pixels() -> bytearray:
    return bytearray([BACKGROUND] * (SIZE * SIZE))


def _image() -> bytearray:
    """Two lines: a sentence-final period and a three-dot ellipsis."""
    pixels = _blank_pixels()
    _draw(pixels, 8, "AAF", GREY, GREY_SHADOW)
    _draw(pixels, 32, "B...", RED, RED_SHADOW)
    return pixels


def _entries(tilemap: bytes) -> list[int]:
    return [struct.unpack_from("<H", tilemap, 2 * i)[0] for i in range(1024)]


def _streams(pixels: bytearray) -> tuple[bytes, bytes, int]:
    return compose_tiles(pixels, bytes([BACKGROUND * 0x11]) * 32, [0] * 1024, size=SIZE)


def _rom(images: list[bytearray], *, size: int = 0x40000) -> tuple[bytearray, list[tuple[int, int, int, int]]]:
    """Place each screen's two LZ77 streams with aligned pointer words."""
    rom = bytearray(b"\xff" * size)
    meta = []
    cursor = 0x2000
    for index, pixels in enumerate(images):
        tiles, tilemap, _added = _streams(pixels)
        packed, packed_map = compress_lz77(tiles), compress_lz77(tilemap)
        sheet = cursor
        rom[sheet:sheet + len(packed)] = packed
        map_offset = sheet + len(packed) + 0x80
        rom[map_offset:map_offset + len(packed_map)] = packed_map
        site = 0x200 + index * 8
        map_site = site + 4
        struct.pack_into("<I", rom, site, 0x08000000 + sheet)
        struct.pack_into("<I", rom, map_site, 0x08000000 + map_offset)
        meta.append((sheet, map_offset, site, map_site))
        cursor = map_offset + len(packed_map) + 0x200
    return rom, meta


def _job(name: str, sheet: int, map_offset: int, lines: list[Line], *,
         sheet_site: int, map_site: int, gap: int = 1,
         relocate: bool = False) -> ScreenJob:
    return ScreenJob(name, sheet, map_offset, tuple(lines),
                     sheet_pointers=(sheet_site,), map_pointers=(map_site,),
                     background=BACKGROUND, space=6, start=8, gap=gap,
                     box=(8, 232), relocate=relocate)


def _lines() -> list[Line]:
    return [
        Line(8, "AA.", "B...", GREY, GREY_SHADOW),
        Line(32, "B...", "AA.", RED, RED_SHADOW),
    ]


def test_harvest_splits_on_core_and_keeps_the_shadow() -> None:
    pixels = _image()
    assert len(core_runs(pixels, SIZE, 8, GREY)) == 3
    glyphs, measured = harvest([Line(8, "AA.", "AA.", GREY, GREY_SHADOW)], pixels)
    # The shadow column is part of the art, so A is wider than its core.
    assert "2" in "".join(glyphs["A"])
    assert len(measured) == 1


def test_period_pair_does_not_depend_on_merge_order() -> None:
    ellipsis = _blank_pixels()
    _draw(ellipsis, 8, "B...", RED, RED_SHADOW)
    narrow = harvest([Line(8, "B...", "", RED, RED_SHADOW)], ellipsis)[0]
    sentence = _blank_pixels()
    _draw(sentence, 8, "AAF", GREY, GREY_SHADOW)
    wide = harvest([Line(8, "AA.", "", GREY, GREY_SHADOW)], sentence)[0]
    assert ".final" not in wide          # one art only: the wide period is "."

    left: dict = {}
    merge(left, wide)
    merge(left, narrow)
    right: dict = {}
    merge(right, narrow)
    merge(right, wide)
    assert left == right
    assert len(left["."][0]) < len(left[".final"][0])


def test_a_final_period_uses_the_wide_art() -> None:
    glyphs, _measured = harvest(
        [Line(8, "AA.", "", GREY, GREY_SHADOW), Line(32, "B...", "", RED, RED_SHADOW)],
        _image())
    adv = advances(glyphs)
    pixels = _blank_pixels()
    render_line(glyphs, adv, pixels, Line(8, "AA.", "A.", GREY, GREY_SHADOW), "A.")
    # A advances three pixels of art plus the gap, so the period starts at x=12;
    # the wide final period has two core pixels and one shadow pixel.
    assert pixels[8 * SIZE + 12] == GREY and pixels[8 * SIZE + 13] == GREY
    assert pixels[8 * SIZE + 14] == GREY_SHADOW


def test_compose_tiles_reuses_an_existing_pattern() -> None:
    pixels = _image()
    tiles, tilemap, added = _streams(pixels)
    assert added > 0
    again, same_map, second = compose_tiles(pixels, tiles, _entries(tilemap), size=SIZE)
    assert second == 0
    assert again == tiles
    assert same_map == tilemap


def test_decode_screen_needs_a_full_tilemap() -> None:
    rom, meta = _rom([_image()])
    sheet, map_offset, _site, _map_site = meta[0]
    rom[map_offset:map_offset + 4] = compress_lz77(b"\0" * 8)
    with pytest.raises(ValueError, match="1024"):
        decode_screen(rom, sheet, map_offset)


def test_a_decoded_screen_writes_as_a_png() -> None:
    """A preview keeps every palette index, so the art can be looked at."""
    rom, meta = _rom([_image()])
    pixels, _stored, _map_stored = decode_screen(rom, meta[0][0], meta[0][1])
    blob = screen_png(pixels)
    assert blob.startswith(b"\x89PNG\r\n\x1a\n")
    image = read_png(blob)
    assert (image.width, image.height) == (SIZE, SIZE)
    assert image.at(8, 8) == GREY          # first inked pixel of "AAF"
    assert image.at(0, 0) == BACKGROUND    # untouched corner keeps its index


def test_the_preview_refuses_a_short_screen() -> None:
    with pytest.raises(ValueError, match="expected 65536"):
        screen_png(b"\x01" * 16)


def test_the_preview_refuses_a_moved_pointer(tmp_path) -> None:
    """A build that moved the sheet must not be previewed under the old name."""
    rom, meta = _rom([_image()])
    sheet, map_offset, sheet_site, map_site = meta[0]
    struct.pack_into("<I", rom, sheet_site, 0x08000000 + map_offset)
    job = _job("warn", sheet, map_offset, _lines(), sheet_site=sheet_site,
               map_site=map_site)
    with pytest.raises(ValueError, match="pointer at"):
        _verify_pointers(bytes(rom), job)


def test_the_cli_writes_one_png_per_screen(tmp_path) -> None:
    rom, meta = _rom([_image()])
    sheet, map_offset, sheet_site, map_site = meta[0]
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps({"jobs": [{
        "name": "warn", "sheet": hex(sheet), "map": hex(map_offset),
        "sheet_pointers": [hex(sheet_site)], "map_pointers": [hex(map_site)],
        "background": BACKGROUND, "space": 6, "start": 8, "gap": 1,
        "box": [8, 232],
        "lines": [{"top": 8, "core": GREY, "edge": GREY_SHADOW,
                   "text": "AAF", "new_text": "AAF"}],
    }]}), encoding="utf-8")
    rom_path = tmp_path / "rom.gba"
    rom_path.write_bytes(bytes(rom))
    out = tmp_path / "png"
    assert main(["--rom", str(rom_path), "--job", str(jobs), "--png", str(out)]) == 0
    written = sorted(path.name for path in out.glob("*.png"))
    assert written == ["warn.png"]
    image = read_png((out / "warn.png").read_bytes())
    assert image.at(8, 8) == GREY


def test_the_preview_and_the_check_can_run_together(tmp_path) -> None:
    """Both flags in one call: preview first, then the measuring pass."""
    rom, meta = _rom([_image()])
    sheet, map_offset, sheet_site, map_site = meta[0]
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps({"jobs": [{
        "name": "warn", "sheet": hex(sheet), "map": hex(map_offset),
        "sheet_pointers": [hex(sheet_site)], "map_pointers": [hex(map_site)],
        "background": BACKGROUND, "space": 6, "start": 8, "gap": 1,
        "box": [8, 232],
        "lines": [{"top": 8, "core": GREY, "edge": GREY_SHADOW,
                   "text": "AAF", "new_text": "AAF"}],
    }]}), encoding="utf-8")
    rom_path = tmp_path / "rom.gba"
    rom_path.write_bytes(bytes(rom))
    out = tmp_path / "png"
    assert main(["--rom", str(rom_path), "--job", str(jobs), "--png", str(out),
                 "--check"]) == 0
    assert (out / "warn.png").is_file()


def test_a_job_name_cannot_leave_the_preview_folder(tmp_path) -> None:
    """A name from the job file is a file name, not a path."""
    assert preview_path(tmp_path, "warn") == tmp_path / "warn.png"
    for bad in ("", ".", "..", "../warn", "sub/warn", " warn",
                "warn\\evil", "war\0n"):
        with pytest.raises(ValueError, match="is not a file name"):
            preview_path(tmp_path, bad)


def test_two_jobs_with_the_same_name_are_refused(tmp_path) -> None:
    """Case counts: macOS and Windows would write the same file."""
    rom, meta = _rom([_image()])
    sheet, map_offset, sheet_site, map_site = meta[0]
    row = {"name": "warn", "sheet": hex(sheet), "map": hex(map_offset),
           "sheet_pointers": [hex(sheet_site)], "map_pointers": [hex(map_site)],
           "background": BACKGROUND, "space": 6, "start": 8, "gap": 1,
           "box": [8, 232],
           "lines": [{"top": 8, "core": GREY, "edge": GREY_SHADOW,
                      "text": "AAF", "new_text": "AAF"}]}
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps({"jobs": [row, dict(row, name="Warn")]}),
                    encoding="utf-8")
    rom_path = tmp_path / "rom.gba"
    rom_path.write_bytes(bytes(rom))
    with pytest.raises(ValueError, match="two job files"):
        main(["--rom", str(rom_path), "--job", str(jobs),
              "--png", str(tmp_path / "png")])


def test_expect_pointer_rejects_a_stale_word() -> None:
    rom, meta = _rom([_image()])
    _sheet, _map, site, _map_site = meta[0]
    with pytest.raises(ValueError, match="pointer at"):
        _expect_pointer(rom, site, 0x123456)


def test_apply_repaints_relocates_and_round_trips() -> None:
    images = [_image(), _image()]
    rom, meta = _rom(images)
    jobs = [_job("warn", meta[0][0], meta[0][1], _lines(), sheet_site=meta[0][2],
                 map_site=meta[0][3], relocate=True),
            _job("error", meta[1][0], meta[1][1], _lines(), sheet_site=meta[1][2],
                 map_site=meta[1][3], relocate=True)]
    patched, reports = apply(bytes(rom), jobs)
    assert [report.name for report in reports] == ["warn", "error"]
    # The German text is longer than the English placeholder, so at least one
    # stream must have moved and its pointer word must follow.
    assert any("->" in report.sheet_place or "->" in report.map_place for report in reports)

    def target(place: str) -> int:
        return int(place.split("->")[1].strip().split(" ")[0], 16) if "->" in place \
            else int(place.split(" ")[0], 16)

    for report, (_sheet, _map, site, map_site) in zip(reports, meta, strict=True):
        sheet_target = target(report.sheet_place)
        map_target = target(report.map_place)
        assert int.from_bytes(patched[site:site + 4], "little") == 0x08000000 + sheet_target
        assert int.from_bytes(patched[map_site:map_site + 4], "little") == 0x08000000 + map_target
        # The report names the sites that were rewritten by the move.
        assert report.rewritten == {"sheet": [site] if "->" in report.sheet_place else [],
                                    "map": [map_site] if "->" in report.map_place else []}
        decoded, _stored, _map = decode_screen(patched, sheet_target, map_target)
        # The German line keeps the same number of ink runs as its letters.
        assert len(core_runs(decoded, SIZE, 8, GREY)) == len("B...")
        assert len(core_runs(decoded, SIZE, 32, RED)) == len("AA.")


def test_apply_refuses_missing_glyph() -> None:
    rom, meta = _rom([_image()])
    line = Line(8, "AA.", "Z.", GREY, GREY_SHADOW)
    jobs = [_job("bad", meta[0][0], meta[0][1], [line], sheet_site=meta[0][2],
                 map_site=meta[0][3])]
    with pytest.raises(ValueError, match="missing glyphs"):
        apply(bytes(rom), jobs)


def test_jobs_must_agree_on_the_gap() -> None:
    rom, meta = _rom([_image(), _image()])
    jobs = [_job("a", meta[0][0], meta[0][1], _lines(), sheet_site=meta[0][2],
                 map_site=meta[0][3], gap=1),
            _job("b", meta[1][0], meta[1][1], _lines(), sheet_site=meta[1][2],
                 map_site=meta[1][3], gap=2)]
    with pytest.raises(ValueError, match="disagree about the letter gap"):
        apply(bytes(rom), jobs)


def test_manifest_defaults_and_job_override() -> None:
    data = {
        "background": 1, "space": 6, "start": 8, "gap": 1, "box": [8, 232],
        "jobs": [{"name": "one", "sheet": "0x1000", "map": "0x2000",
                  "space": 4,
                  "lines": [{"top": 8, "core": 2, "edge": 3,
                             "text": "AA.", "new_text": "B."}]}],
    }
    _manifest, jobs = load_jobs_from_dict(data, "test.json")
    assert jobs[0].background == 1
    assert jobs[0].box == (8, 232)
    assert jobs[0].space == 4
    assert jobs[0].lines[0].new_text == "B."


def test_a_pinned_source_hash_is_enforced() -> None:
    rom, meta = _rom([_image()])
    line = Line(8, "AA.", "AA.", GREY, GREY_SHADOW)
    job = ScreenJob("warn", meta[0][0], meta[0][1], (line,), background=BACKGROUND,
                    source_sha256="0" * 64)
    with pytest.raises(ValueError, match="job expects"):
        apply(bytes(rom), [job])


def test_growth_without_relocate_is_refused() -> None:
    """A grown stream must not be moved by accident: the job has to opt in."""
    rom, meta = _rom([_image()])
    job = _job("warn", meta[0][0], meta[0][1], _lines(), sheet_site=meta[0][2],
               map_site=meta[0][3])
    with pytest.raises(ValueError, match="grows from .* to .*relocate"):
        apply(bytes(rom), [job])


def test_growth_without_listed_pointers_is_refused() -> None:
    """Relocation without a pointer list would rewrite nothing and orphan the text."""
    rom, meta = _rom([_image()])
    job = ScreenJob("warn", meta[0][0], meta[0][1], tuple(_lines()),
                    background=BACKGROUND, space=6, start=8,
                    box=(8, 232), relocate=True)
    with pytest.raises(ValueError, match="lists no sheet_pointers"):
        apply(bytes(rom), [job])


def test_relocation_refuses_a_decoy_word_equal_to_the_old_address() -> None:
    """A second aligned word on the old block means the inventory is incomplete."""
    rom, meta = _rom([_image()])
    sheet, _map_offset, site, map_site = meta[0]
    decoy = 0x180
    struct.pack_into("<I", rom, decoy, 0x08000000 + sheet)
    job = _job("warn", sheet, meta[0][1], _lines(), sheet_site=site,
               map_site=map_site, relocate=True)
    with pytest.raises(ValueError, match=f"word at {decoy:#x} also points at"):
        apply(bytes(rom), [job])


def test_compose_tiles_refuses_an_index_that_reaches_the_flip_bit() -> None:
    """Tile 0x400 would set the x-flip bit instead of a tile index."""
    pixels = bytearray(SIZE * SIZE)
    pixels[0] = 1
    tiles = bytes(0x00 for _ in range(1030 * TILE_BYTES))
    with pytest.raises(ValueError, match="10-bit"):
        compose_tiles(pixels, tiles, [0] * 1024, size=SIZE)


def test_a_flipped_cell_is_written_back_unflipped() -> None:
    """Flip bits are display-only: a rebuilt cell must show the drawn pixels."""
    pixels = _image()
    tiles, tilemap, _added = _streams(pixels)
    flipped = [entry | 0x400 | 0x800 for entry in _entries(tilemap)]
    new_tiles, new_map, added = compose_tiles(pixels, tiles, flipped, size=SIZE)
    entries = _entries(new_map)
    # The cell with the first "A" changed: it lost both flip bits.
    assert entries[1 * 32 + 1] & 0xC00 == 0
    assert any(entry & 0xC00 for entry in entries)   # untouched blanks may keep them
    rom = bytearray(b"\xff" * 0x40000)
    packed, packed_map = compress_lz77(new_tiles), compress_lz77(new_map)
    rom[0x2000:0x2000 + len(packed)] = packed
    rom[0x30000:0x30000 + len(packed_map)] = packed_map
    back, _a, _b = decode_screen(bytes(rom), 0x2000, 0x30000)
    assert bytes(back) == bytes(pixels)


def test_an_unchanged_screen_is_written_in_place() -> None:
    """The common case is the in-place branch: no move, no pointer rewrite."""
    rom, meta = _rom([_image()])
    sheet, map_offset, site, map_site = meta[0]
    lines = [Line(8, "AA.", "AA.", GREY, GREY_SHADOW),
             Line(32, "B...", "B...", RED, RED_SHADOW)]
    job = _job("same", sheet, map_offset, lines, sheet_site=site, map_site=map_site)
    patched, reports = apply(bytes(rom), [job])
    assert "in place" in reports[0].sheet_place
    assert "in place" in reports[0].map_place
    assert reports[0].rewritten == {"sheet": [], "map": []}
    assert int.from_bytes(patched[site:site + 4], "little") == 0x08000000 + sheet
    assert int.from_bytes(patched[map_site:map_site + 4], "little") == 0x08000000 + map_offset


def test_the_wide_sentence_period_counts_its_painted_width() -> None:
    """Advancing by the narrow dot would hide an overrun of the wide period."""
    glyphs, _measured = harvest(
        [Line(8, "AA.", "", GREY, GREY_SHADOW), Line(32, "B...", "", RED, RED_SHADOW)],
        _image())
    adv = advances(glyphs)
    pixels = _blank_pixels()
    end = render_line(glyphs, adv, pixels, Line(8, "AA.", "A.", GREY, GREY_SHADOW), "A.",
                      start=8)
    narrow = adv["."]
    wide = len(glyphs[".final"][0])
    assert end == 8 + adv["A"] + wide + (narrow - len(glyphs["."][0]))


def test_harvest_refuses_a_third_colour_inside_a_letter() -> None:
    pixels = _image()
    pixels[8 * SIZE + 9] = 7                 # a gloss pixel on the first A
    with pytest.raises(ValueError, match="letter 'A' at x=9 y=8 has colour 7"):
        harvest([Line(8, "AA.", "", GREY, GREY_SHADOW)], pixels, field=BACKGROUND)


def test_harvest_without_a_field_keeps_working() -> None:
    """Callers that only measure art (no job background) are not forced to guess."""
    glyphs, _measured = harvest([Line(8, "AA.", "", GREY, GREY_SHADOW)], _image())
    assert "A" in glyphs


def test_the_cli_runs_the_screen_check(tmp_path, capsys) -> None:
    """``glyphwerk gfx screen --check`` is the documented entry point."""
    from glyphwerk.cli import main

    rom, meta = _rom([_image()])
    sheet, map_offset, sheet_site, map_site = meta[0]
    job = {"jobs": [{
        "name": "warn",
        "sheet": f"0x{sheet:X}",
        "map": f"0x{map_offset:X}",
        "sheet_pointers": [f"0x{sheet_site:X}"],
        "map_pointers": [f"0x{map_site:X}"],
        "background": BACKGROUND,
        "space": 6,
        "start": 8,
        "gap": 1,
        "box": [8, 232],
        "lines": [
            {"top": 8, "text": "AA.", "new_text": "B...", "core": GREY, "edge": GREY_SHADOW},
            {"top": 32, "text": "B...", "new_text": "AA.", "core": RED, "edge": RED_SHADOW},
        ],
    }]}
    (tmp_path / "rom.gba").write_bytes(rom)
    (tmp_path / "job.json").write_text(json.dumps(job), encoding="utf-8")

    code = main(["gfx", "screen", "--rom", str(tmp_path / "rom.gba"),
                 "--job", str(tmp_path / "job.json"), "--check"])

    assert code == 0
    assert "arts" in capsys.readouterr().out


def test_the_cli_refuses_a_screen_run_without_an_output_rom(tmp_path) -> None:
    from glyphwerk.cli import main

    rom, meta = _rom([_image()])
    sheet, map_offset, sheet_site, map_site = meta[0]
    job = {"jobs": [{
        "name": "warn", "sheet": f"0x{sheet:X}", "map": f"0x{map_offset:X}",
        "sheet_pointers": [f"0x{sheet_site:X}"], "map_pointers": [f"0x{map_site:X}"],
        "lines": [{"top": 8, "text": "AA.", "new_text": "B...",
                   "core": GREY, "edge": GREY_SHADOW,
                   "source_sha256": ""}],
    }]}
    (tmp_path / "rom.gba").write_bytes(rom)
    (tmp_path / "job.json").write_text(json.dumps(job), encoding="utf-8")

    with pytest.raises(SystemExit):
        main(["gfx", "screen", "--rom", str(tmp_path / "rom.gba"),
              "--job", str(tmp_path / "job.json")])


def test_a_short_band_ignores_the_next_lines_ascenders() -> None:
    """A 12-row band is one text line; the next line starts 16 rows lower."""
    pixels = _blank_pixels()
    for dy in range(12):
        pixels[(8 + dy) * SIZE + 8] = GREY
    for dy in range(12, 16):          # ascenders of the line 16 rows below
        pixels[(8 + dy) * SIZE + 24] = GREY
    assert core_runs(pixels, SIZE, 8, GREY, 12) == [(8, 9)]
    assert core_runs(pixels, SIZE, 8, GREY, 16) == [(8, 9), (24, 25)]
    glyphs, _measured = harvest([Line(8, "A", "A", GREY, GREY_SHADOW)],
                                pixels, height=12, field=BACKGROUND)
    assert len(glyphs["A"]) == 12 and glyphs["A"][0][0] == "1"


def test_a_clipped_last_shadow_is_one_art_per_letter() -> None:
    """The line's last letter loses its shadow column; it is still that letter."""
    pixels = _blank_pixels()
    _draw(pixels, 8, "A", GREY, GREY_SHADOW)
    second = _draw(pixels, 24, "A", GREY, GREY_SHADOW)
    clip = second - 1                 # the shadow column of the last A
    for dy in range(16):
        if pixels[(24 + dy) * SIZE + clip] == GREY_SHADOW:
            pixels[(24 + dy) * SIZE + clip] = BACKGROUND
    full = Line(8, "A", "A", GREY, GREY_SHADOW)
    clipped = Line(24, "A", "A", GREY, GREY_SHADOW)
    forward, measured = harvest([full, clipped], pixels, field=BACKGROUND)
    backward, _ = harvest([clipped, full], pixels, field=BACKGROUND)
    assert forward["A"] == LETTERS["A"] == backward["A"]
    replay(forward, measured, pixels, field=BACKGROUND)


def test_a_shadow_difference_inside_the_art_is_still_refused() -> None:
    """Only the trailing column is clipping; a real shape difference stops."""
    pixels = _blank_pixels()
    _draw(pixels, 8, "A", GREY, GREY_SHADOW)
    _draw(pixels, 24, "B", GREY, GREY_SHADOW)
    with pytest.raises(ValueError, match="two arts"):
        harvest([Line(8, "A", "A", GREY, GREY_SHADOW),
                 Line(24, "A", "A", GREY, GREY_SHADOW)], pixels, field=BACKGROUND)


def test_a_title_font_twenty_rows_tall_is_a_legal_band() -> None:
    """The ending screen's title is 20 rows, so 16 is not the ceiling."""
    base = {"background": BACKGROUND, "space": 19, "start": 42, "box": [40, 238],
            "jobs": [{"name": "end", "sheet": "0x0410B20", "map": "0x0410B94",
                      "lines": [{"top": 66, "core": RED, "edge": RED_SHADOW,
                                 "text": "THE END", "new_text": "ENDE"}]}]}
    base["height"] = 20
    _data, jobs = load_jobs_from_dict(base, "title.json")
    assert jobs[0].height == 20
    base["height"] = 33
    with pytest.raises(ValueError, match="height must be 1..32"):
        load_jobs_from_dict(base, "title.json")
def test_find_screens_reads_a_record_by_its_shape() -> None:
    """The pair is two words: fine, but only if the map indexes real tiles."""
    rom, meta = _rom([_image()])
    sheet, map_offset, site, _map_site = meta[0]
    found = find_screens(rom)
    assert [(ref.sheet, ref.map, ref.pointer_site) for ref in found] == [
        (sheet, map_offset, site)]


def test_find_screens_refuses_a_map_that_points_past_the_sheet() -> None:
    """A word pair whose second stream is not a valid 32x32 map is not a screen."""
    pixels = _image()
    tiles, _tilemap, _added = _streams(pixels)
    packed, bogus_map = compress_lz77(tiles), compress_lz77(b"\xff" * 0x800)
    rom = bytearray(b"\xff" * 0x40000)
    rom[0x2000:0x2000 + len(packed)] = packed
    at = 0x3000
    rom[at:at + len(bogus_map)] = bogus_map
    struct.pack_into("<I", rom, 0x200, GBA_BASE + 0x2000)
    struct.pack_into("<I", rom, 0x204, GBA_BASE + at)
    assert find_screens(rom) == []


def test_find_screens_requires_the_configured_number_of_distinct_tiles() -> None:
    """One tile used 1024 times is a picture of nothing; the shape check is a filter."""
    rom, meta = _rom([_image()])
    assert len(find_screens(rom)) == 1
    assert find_screens(rom, min_tiles=10_000) == []


def test_find_screens_deduplicates_two_records_for_the_same_pair() -> None:
    """Two tables may share a screen; the reader returns it once, at its first site."""
    rom, meta = _rom([_image()])
    sheet, map_offset, site, _map_site = meta[0]
    struct.pack_into("<I", rom, 0x600, GBA_BASE + sheet)
    struct.pack_into("<I", rom, 0x604, GBA_BASE + map_offset)
    found = find_screens(rom)
    assert [(ref.sheet, ref.map, ref.pointer_site) for ref in found] == [
        (sheet, map_offset, site)]


def test_the_cli_lists_the_screens_it_finds(tmp_path, capsys) -> None:
    """`--scan` needs no job and prints the record it found as JSON."""
    rom, meta = _rom([_image()])
    path = tmp_path / "scan.gba"
    path.write_bytes(rom)
    assert main(["--rom", str(path), "--scan"]) == 0
    import json
    data = json.loads(capsys.readouterr().out)
    sheet, map_offset, site, _map_site = meta[0]
    assert data["count"] == 1
    assert data["screens"] == [{"sheet": f"0x{sheet:07X}", "map": f"0x{map_offset:07X}",
                                "pointer_site": f"0x{site:07X}"}]
def _lines_for_read() -> list[Line]:
    """The two fixture lines with ``new_text`` equal to what is drawn.

    The sentence period of the first line is the wide art (stored as
    ``.final``), the three dots of the second line are the narrow one.
    """
    return [
        Line(8, "AA.", "AA.", GREY, GREY_SHADOW),
        Line(32, "B...", "B...", RED, RED_SHADOW),
    ]


def test_transcribe_reads_back_the_drawn_lines() -> None:
    pixels = _image()
    lines = _lines_for_read()
    glyphs, _measured = harvest(lines, pixels)
    read = transcribe(pixels, lines, glyphs)
    assert [(line.top, line.text) for line in read] == [(8, "AA."), (32, "B...")]
    # Both period arts are read as ".", the width keeps them apart.
    assert ".final" in glyphs
    assert all(not line.unknown for line in read)


def test_transcribe_turns_one_blank_between_runs_into_one_space() -> None:
    pixels = _image()
    _draw(pixels, 56, "A A", GREY, GREY_SHADOW)
    glyphs, _measured = harvest([Line(8, "AAF", "AAF", GREY, GREY_SHADOW)], pixels)
    read = transcribe(pixels, [Line(56, "A A", "A A", GREY, GREY_SHADOW)], glyphs)
    # A space is not a wider letter gap: it is painted 6 pixels wide.
    assert read[0].text == "A A"
    assert read[0].unknown == ()


def test_transcribe_names_the_x_of_a_run_it_cannot_match() -> None:
    pixels = _image()
    lines = _lines_for_read()
    glyphs, _measured = harvest(lines, pixels)
    partial = {char: art for char, art in glyphs.items() if char != "B"}
    read = transcribe(pixels, lines, partial)
    # A missing letter is reported at its x, not guessed and not dropped.
    assert read[1].text == "?..."
    assert read[1].unknown == (8,)
    assert read[0].text == "AA."


def test_alphabet_round_trips_through_json() -> None:
    pixels = _image()
    glyphs, _measured = harvest(_lines_for_read(), pixels)
    assert ".final" in glyphs
    restored = alphabet_from_dict(alphabet_to_dict(glyphs), "round trip")
    assert restored == glyphs
    assert ".final" in restored


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "empty alphabet"),
        ({"AB": ["1."]}, "not a single character"),
        ({"A": []}, "has no rows"),
        ({"A": ["1.", ""]}, "empty row"),
        ({"A": ["1.", "1"]}, "different widths"),
        ({"A": ["1x"]}, "uses \\['x'\\]"),
    ],
)
def test_alphabet_from_dict_refuses_art_it_cannot_read(data: dict,
                                                       message: str) -> None:
    with pytest.raises(ValueError, match=message):
        alphabet_from_dict(data, "test alphabet")


def test_read_cli_writes_a_report_and_fails_on_a_mismatch(tmp_path) -> None:
    rom, meta = _rom([_image()])
    sheet, map_offset, site, map_site = meta[0]
    rom_path = tmp_path / "fixture.gba"
    rom_path.write_bytes(bytes(rom))
    job = {
        "name": "demo", "sheet": hex(sheet), "map": hex(map_offset),
        "sheet_pointers": [hex(site)], "map_pointers": [hex(map_site)],
        "background": BACKGROUND, "space": 6, "start": 8, "gap": 1,
        "box": [8, 232],
        "lines": [{"top": 8, "core": GREY, "edge": GREY_SHADOW,
                   "text": "AA.", "new_text": "AA."},
                  {"top": 32, "core": RED, "edge": RED_SHADOW,
                   "text": "B...", "new_text": "B..."}],
    }
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    alphabet_path = tmp_path / "alphabet.json"
    report_path = tmp_path / "read.json"

    assert screen_main(["--rom", str(rom_path), "--job", str(job_path),
                        "--check", "--alphabet", str(alphabet_path)]) == 0
    written = json.loads(alphabet_path.read_text(encoding="utf-8"))
    assert alphabet_from_dict(written["alphabet"]) == harvest(
        _lines_for_read(), _image())[0]

    assert screen_main(["--rom", str(rom_path), "--job", str(job_path),
                        "--alphabet", str(alphabet_path), "--read",
                        "--report", str(report_path)]) == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert report["matched"] == 2

    job["lines"][0]["new_text"] = "ZZ"
    job_path.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    assert screen_main(["--rom", str(rom_path), "--job", str(job_path),
                        "--alphabet", str(alphabet_path), "--read",
                        "--report", str(report_path)]) == 1
    assert json.loads(report_path.read_text(encoding="utf-8"))["matched"] == 1


def test_read_cli_needs_an_alphabet(tmp_path) -> None:
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps({"jobs": [{"name": "demo", "sheet": "0x1000",
                                              "map": "0x2000", "lines": [
                                                  {"top": 8, "core": 2, "edge": 3,
                                                   "text": "A", "new_text": "A"}]}]}),
                        encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        screen_main(["--rom", str(job_path), "--job", str(job_path), "--read"])


def _read_job(sheet: int, map_offset: int, site: int, map_site: int) -> dict:
    return {
        "name": "demo", "sheet": hex(sheet), "map": hex(map_offset),
        "sheet_pointers": [hex(site)], "map_pointers": [hex(map_site)],
        "background": BACKGROUND, "space": 6, "start": 8, "gap": 1,
        "box": [8, 232],
        "lines": [{"top": 8, "core": GREY, "edge": GREY_SHADOW,
                   "text": "AA.", "new_text": "AA."},
                  {"top": 32, "core": RED, "edge": RED_SHADOW,
                   "text": "B...", "new_text": "B..."}],
    }


def test_read_follows_the_pointer_words_of_a_moved_screen(tmp_path) -> None:
    rom, meta = _rom([_image()])
    sheet, map_offset, site, map_site = meta[0]
    rom_path = tmp_path / "fixture.gba"
    rom_path.write_bytes(bytes(rom))
    alphabet_path = tmp_path / "alphabet.json"
    alphabet_path.write_text(json.dumps({"alphabet": alphabet_to_dict(
        harvest(_lines_for_read(), _image())[0])}), encoding="utf-8")
    # The offsets are stale on purpose: a rewritten screen that grew has moved,
    # and only its listed pointer words know where it is now.
    job = _read_job(sheet - 0x40, map_offset - 0x40, site, map_site)
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    assert screen_main(["--rom", str(rom_path), "--job", str(job_path),
                        "--alphabet", str(alphabet_path), "--read"]) == 0


def test_read_refuses_listed_pointers_that_disagree(tmp_path) -> None:
    rom, meta = _rom([_image()])
    sheet, map_offset, site, map_site = meta[0]
    decoy = 0x300
    struct.pack_into("<I", rom, decoy, 0x08000000 + sheet + 0x20)
    job = _read_job(sheet, map_offset, site, map_site)
    job["sheet_pointers"].append(hex(decoy))
    rom_path = tmp_path / "fixture.gba"
    rom_path.write_bytes(bytes(rom))
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    alphabet_path = tmp_path / "alphabet.json"
    alphabet_path.write_text(json.dumps({"alphabet": alphabet_to_dict(
        harvest(_lines_for_read(), _image())[0])}), encoding="utf-8")
    with pytest.raises(ValueError, match="sheet pointers disagree"):
        screen_main(["--rom", str(rom_path), "--job", str(job_path),
                     "--alphabet", str(alphabet_path), "--read"])


def test_check_height_sets_the_band_rows(tmp_path) -> None:
    rom, meta = _rom([_image()])
    sheet, map_offset, site, map_site = meta[0]
    rom_path = tmp_path / "fixture.gba"
    rom_path.write_bytes(bytes(rom))
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps({"jobs": [_read_job(sheet, map_offset, site,
                                                      map_site)]}),
                        encoding="utf-8")
    alphabet_path = tmp_path / "alphabet.json"
    assert screen_main(["--rom", str(rom_path), "--job", str(job_path),
                        "--check", "--height", "12",
                        "--alphabet", str(alphabet_path)]) == 0
    written = json.loads(alphabet_path.read_text(encoding="utf-8"))["alphabet"]
    # The Link screens paint a 12-row band; the flag, not the fixture, sets it.
    assert {len(rows) for rows in written.values()} == {12}


def _clear_shadow(pixels: bytearray, top: int, x: int, art: tuple[str, ...]) -> None:
    """Drop the shadow column of one drawn letter, as the game clips a line end."""
    for dy, row in enumerate(art):
        if row[-1] != ".":
            pixels[(top + dy) * SIZE + x + len(row) - 1] = BACKGROUND


def test_harvest_keeps_the_full_art_of_a_clipped_last_letter() -> None:
    pixels = _blank_pixels()
    _draw(pixels, 8, "AA", GREY, GREY_SHADOW)
    _clear_shadow(pixels, 8, 12, LETTERS["A"])      # second A ends the line
    glyphs, _measured = harvest([Line(8, "AA", "", GREY, GREY_SHADOW)], pixels)
    # The clipped run must not become a second art: the full one wins.
    assert glyphs["A"] == LETTERS["A"]


def test_harvest_keeps_the_full_art_whatever_the_line_order() -> None:
    pixels = _blank_pixels()
    _draw(pixels, 8, "BA", GREY, GREY_SHADOW)
    _clear_shadow(pixels, 8, 12, LETTERS["A"])      # clipped run measured first
    _draw(pixels, 32, "AA", GREY, GREY_SHADOW)
    glyphs, _measured = harvest([Line(8, "BA", "", GREY, GREY_SHADOW),
                                 Line(32, "AA", "", GREY, GREY_SHADOW)], pixels)
    assert glyphs["A"] == LETTERS["A"]
    assert glyphs["B"] == LETTERS["B"]


def test_harvest_still_refuses_a_clipped_shadow_mid_line() -> None:
    pixels = _blank_pixels()
    _draw(pixels, 8, "AAA", GREY, GREY_SHADOW)
    _clear_shadow(pixels, 8, 8, LETTERS["A"])       # first A is not a line end
    with pytest.raises(ValueError, match="letter 'A' has two arts"):
        harvest([Line(8, "AAA", "", GREY, GREY_SHADOW)], pixels)


def test_transcribe_tolerates_the_clipped_shadow_only_at_the_line_end() -> None:
    end = _blank_pixels()
    _draw(end, 8, "AA", GREY, GREY_SHADOW)
    _clear_shadow(end, 8, 12, LETTERS["A"])
    read = transcribe(end, [Line(8, "", "", GREY, GREY_SHADOW)], {"A": LETTERS["A"]})
    assert (read[0].text, read[0].unknown) == ("AA", ())

    middle = _blank_pixels()
    _draw(middle, 8, "AA", GREY, GREY_SHADOW)
    _clear_shadow(middle, 8, 8, LETTERS["A"])
    read = transcribe(middle, [Line(8, "", "", GREY, GREY_SHADOW)], {"A": LETTERS["A"]})
    # A mid-line run is compared strictly; its x is named, never guessed.
    assert (read[0].text, read[0].unknown) == ("?A", (8,))
