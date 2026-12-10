#!/usr/bin/env python3
"""Screen preview demo: look at a baked 256x256 screen without an emulator.

Everything here is synthetic. The script builds a 64 KiB image that uses GBA
addressing (pointers are ``0x08xxxxxx`` words, graphics are BIOS LZ77 streams),
draws its own block letters into a 256x256 palette-index screen, compresses the
tile block and the 32x32 tilemap, and writes a screen job that points at both.

Then it runs the real CLI::

    python -m glyphwerk.gfx.screen --rom ROM.gba --job JOB.json --png DIR

and gets one indexed PNG back. The palette is the module's grey ramp, so the
pixels are exactly the decoded palette indices: index 1 is the background,
index 2 is the core ink, index 3 is the one-pixel drop shadow. Nothing is OCR'd
and no game data is read or written.

Run::

    python examples/screen_preview_demo/run_demo.py --out screen_preview_demo_out

The output folder gets ``rom.gba`` (not bootable), ``screen.json`` and
``demo.png``, plus ``preview.txt`` with an ASCII view of the inked area.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from glyphwerk.gfx import screen as screen_mod  # noqa: E402
from glyphwerk.gfx.lz77 import compress_lz77  # noqa: E402
from glyphwerk.gfx.png import read_png  # noqa: E402

SIZE = 256
ROM_SIZE = 0x40000
TILE = 8
BACKGROUND = 1
CORE, SHADOW = 2, 3
SPACE, START = 6, 8

#: A deliberately small block alphabet: five columns and seven rows, enough to
#: prove that the preview shows what was drawn, not a font shipped by glyphwerk.
LETTERS = {
    "A": (".###.", "#...#", "#####", "#...#", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "####.", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
}


def art(letter: str) -> tuple[str, ...]:
    """The letter's ink plus a one-pixel drop shadow on its right side."""
    rows = LETTERS[letter]
    wide = max(len(row) for row in rows) + 1
    grid = [["."] * wide for _ in range(16)]
    for y, row in enumerate(rows):
        for x, cell in enumerate(row):
            if cell == "#":
                grid[y][x] = "1"
    for y, row in enumerate(rows):
        for x, cell in enumerate(row):
            if cell == "#" and x + 1 < wide and grid[y][x + 1] == ".":
                grid[y][x + 1] = "2"
    return tuple("".join(row) for row in grid)


def draw(pixels: bytearray, top: int, text: str, *, start: int = START) -> int:
    """Paint ``text`` at ``top`` and return the first free column."""
    x = start
    for char in text:
        if char == " ":
            x += SPACE
            continue
        rows = art(char)
        for dy, row in enumerate(rows):
            for dx, cell in enumerate(row):
                if cell == "1":
                    pixels[(top + dy) * SIZE + x + dx] = CORE
                elif cell == "2":
                    pixels[(top + dy) * SIZE + x + dx] = SHADOW
        x += len(rows[0]) + 1
    return x


def screen() -> bytearray:
    """Two lines of German text: the preview does not care what it says."""
    pixels = bytearray([BACKGROUND] * (SIZE * SIZE))
    draw(pixels, 8, "AB")
    draw(pixels, 40, "ERA")
    return pixels


def build_rom(out: Path) -> dict:
    """Place sheet and tilemap as LZ77 streams, with the pointer words to them."""
    pixels = screen()
    filler = bytes([BACKGROUND * 0x11]) * 32
    tiles, tilemap, _added = screen_mod.compose_tiles(pixels, filler, [0] * 1024, size=SIZE)
    packed, packed_map = compress_lz77(tiles), compress_lz77(tilemap)

    rom = bytearray(b"\xff" * ROM_SIZE)
    sheet = 0x2000
    rom[sheet:sheet + len(packed)] = packed
    map_offset = sheet + len(packed) + 0x80
    rom[map_offset:map_offset + len(packed_map)] = packed_map
    struct.pack_into("<I", rom, 0x200, 0x08000000 + sheet)
    struct.pack_into("<I", rom, 0x204, 0x08000000 + map_offset)
    (out / "rom.gba").write_bytes(bytes(rom))

    job = {"jobs": [{
        "name": "demo",
        "sheet": hex(sheet),
        "map": hex(map_offset),
        "sheet_pointers": ["0x200"],
        "map_pointers": ["0x204"],
        "background": BACKGROUND, "space": SPACE, "start": START, "gap": 1,
        "box": [START, SIZE - 2 * TILE],
        # The job format always names the lines; --png only reads the two streams.
        "lines": [{"top": 8, "core": CORE, "edge": SHADOW,
                   "text": "AB", "new_text": "AB"}],
    }]}
    (out / "screen.json").write_text(json.dumps(job, indent=2) + "\n", encoding="utf-8")
    print(f"sheet 0x{sheet:x} ({len(packed)} bytes), "
          f"tilemap 0x{map_offset:x} ({len(packed_map)} bytes), "
          f"{len(tiles) // 64} tiles")
    return job


def ascii_view(image) -> str:
    """The inked rows as characters: ' ' background, '#' core, '.' shadow.

    The two lines are 32 rows apart in the screen, so empty rows between them
    are shown as one ``---`` line instead of 25 blank ones.
    """
    inked = [y for y in range(image.height)
             if any(image.at(x, y) != BACKGROUND for x in range(image.width))]
    if not inked:
        return "(no ink)"
    left = min(x for y in inked for x in range(image.width)
               if image.at(x, y) != BACKGROUND)
    right = max(x for y in inked for x in range(image.width)
                if image.at(x, y) != BACKGROUND)
    glyph = {BACKGROUND: " ", CORE: "#", SHADOW: "."}
    blocks: list[list[int]] = []
    for y in inked:
        if blocks and y == blocks[-1][-1] + 1:
            blocks[-1].append(y)
        else:
            blocks.append([y])
    return "\n---\n".join(
        "\n".join("".join(glyph.get(image.at(x, y), str(image.at(x, y)))
                          for x in range(left, right + 1)) for y in block)
        for block in blocks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("screen_preview_demo_out"),
                        help="folder for the synthetic ROM, job and PNG")
    args = parser.parse_args(argv)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    build_rom(out)
    code = screen_mod.main(["--rom", str(out / "rom.gba"),
                        "--job", str(out / "screen.json"),
                        "--png", str(out)])
    if code:
        print(f"DEMO RED: the preview CLI returned {code}")
        return code

    png = out / "demo.png"
    image = read_png(png.read_bytes())
    counts = {index: sum(1 for value in image.pixels if value == index)
              for index in sorted(set(image.pixels))}
    print(f"{png.name}: {image.width}x{image.height}, {png.stat().st_size} bytes, "
          f"indices {counts}")
    view = ascii_view(image)
    (out / "preview.txt").write_text(view + "\n", encoding="utf-8")
    print(view)

    # The name in a job file is a file name: show the refusal without writing.
    try:
        screen_mod.preview_path(out, "../escape")
    except ValueError as error:
        print(f"refused as expected: {error}")
    print("DEMO GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
