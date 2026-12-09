"""Baked sheet labels on synthetic data: harvest, repaint, fit, pointers."""
import json
import struct
from pathlib import Path

import pytest

from glyphwerk.cli import main
from glyphwerk.gfx import sheet as sh
from glyphwerk.gfx.lz77 import compress_lz77, decompress_lz77

SHEET = 0x400
PTR = 0x300
BG = 6
FRAME = 1

ART = {
    "A": ("..#..", ".#.#.", "#...#", "#####", "#...#"),
    "B": ("####.", "#...#", "####.", "#...#", "####."),
    "C": (".####", "#....", "#....", "#....", ".####"),
}
SHADES = (5, 5, 4, 3, 3)
TOP = 2


def draw(raw: bytearray, text: str, *, x0: int = 2, pitch: int = 8, space: int = 4) -> None:
    """Paint ``text`` into the first tile row of a 4bpp sheet."""
    def put(x, y, value):
        tile, col = x // 8, x % 8
        at = tile * 32 + y * 4 + col // 2
        if col % 2 == 0:
            raw[at] = (raw[at] & 0xF0) | value
        else:
            raw[at] = (raw[at] & 0x0F) | (value << 4)

    x = x0
    for char in text:
        if char == " ":
            x += space
            continue
        for gy, row in enumerate(ART[char]):
            for gx, cell in enumerate(row):
                if cell == "#":
                    put(x + gx, TOP + gy, SHADES[gy])
        x += pitch


def make_rom(text: str = "AB", width_tiles: int = 4) -> bytes:
    raw = bytearray(width_tiles * 32)
    for tile in range(width_tiles):
        for y in range(8):
            for col in range(8):
                value = FRAME if y in (1, 7) else BG
                at = tile * 32 + y * 4 + col // 2
                if col % 2 == 0:
                    raw[at] = (raw[at] & 0xF0) | value
                else:
                    raw[at] = (raw[at] & 0x0F) | (value << 4)
    draw(raw, text)
    packed = compress_lz77(bytes(raw))
    rom = bytearray(0x800)
    rom[SHEET:SHEET + len(packed)] = packed
    rom[PTR:PTR + 4] = (0x08000000 + SHEET).to_bytes(4, "little")
    rom[0x700:0x704] = b"\xde\xad\xbe\xef"
    return bytes(rom)


def make_blank_rom(width_tiles: int = 4) -> bytes:
    raw = bytearray(width_tiles * 32)
    for tile in range(width_tiles):
        for y in range(8):
            for col in range(8):
                value = FRAME if y in (1, 7) else BG
                at = tile * 32 + y * 4 + col // 2
                if col % 2 == 0:
                    raw[at] = (raw[at] & 0xF0) | value
                else:
                    raw[at] = (raw[at] & 0x0F) | (value << 4)
    packed = compress_lz77(bytes(raw))
    rom = bytearray(0x800)
    rom[SHEET:SHEET + len(packed)] = packed
    rom[PTR:PTR + 4] = (0x08000000 + SHEET).to_bytes(4, "little")
    return bytes(rom)


def label(**kw) -> sh.SheetLabel:
    base = dict(name="test", sheet=SHEET, tiles=(0, 1, 2, 3), cols=4, text="AB",
                new_text="AC", background=BG, rows=(TOP, TOP + 5),
                keep_rows=(1, 7), pointers=(PTR,), capacity=0x100)
    base.update(kw)
    return sh.SheetLabel(**base)


def glyphs_c() -> dict:
    return {"C": sh.Glyph((".###.", "#....", "#....", "#....", ".###."), 8)}


def strip_pixels(rom: bytes, tiles=(0, 1, 2, 3)) -> list[int]:
    """The tile run as one image: ``y * 8 * len(tiles) + tile * 8 + col``."""
    raw, _ = decompress_lz77(rom, SHEET)
    out = [0] * (8 * 8 * len(tiles))
    width = 8 * len(tiles)
    for index, tile in enumerate(tiles):
        for y in range(8):
            for col in range(8):
                byte = raw[tile * 32 + y * 4 + col // 2]
                value = (byte & 0xF) if col % 2 == 0 else byte >> 4
                out[y * width + index * 8 + col] = value
    return out


def pixel(rom: bytes, x: int, y: int, tiles=(0, 1, 2, 3)) -> int:
    return strip_pixels(rom, tiles)[y * 8 * len(tiles) + x]


def test_harvests_the_english_pixels_and_writes_german():
    rom = make_rom()
    before = strip_pixels(rom)
    patched, reports = sh.apply(rom, [label(glyphs=glyphs_c())])
    assert [r.name for r in reports] == ["test"]
    assert reports[0].needed_px <= reports[0].width_px
    # The frame rows are untouched; the old B is gone; C is drawn at x=11.
    for x in range(32):
        assert pixel(patched, x, 1) == FRAME
        assert pixel(patched, x, 7) == FRAME
    assert pixel(patched, 10, 2) == BG            # no ink above C's left edge
    assert pixel(patched, 12, 2) == SHADES[0]     # C's top bar
    assert before != strip_pixels(patched)
    assert patched[0x700:0x704] == b"\xde\xad\xbe\xef"


def test_old_glyph_pixels_outside_the_new_text_are_cleared():
    rom = make_rom()
    patched, _ = sh.apply(rom, [label(new_text="A", glyphs={})])
    # "B" started at x=10; its stems at row 3 are background now.
    assert pixel(patched, 10, 3) == BG
    assert pixel(patched, 6, 5) == SHADES[3]


def test_a_pointer_that_addresses_somewhere_else_is_refused():
    rom = bytearray(make_rom())
    rom[PTR:PTR + 4] = struct.pack("<I", 0x08001000)
    with pytest.raises(ValueError, match="pointer at"):
        sh.apply(bytes(rom), [label()])


def test_a_source_hash_pins_the_original_pixels():
    rom = make_rom()
    with pytest.raises(ValueError, match="strip pixels changed"):
        sh.apply(rom, [label(source_sha256="0" * 64)])
    block = sh.Sheet.open(rom, SHEET).block((0, 1, 2, 3))
    assert sh._sha(block) != "0" * 64
    patched, _ = sh.apply(rom, [label(source_sha256=sh._sha(block), glyphs=glyphs_c())])
    assert patched != rom


def test_a_text_wider_than_the_strip_is_refused():
    rom = make_rom()
    wide = label(new_text="ACACACAC", glyphs=glyphs_c(), tiles=(0, 1, 2, 3), cols=4)
    with pytest.raises(ValueError, match="text runs from|needs .*px"):
        sh.apply(rom, [wide])


def test_two_labels_on_one_sheet_see_each_other():
    raw = bytearray(8 * 32)
    for tile in range(8):
        for y in range(8):
            for col in range(8):
                value = FRAME if y in (1, 7) else BG
                at = tile * 32 + y * 4 + col // 2
                raw[at] = (raw[at] & 0xF0) | value if col % 2 == 0 else (raw[at] & 0x0F) | (value << 4)
    draw(raw, "AB")
    draw(raw, "AB", x0=34)
    packed = compress_lz77(bytes(raw))
    rom = bytearray(0x800)
    rom[SHEET:SHEET + len(packed)] = packed
    rom[PTR:PTR + 4] = (0x08000000 + SHEET).to_bytes(4, "little")
    first = label(name="one", tiles=(0, 1, 2, 3), cols=4, glyphs=glyphs_c())
    second = label(name="two", tiles=(4, 5, 6, 7), cols=4, glyphs=glyphs_c())
    patched, reports = sh.apply(bytes(rom), [first, second])
    assert [r.name for r in reports] == ["one", "two"]
    wide_tiles = (0, 1, 2, 3, 4, 5, 6, 7)
    assert pixel(patched, 12, 2, wide_tiles) == SHADES[0]   # C in the first strip
    assert pixel(patched, 44, 2, wide_tiles) == SHADES[0]   # C in the second strip
    # The frame rows of the second strip are untouched too.
    assert pixel(patched, 40, 1, wide_tiles) == FRAME


def test_an_explicit_font_needs_no_known_text():
    rom = make_rom()
    explicit = sh.SheetLabel(name="explicit", sheet=SHEET, tiles=(0, 1, 2, 3), cols=4,
                             new_text="AC", background=BG, capacity=0x100, pointers=(PTR,),
                             clear_rows=(0, 8), keep_rows=(1, 7),
                             font={"top": TOP, "height": 5, "shades": list(SHADES),
                                   "space": 4, "start": 2},
                             glyphs={"A": sh.Glyph(ART["A"], 8), "C": glyphs_c()["C"]})
    patched, reports = sh.apply(rom, [explicit])
    assert reports[0].fits
    assert pixel(patched, 4, 2) == SHADES[0]
    assert pixel(patched, 12, 2) == SHADES[0]


def test_clear_cols_leaves_the_rest_of_the_strip_alone():
    rom = make_rom()
    job = sh.SheetLabel(name="cols", sheet=SHEET, tiles=(0, 1, 2, 3), cols=4, text="AB",
                        new_text="A", background=BG, rows=(TOP, TOP + 5),
                        clear_rows=(0, 8), clear_cols=(2, 10), capacity=0x100)
    patched, _ = sh.apply(rom, [job])
    # x=10..15 is outside the cleared columns, so the old B stems survive.
    assert pixel(patched, 10, 3) == SHADES[1]
    assert pixel(patched, 6, 5) == SHADES[3]


def test_relocation_moves_the_block_and_rewrites_the_pointer():
    rom = bytearray(make_blank_rom())
    # A big free FF pool after the sheet, far enough for the allocator.
    rom.extend(b"\xff" * 0x800)
    # Random-looking ink compresses far worse than the blank strip it replaces.
    art = ("#..###.", ".##.#.#", "#.#..##", "..#####", "#######")
    job = sh.SheetLabel(name="move", sheet=SHEET, tiles=(0, 1, 2, 3), cols=4,
                        new_text="AAAA", background=BG, pointers=(PTR,), relocate=True,
                        clear_rows=(0, 8),
                        font={"top": TOP, "height": 5, "shades": [15, 15, 15, 15, 15],
                              "space": 4, "start": 0},
                        glyphs={"A": sh.Glyph(art, 8)})
    patched, reports = sh.apply(bytes(rom), [job])
    assert reports[0].relocated_to is not None
    target = reports[0].relocated_to
    assert int.from_bytes(patched[PTR:PTR + 4], "little") == 0x08000000 + target
    assert patched[SHEET:SHEET + 4] == bytes(rom[SHEET:SHEET + 4])   # old block stays
    raw, _ = decompress_lz77(patched, target)
    assert raw != b"" and len(raw) % 32 == 0
    # The report names the site it rewrote, so a caller can check it.
    assert reports[0].rewritten_pointers == (PTR,)
    assert reports[0].row()["pointers_rewritten"] == [f"{PTR:#x}"]


def _growing_job(**fields) -> sh.SheetLabel:
    art = ("#..###.", ".##.#.#", "#.#..##", "..#####", "#######")
    defaults = {"name": "move", "sheet": SHEET, "tiles": (0, 1, 2, 3), "cols": 4,
                "new_text": "AAAA", "background": BG, "relocate": True,
                "clear_rows": (0, 8),
                "font": {"top": TOP, "height": 5, "shades": [15] * 5,
                         "space": 4, "start": 0},
                "glyphs": {"A": sh.Glyph(art, 8)}}
    defaults.update(fields)
    return sh.SheetLabel(**defaults)


def test_relocation_without_a_free_block_names_the_sheet():
    rom = bytearray(make_blank_rom())
    rom.extend(b"\x12" * 0x800)
    _, stored = decompress_lz77(bytes(rom), SHEET)
    rom[SHEET + stored:] = b"\x12" * (len(rom) - SHEET - stored)
    with pytest.raises(ValueError, match="no free block fits the grown sheet"):
        sh.apply(bytes(rom), [_growing_job(pointers=(PTR,))])


def test_relocation_without_listed_pointers_is_refused():
    rom = bytearray(make_blank_rom())
    rom.extend(b"\xff" * 0x800)
    # The sheet is in the ROM and a word points at it, but the job does not
    # list that pointer: moving the block would leave the reader on old bytes.
    with pytest.raises(ValueError, match="relocation needs the sheet's pointers"):
        sh.apply(bytes(rom), [_growing_job()])


def test_relocation_refuses_a_decoy_word_equal_to_the_old_address():
    rom = bytearray(make_blank_rom())
    rom.extend(b"\xff" * 0x800)
    rom[0x200:0x204] = (0x08000000 + SHEET).to_bytes(4, "little")  # unrelated table word
    with pytest.raises(ValueError, match="unlisted aligned word"):
        sh.apply(bytes(rom), [_growing_job(pointers=(PTR,))])


def test_job_file_parsing():
    data = {"jobs": [{"name": "t", "sheet": "0x400", "tiles": [0, 1, 2, 3], "cols": 4,
                      "text": "AB", "new_text": "AC", "background": BG,
                      "rows": [TOP, TOP + 5], "keep_rows": [1, 7],
                      "glyphs": {"C": [".###.", "#....", "#....", "#....", ".###."]}}]}
    _, labels = sh.load_jobs_from_dict(data, "jobs.json")
    assert labels[0].glyphs["C"].advance == 6
    assert labels[0].keep_rows == (1, 7)
    assert labels[0].tiles == (0, 1, 2, 3)


def donor(**kw) -> sh.SheetLabel:
    base = dict(name="donor", sheet=SHEET, tiles=(0, 1, 2, 3), cols=4, text="AB",
                new_text="AB", background=BG, rows=(TOP, TOP + 5),
                keep_rows=(1, 7), pointers=(PTR,), capacity=0x100)
    base.update(kw)
    return sh.SheetLabel(**base)


def test_a_donor_hands_over_measured_letterforms():
    rom = make_rom("AB")
    fragment, reports = sh.harvest(rom, [donor()], "AB")
    assert sorted(fragment) == ["A", "B"]
    assert fragment["A"]["advance"] == 8
    assert [report.letters for report in reports] == [("A", "B")]
    assert reports[0].glyphs == 2
    assert reports[0].text_px == 16


def test_borrowed_glyphs_repaint_a_second_sheet_pixel_for_pixel():
    rom = make_rom("AB")
    fragment, _ = sh.harvest(rom, [donor()], "AB")
    borrowed = {char: sh.Glyph(tuple(entry["rows"]), entry["advance"])
                for char, entry in fragment.items()}
    job = sh.SheetLabel(
        name="blank", sheet=SHEET, tiles=(0, 1, 2, 3), cols=4, new_text="AB",
        font={"top": TOP, "height": len(SHADES), "shades": list(SHADES),
              "space": 4, "start": 2},
        glyphs=borrowed, background=BG, rows=(TOP, TOP + 5),
        keep_rows=(1, 7), pointers=(PTR,), capacity=0x100)
    patched, _ = sh.apply(make_blank_rom(), [job])
    assert strip_pixels(patched) == strip_pixels(rom)


def test_every_donor_supplies_only_the_letters_it_has():
    rom = make_rom("AB", width_tiles=8)
    first = donor(name="one", tiles=(0,), cols=1, text="A", new_text="A")
    second = donor(name="two", text="AB")
    fragment, reports = sh.harvest(rom, [first, second], "AB")
    assert sorted(fragment) == ["A", "B"]
    assert [report.letters for report in reports] == [("A",), ("A", "B")]


def test_a_missing_letter_is_named():
    rom = make_rom("AB")
    with pytest.raises(ValueError, match="no donor has 'Z'"):
        sh.harvest(rom, [donor()], "AZ")
    assert strip_pixels(rom)  # the refusal did not touch the ROM


def test_a_band_without_ink_is_refused():
    rom = make_rom("AB")
    with pytest.raises(ValueError, match="0 glyph runs for 2 letters"):
        sh.harvest(rom, [donor(rows=(0, 1))], "AB")


def test_align_center_puts_the_word_in_the_middle_of_the_clear_range():
    rom = make_rom()
    job = label(new_text="AA", align="center", clear_cols=(2, 22),
                glyphs={"A": sh.Glyph(ART["A"], 6)})
    patched, reports = sh.apply(rom, [job])
    # "AA" is 11 px of ink, the clear range [2, 22) is 20 px wide, so the line
    # starts at 6 and leaves a 4 px gap on the left and a 5 px gap on the right.
    assert reports[0].needed_px == 18        # start 6 plus 12 px of "AA"
    assert pixel(patched, 8, 2) == SHADES[0]       # A starts at 6, first ink at +2
    assert pixel(patched, 14, 2) == SHADES[0]      # second A at 12, ink at +2
    assert pixel(patched, 2, 2) == BG


def test_align_center_ignores_the_whole_trailing_gap_of_a_wide_cell():
    """A glyph cell wider than its ink must not shift the centre by the gap."""
    rom = make_rom()
    # "C" is five columns of ink in an eight-pixel cell, so the unused gap is
    # three pixels, not one. Counting the whole advance and subtracting the gap
    # of the *last* glyph gives 13 px of line for a 20 px clear range, so the
    # line starts at column 5 instead of 4, and the last C ends at 18 < 22.
    job = label(new_text="CC", align="center", clear_cols=(2, 22),
                glyphs={"C": sh.Glyph(ART["C"], 8)})
    patched, reports = sh.apply(rom, [job])
    assert reports[0].needed_px == 21       # start 5 plus 16 px of advances
    assert pixel(patched, 6, 2) == SHADES[0]       # first C at 5, ink at +1
    assert pixel(patched, 14, 2) == SHADES[0]      # second C at 13, ink at +1
    assert pixel(patched, 5, 2) == BG


def test_align_and_start_contradict_each_other():
    with pytest.raises(ValueError, match="align='center' and start="):
        sh.SheetLabel.from_dict({"name": "t", "sheet": SHEET, "tiles": (0,), "new_text": "A",
                                 "align": "center", "start": 4}, "jobs.json")


def test_ink_clear_keeps_scenery_inside_the_box_and_still_clears_the_old_word():
    explicit = {"top": TOP, "height": 5, "shades": list(SHADES), "space": 4, "start": 2}
    raw = bytearray()
    raw, _ = decompress_lz77(make_rom(), SHEET)
    raw = bytearray(raw)
    at = 0 * 32 + 3 * 4 + 2 // 2         # x=2, y=3
    raw[at] = (raw[at] & 0xF0) | 2        # a plaque colour inside the box
    packed = compress_lz77(bytes(raw))
    rom = bytearray(make_blank_rom())
    rom[SHEET:SHEET + len(packed)] = packed
    job = label(new_text="A", clear="ink", text=None, font=explicit,
                glyphs={"A": sh.Glyph(ART["A"], 6)})
    patched, _ = sh.apply(bytes(rom), [job])
    assert pixel(patched, 2, 3) == 2              # scenery survives
    assert pixel(patched, 12, 3) == BG            # the old "B" is gone
    assert pixel(patched, 4, 2) == SHADES[0]      # the new "A" is there (start 2, ink +2)


def test_ink_clear_also_erases_a_fixed_highlight_index() -> None:
    """A palette index that is not in ``shades`` must not survive as a ghost.

    The old "B" carries one highlight pixel (index 9). The new text is only
    "A", so the whole B cell has to become background; with the ink set taken
    from ``shades`` alone the 9 would stay behind.
    """
    explicit = {"top": TOP, "height": 5, "shades": list(SHADES), "space": 4, "start": 2}
    raw, _ = decompress_lz77(make_rom(), SHEET)
    raw = bytearray(raw)
    at = (14 // 8) * 32 + 3 * 4 + (14 % 8) // 2   # x=14, y=3: B's right stem
    raw[at] = (raw[at] & 0xF0) | 9
    packed = compress_lz77(bytes(raw))
    rom = bytearray(make_blank_rom())
    rom[SHEET:SHEET + len(packed)] = packed
    job = label(text="AB", new_text="A", clear="ink", font=explicit,
                glyphs={"A": sh.Glyph(ART["A"], 6),
                        "B": sh.Glyph(("####.", "#...#", "####.", "#..9#", "####."), 8)})
    patched, _ = sh.apply(bytes(rom), [job])
    assert pixel(patched, 14, 3) == BG
    assert pixel(patched, 4, 2) == SHADES[0]


def test_a_manifest_shares_one_font_and_glyph_table():
    data = {"font": {"top": TOP, "height": 5, "shades": list(SHADES), "space": 4},
            "glyphs": {"A": list(ART["A"])},
            "jobs": [{"name": "a", "sheet": "0x400", "tiles": [0, 1, 2, 3], "cols": 4,
                      "new_text": "A", "background": BG},
                     {"name": "b", "sheet": "0x400", "tiles": [0, 1, 2, 3], "cols": 4,
                      "new_text": "A", "background": BG,
                      "glyphs": {"A": list(ART["B"])}}]}
    _, labels = sh.load_jobs_from_dict(data, "jobs.json")
    assert labels[0].font["top"] == TOP
    assert labels[0].glyphs["A"].advance == 6
    assert labels[1].glyphs["A"].rows == ART["B"]      # a job may override the default


def test_a_batch_keeps_a_sheet_whose_final_stream_still_fits_its_slot():
    # Strip one starts dense and shrinks; strip two starts empty and grows by
    # less. Deciding after every label would see the shrunken stream as the new
    # room and move a sheet that still fits its original bytes.
    raw = bytearray(8 * 32)
    for tile in range(8):
        for y in range(8):
            for col in range(8):
                value = FRAME if y in (1, 7) else BG
                at = tile * 32 + y * 4 + col // 2
                if col % 2 == 0:
                    raw[at] = (raw[at] & 0xF0) | value
                else:
                    raw[at] = (raw[at] & 0x0F) | (value << 4)
    noise = ("#.#.#.#", ".#.#.#.", "##.##.#", "#..##..", ".##.##.")
    for x in range(2, 18):
        for gy, row in enumerate(noise):
            cell = row[x % 7]
            if cell == "#":
                at = (x // 8) * 32 + (TOP + gy) * 4 + (x % 8) // 2
                if (x % 8) % 2 == 0:
                    raw[at] = (raw[at] & 0xF0) | SHADES[gy]
                else:
                    raw[at] = (raw[at] & 0x0F) | (SHADES[gy] << 4)
    packed = compress_lz77(bytes(raw))
    rom = bytearray(0x800)
    rom[SHEET:SHEET + len(packed)] = packed
    rom[PTR:PTR + 4] = (0x08000000 + SHEET).to_bytes(4, "little")
    rom = bytes(rom)
    explicit = {"top": TOP, "height": 5, "shades": list(SHADES), "space": 4, "start": 2}
    shrink = label(name="shrink", tiles=(0, 1, 2, 3), cols=4, new_text="A", text=None,
                   font=explicit, glyphs={"A": sh.Glyph(ART["A"], 6)}, capacity=None)
    grow = label(name="grow", tiles=(4, 5, 6, 7), cols=4, new_text="AAA", text=None,
                 font=explicit, glyphs={"A": sh.Glyph(ART["A"], 6)}, capacity=None)
    block = sh.Sheet(SHEET, bytes(raw), len(packed))
    after_one, _ = sh.repaint(block, shrink)
    s1 = len(compress_lz77(after_one))
    after_two, _ = sh.repaint(sh.Sheet(SHEET, after_one, len(packed)), grow)
    s2 = len(compress_lz77(after_two))
    assert s1 < s2 <= len(packed)
    patched, reports = sh.apply(rom, [shrink, grow])
    assert [r.relocated_to for r in reports] == [None, None]
    assert {r.stored_after for r in reports} == {s2}
    assert decompress_lz77(patched, SHEET)[0] == after_two


def test_a_growing_batch_names_every_job_that_forgot_to_relocate():
    rom = make_blank_rom()
    art = ("#..###.", ".##.#.#", "#.#..##", "..#####", "#######")
    moving = sh.SheetLabel(name="needs-flag", sheet=SHEET, tiles=(0, 1, 2, 3), cols=4,
                           new_text="AAAA", background=BG, pointers=(PTR,), capacity=None,
                           clear_rows=(0, 8),
                           font={"top": TOP, "height": 5, "shades": [15] * 5,
                                 "space": 4, "start": 0},
                           glyphs={"A": sh.Glyph(art, 8)})
    with pytest.raises(ValueError, match="needs-flag: compressed sheet grows"):
        sh.apply(rom, [moving])

def test_a_centred_word_missing_its_last_letter_names_the_letter():
    rom = make_rom()
    job = label(new_text="AZ", align="center", clear_cols=(2, 22),
                glyphs=glyphs_c())
    with pytest.raises(ValueError, match="no glyph for 'Z'"):
        sh.apply(rom, [job])


def test_a_centred_word_wider_than_the_clear_range_is_refused():
    """The exclusive clear range is the limit; cutting the word off is not."""
    rom = make_rom(width_tiles=8)
    job = label(new_text="ACAC", align="center", clear_cols=(2, 18),
                glyphs=glyphs_c(), tiles=(0, 1, 2, 3, 4, 5, 6, 7))
    with pytest.raises(ValueError, match="clear range is only 16px wide"):
        sh.apply(rom, [job])


def _proportional_strip() -> sh.Strip:
    columns = [[BG] * 8 for _ in range(32)]
    for x0, char in ((2, "A"), (10, "B"), (18, "A")):
        for gy, row in enumerate(ART[char]):
            for gx, cell in enumerate(row):
                if cell == "#":
                    columns[x0 + gx][TOP + gy] = SHADES[gy]
    return sh.Strip(tuple(tuple(column) for column in columns), BG)


def test_a_proportional_job_measures_word_and_letter_gaps_apart():
    job = sh.SheetLabel.from_dict({
        "name": "prop", "sheet": "0x400", "tiles": [0, 1, 2, 3], "cols": 4,
        "text": "A B A", "new_text": "A B A", "proportional": True,
        "background": BG, "rows": [TOP, TOP + 5]}, "jobs.json")
    font = sh._font(job, _proportional_strip())
    # Every gap is 8 px; three of them belong to the word space, so 5 remain.
    assert font.glyphs["A"].advance == 5
    assert font.glyphs["B"].advance == 5


def test_proportional_and_monospace_contradict_each_other():
    with pytest.raises(ValueError, match="proportional and monospace"):
        sh.SheetLabel.from_dict({"name": "t", "sheet": SHEET, "tiles": (0,), "new_text": "A",
                                 "text": "A", "proportional": True,
                                 "monospace": True}, "jobs.json")
    with pytest.raises(ValueError, match="proportional needs the visible text"):
        sh.SheetLabel.from_dict({"name": "t", "sheet": SHEET, "tiles": (0,), "new_text": "A",
                                 "proportional": True}, "jobs.json")


def _write_job(tmp_path, **kw) -> Path:
    job = {"name": "cli", "sheet": hex(SHEET), "tiles": [0, 1, 2, 3], "cols": 4,
           "text": "AB", "new_text": "AC", "background": BG, "rows": [TOP, TOP + 5],
           "keep_rows": [1, 7], "glyphs": {"C": list(ART["C"])},
           "capacity": "0x100"}
    job.update(kw)
    path = tmp_path / "job.json"
    path.write_text(json.dumps({"schema_version": 1, "jobs": [job]}), encoding="utf-8")
    return path


def test_cli_sheet_label_dry_run_reports_without_writing(tmp_path, capsys) -> None:
    rom = tmp_path / "rom.gba"
    rom.write_bytes(make_rom())
    job = _write_job(tmp_path)
    report = tmp_path / "reports" / "label.json"
    assert main(["gfx", "sheet-label", "--rom", str(rom), "--job", str(job),
                 "--dry-run", "--report", str(report), "--out-rom", str(tmp_path / "x.gba")]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] and payload["labels"][0]["fits"]
    assert json.loads(report.read_text(encoding="utf-8"))["dry_run"] is True
    assert not (tmp_path / "x.gba").exists()


def test_cli_harvest_glyphs_writes_the_fragment(tmp_path, capsys) -> None:
    rom = tmp_path / "rom.gba"
    rom.write_bytes(make_rom())
    job = _write_job(tmp_path, new_text="AB")
    out = tmp_path / "glyphs.json"
    report = tmp_path / "reports" / "harvest.json"
    assert main(["gfx", "harvest-glyphs", "--rom", str(rom), "--job", str(job),
                 "--letters", "AB", "--out", str(out), "--report", str(report)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["letters"] == "AB"
    assert set(json.loads(out.read_text(encoding="utf-8"))["glyphs"]) == {"A", "B"}
    assert json.loads(report.read_text(encoding="utf-8"))["letters"] == "AB"
