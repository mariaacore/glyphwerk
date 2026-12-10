"""Bake German text into a full GBA background screen, as data.

Some Radical Red screens are pixels, not text: a compressed 4 bpp tile block, a
compressed 32x32 tilemap and no string engine. The GBA-Link warning screen
("Transmitting / Please wait / do not turn off the power") and the Link error
screen ("Ensure the connection / YES / NO") are two of them, and both were
translated by a one-off script that measured eight English lines, harvested a
36-art alphabet and re-typeset both screens.

This module is that script as a job file:

* :func:`decode_screen` opens the tile block and the tilemap, verifies the
  pointers that address them and composes the 256x256 palette-index image.
* :func:`harvest` measures a known English line on the composed screen. The
  letters of these two lines overlap through a one-pixel drop shadow, so the
  runs are split on the *core* ink colour only; the art keeps the shadow as a
  separate class and every occurrence of a letter must agree.
* :func:`apply` repaints every line, rebuilds the changed 8x8 cells (reusing a
  tile when its pattern already exists, appending one otherwise), recompresses
  the tile block *and* the tilemap, and places both in the original slot or in
  verified free ``FF`` space with every aligned pointer rewritten.
* :func:`transcribe` runs the measurement backwards: with a saved alphabet it
  reads each ink run cell for cell and prints the line. A run that matches no
  saved letter becomes ``?`` with its x position, so a wrong build fails by name
  instead of being accepted as "close enough". No OCR, no confidence score.

Nothing about the ROM is hard-coded: offsets, lines, palette pairs and the
replacement text live in a JSON job file. Everything except the final byte
write is pure data, which is what the tests exercise.

Usage::

    python -m glyphwerk.gfx.screen --rom IN.gba --job link_screens.json \
        --out-rom OUT.gba --report OUT.json

    python -m glyphwerk.gfx.screen --rom IN.gba --job job.json \
        --check --alphabet letters.json          # pin the harvested art
    python -m glyphwerk.gfx.screen --rom OUT.gba --job job.json \
        --alphabet letters.json --read --report read.json
    python -m glyphwerk.gfx.screen --rom IN.gba --job link_screens.json \
        --png preview/          # one 256x256 preview per screen, no emulator
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
from dataclasses import dataclass
from pathlib import Path

from glyphwerk.gfx.asset import decode_tiles
from glyphwerk.gfx.lz77 import compress_lz77, decompress_lz77
from glyphwerk.gfx.png import IndexedImage, write_png
from glyphwerk.rom.relocate import PoolAllocator, graphic_lock_ranges

TILE = 8
TILE_BYTES = 32
GBA_BASE = 0x08000000
DEFAULT_SIZE = 256
DEFAULT_PER_ROW = 16
# A text line is about 12 rows tall (ascender to descender) while the next line
# starts 16 rows lower. Reading a whole lead picks up the next line's ascenders
# and splits words into bogus ink runs, so a job states its own band height.
DEFAULT_HEIGHT = 16
MAX_HEIGHT = 32  # a title font is 20 rows tall; a lead is 16
MAX_TILES = 0x3FF  # 10 bits; bit 10 is the x-flip
DEFAULT_SPACE = 6
DEFAULT_START = 8
DEFAULT_GAP = 1
DEFAULT_BACKGROUND = 1
DEFAULT_BAND = 16   # rows of one baked line; the ending screen's face is 20


def _offset(value: int | str) -> int:
    return value if type(value) is int else int(value, 0)


def _decoded(rom: bytes | bytearray, offset: int) -> tuple[bytes, int]:
    raw, consumed = decompress_lz77(rom, offset)
    if not raw:
        raise ValueError(f"LZ77 stream at {offset:#x} is empty")
    return raw, consumed


def _expect_pointer(rom: bytes | bytearray, site: int, offset: int) -> None:
    want = (GBA_BASE + offset).to_bytes(4, "little")
    if bytes(rom[site:site + 4]) != want:
        got = int.from_bytes(rom[site:site + 4], "little")
        raise ValueError(f"pointer at {site:#x} is {got:#010x}, "
                         f"expected {GBA_BASE + offset:#010x}")


def _pointer(rom: bytes | bytearray, site: int) -> int:
    """The offset one aligned GBA pointer word addresses."""
    return int.from_bytes(rom[site:site + 4], "little") - GBA_BASE


def _listed_target(rom: bytes | bytearray, sites: tuple[int, ...], fallback: int, *,
                   kind: str, name: str) -> int:
    """Resolve a stream through its listed pointer sites.

    A rewritten screen that did not fit in place has been moved and its pointers
    updated, so reading a built ROM means following the word, not trusting the
    offset the job measured on the English source.
    """
    if not sites:
        return fallback
    targets = {_pointer(rom, site) for site in sites}
    if len(targets) != 1:
        raise ValueError(f"{name}: {kind} pointers disagree: "
                         + ", ".join(f"{target:#x}" for target in sorted(targets)))
    return targets.pop()
def _verify_pointers(rom: bytes | bytearray, job: ScreenJob) -> None:
    """Refuse a ROM where the job's own sheet or map pointer points elsewhere.

    The job names the offsets it measured; a build that moved them would decode
    whatever now sits there, so the listed sites are checked before any pixel.
    """
    for site in job.sheet_pointers:
        _expect_pointer(rom, site, job.sheet)
    for site in job.map_pointers:
        _expect_pointer(rom, site, job.map)


def _verify_screen(pixels: bytes | bytearray, job: ScreenJob) -> None:
    """Refuse a composed screen that is not the one the lines were measured on.

    The hash covers the decoded 256x256 image, not the file: the chain moves and
    recompresses other streams, so a whole-ROM pin would break for no reason.
    """
    if not job.source_sha256:
        return
    got = hashlib.sha256(bytes(pixels)).hexdigest()
    if got != job.source_sha256:
        raise ValueError(f"{job.name}: screen is sha256 {got}, job expects "
                         f"{job.source_sha256}")


@dataclass(frozen=True)
class Line:
    """One baked line: where it sits, the English that is measured, the German."""

    top: int
    text: str
    new_text: str
    core: int
    edge: int

    @classmethod
    def from_dict(cls, row: dict, where: str) -> Line:
        for key in ("top", "text", "new_text", "core", "edge"):
            if key not in row:
                raise ValueError(f"{where}: missing {key!r}")
        if row["core"] == row["edge"]:
            raise ValueError(f"{where}: core and edge must differ")
        return cls(int(row["top"]), str(row["text"]), str(row["new_text"]),
                   int(row["core"]), int(row["edge"]))


@dataclass(frozen=True)
class ScreenJob:
    """One 256x256 background: its two LZ77 streams and the lines to repaint."""

    name: str
    sheet: int
    map: int
    lines: tuple[Line, ...]
    sheet_pointers: tuple[int, ...] = ()
    map_pointers: tuple[int, ...] = ()
    background: int = 1
    space: int = DEFAULT_SPACE
    start: int = DEFAULT_START
    gap: int = DEFAULT_GAP
    height: int = DEFAULT_HEIGHT
    box: tuple[int, int] | None = None
    relocate: bool = False
    source_sha256: str | None = None

    @classmethod
    def from_dict(cls, row: dict, where: str, *, defaults: dict) -> ScreenJob:
        merged = dict(defaults)
        merged.update(row)
        for key in ("name", "sheet", "map", "lines"):
            if key not in merged:
                raise ValueError(f"{where}: missing {key!r}")
        lines = tuple(Line.from_dict(line, f"{where}: line {i + 1}")
                      for i, line in enumerate(merged["lines"]))
        if not lines:
            raise ValueError(f"{where}: no lines")
        box = merged.get("box")
        height = int(merged.get("height", DEFAULT_HEIGHT))
        if not 1 <= height <= MAX_HEIGHT:
            raise ValueError(f"{where}: height must be 1..{MAX_HEIGHT}, got {height}")
        return cls(
            name=str(merged["name"]), sheet=_offset(merged["sheet"]),
            map=_offset(merged["map"]), lines=lines,
            sheet_pointers=tuple(_offset(p) for p in merged.get("sheet_pointers", ())),
            map_pointers=tuple(_offset(p) for p in merged.get("map_pointers", ())),
            background=int(merged.get("background", 1)),
            space=int(merged.get("space", DEFAULT_SPACE)),
            start=int(merged.get("start", DEFAULT_START)),
            gap=int(merged.get("gap", DEFAULT_GAP)),
            height=height,
            box=tuple(box) if box else None,
            relocate=bool(merged.get("relocate", False)),
            source_sha256=merged.get("source_sha256"),
        )


def load_jobs_from_dict(data: dict, name: str = "jobs") -> tuple[dict, list[ScreenJob]]:
    defaults = {key: data[key] for key in
                ("background", "space", "start", "gap", "height", "box", "source_sha256")
                if key in data}
    jobs = []
    for index, row in enumerate(data.get("jobs", [])):
        jobs.append(ScreenJob.from_dict(row, f"{name}: job {index + 1}", defaults=defaults))
    if not jobs:
        raise ValueError(f"{name}: no jobs")
    return data, jobs


def load_jobs(path: str | Path) -> tuple[dict, list[ScreenJob]]:
    source = Path(path)
    return load_jobs_from_dict(json.loads(source.read_text(encoding="utf-8")), source.name)


def decode_screen(rom: bytes | bytearray, sheet: int, map_offset: int, *,
                  per_row: int = DEFAULT_PER_ROW,
                  size: int = DEFAULT_SIZE) -> tuple[bytearray, int, int]:
    """Compose the screen: LZ77 tiles plus a 32x32 tilemap, as palette indices."""
    if size % TILE:
        raise ValueError(f"screen size {size} is not a multiple of {TILE}")
    raw, stored = _decoded(rom, sheet)
    tilemap, map_stored = _decoded(rom, map_offset)
    rows = -(-(len(raw) // TILE_BYTES) // per_row)
    raw = raw + b"\0" * (rows * per_row * TILE_BYTES - len(raw))
    tiles = decode_tiles(raw, 4, per_row, rows)
    pitch = per_row * TILE
    if len(tilemap) // 2 != 32 * 32:
        raise ValueError(f"tilemap has {len(tilemap) // 2} entries, expected 1024")
    entries = [struct.unpack_from("<H", tilemap, 2 * i)[0] for i in range(1024)]
    pixels = bytearray(size * size)
    for ty in range(size // TILE):
        for tx in range(size // TILE):
            entry = entries[ty * 32 + tx]
            tile, flip_x, flip_y = entry & 0x3FF, entry & 0x400, entry & 0x800
            for y in range(TILE):
                for x in range(TILE):
                    sx = 7 - x if flip_x else x
                    sy = 7 - y if flip_y else y
                    pixels[(ty * TILE + y) * size + tx * TILE + x] = \
                        tiles[((tile // per_row) * TILE + sy) * pitch + (tile % per_row) * TILE + sx]
    return pixels, stored, map_stored


@dataclass(frozen=True)
class ScreenRef:
    """One screen record: an LZ77 tile sheet, its tilemap, and the record site."""

    sheet: int
    map: int
    pointer_site: int


def find_screens(rom: bytes | bytearray, *, min_tiles: int = 2,
                 max_bytes: int = 0x10000) -> list[ScreenRef]:
    """Find sheet+tilemap pairs by their shape, without an offset table.

    A screen record is two adjacent absolute words: the LZ77 tile sheet and a
    32x32 tilemap whose every entry names a tile the sheet actually holds. A
    lone pointer, a text string that happens to look like one, or a scrambled
    sheet fails at least one of those checks, so the shape is enough to find a
    screen without knowing where its record lives. The result is sorted by
    offset and deduplicated, so two records that share a screen yield one ref.
    """
    end = GBA_BASE + len(rom)
    found: dict[tuple[int, int], int] = {}
    for site in range(0, len(rom) - 8, 4):
        first = int.from_bytes(rom[site:site + 4], "little")
        second = int.from_bytes(rom[site + 4:site + 8], "little")
        if not (GBA_BASE <= first < end and GBA_BASE <= second < end):
            continue
        sheet, map_offset = first - GBA_BASE, second - GBA_BASE
        try:
            raw, _stored = decompress_lz77(rom, sheet)
            tilemap, _map_stored = decompress_lz77(rom, map_offset)
        except ValueError:            # not an LZ77 stream at all
            continue
        if len(tilemap) != 0x800 or not raw or len(raw) % TILE_BYTES:
            continue
        if len(raw) > max_bytes:
            continue
        tiles = len(raw) // TILE_BYTES
        entries = [int.from_bytes(tilemap[2 * i:2 * i + 2], "little")
                   for i in range(1024)]
        if any((entry & MAX_TILES) >= tiles for entry in entries):
            continue
        if len({entry & MAX_TILES for entry in entries}) < min_tiles:
            continue
        found.setdefault((sheet, map_offset), site)
    return [ScreenRef(sheet, map_offset, site)
            for (sheet, map_offset), site in sorted(found.items())]
#: Grey ramp for the preview PNG: index 0 is white and higher indices get
#: darker, so a screen's background ink, core ink and its drop shadow stay
#: distinguishable without copying the ROM's own palette. It is a legibility
#: ramp, not the colour the game shows.
PREVIEW_PALETTE = tuple((255 - 17 * index,) * 3 for index in range(16))


def screen_png(pixels: bytes | bytearray, *, size: int = DEFAULT_SIZE) -> bytes:
    """The composed screen as an indexed PNG, without an emulator.

    Every value in ``pixels`` is a palette index of the tile block, so a screen
    can be looked at and read back right after it was decoded. The palette is
    the grey ramp above: it keeps the art visible and says nothing about the
    in-game colours.
    """
    if len(pixels) != size * size:
        raise ValueError(f"screen is {len(pixels)} pixels, expected {size * size}")
    return write_png(IndexedImage(width=size, height=size,
                                 pixels=bytes(pixels),
                                 palette=PREVIEW_PALETTE))


def preview_path(directory: Path | str, name: str) -> Path:
    """``DIR/<name>.png`` for a job name that is a file name, not a path.

    Job files are data, so a name like ``../../elsewhere`` must not decide where
    a preview is written.
    """
    if not name or name in (".", "..") or "/" in name or "\\" in name \
            or "\0" in name or name != name.strip():
        raise ValueError(f"job name {name!r} is not a file name")
    return Path(directory) / f"{name}.png"


def core_runs(pixels: bytes | bytearray, size: int, top: int, core: int,
              height: int = 16) -> list[tuple[int, int]]:
    """Half-open column runs that hold the core ink colour in one 16-row line.

    Splitting on the core colour, not on "not background", is what separates
    two letters whose one-pixel drop shadow touches.
    """
    runs: list[tuple[int, int]] = []
    start = None
    for x in range(size):
        inked = any(pixels[(top + dy) * size + x] == core for dy in range(height))
        if inked and start is None:
            start = x
        elif not inked and start is not None:
            runs.append((start, x))
            start = None
    if start is not None:
        runs.append((start, size))
    return runs


def _normalised(value: int, core: int, edge: int) -> str:
    if value == core:
        return "1"
    if value == edge:
        return "2"
    return "."


def _shadow_only(previous: tuple[str, ...], art: tuple[str, ...]) -> bool:
    """True when two arts differ only in their right drop-shadow column.

    A letter's column to the right is its one-pixel drop shadow. Letters set
    tight end their ink run before that column, and a line's last letter has it
    clipped by the game, so the same letter is harvested with and without the
    shadow. Any difference left of that column is a different shape.
    """
    if len(previous) != len(art) or len(previous[0]) != len(art[0]):
        return False
    width = len(previous[0])
    return all(previous[dy][dx] == art[dy][dx]
               for dy in range(len(previous)) for dx in range(width - 1))


def _with_more_shadow(previous: tuple[str, ...], art: tuple[str, ...]) -> tuple[str, ...]:
    """Keep the art whose shadow column is complete, independent of order.

    Which screen is measured first must not decide the font: the fullest
    shadow column wins, and a tie is broken by the column itself so two runs
    with the same screens always agree.
    """
    def rank(item: tuple[str, ...]) -> tuple[int, tuple[str, ...]]:
        column = tuple(row[-1] for row in item)
        return (column.count("2"), column)
    return art if rank(art) > rank(previous) else previous
def _last_column_only(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    """True when two arts of one width differ only in their shadow column."""
    width = len(left[0])
    if not width or len(right[0]) != width:
        return False
    return all(a[:-1] == b[:-1] for a, b in zip(left, right, strict=True))


def _shadow_cells(art: tuple[str, ...]) -> int:
    """How many pixels of the last (shadow) column the art paints."""
    return sum(row[-1] != "." for row in art)


def harvest(lines: tuple[Line, ...] | list[Line], pixels: bytes | bytearray, *,
            size: int = DEFAULT_SIZE, height: int = 16,
            field: int | None = None) -> tuple[dict, list]:
    """Letter art (colour-normalised) plus the measured positions of one screen.

    ``1`` is the line's core ink, ``2`` its one-pixel drop shadow and ``.`` the
    field. Two arts of the same character are only allowed for ``.``: the
    sentence period is wider than a dot of an ellipsis, so the wide one is
    stored as ``.final``.

    ``field`` is the palette index the job clears with. Given it, a letter cell
    that holds a third colour (a gloss, a mid tone) is refused by name instead
    of being turned into a hole: the two-colour model would silently delete it.
    The one other tolerance is the shadow column of a line's *last* letter: the
    game clips it, so a terminal run can be one shadow column short of the same
    letter mid-line (``"please follow ... your"`` ends in a clipped ``r``). That
    run keeps the fuller art instead of failing, and the check stays strict for
    every letter that is not at a line end.
    """
    glyphs: dict[str, tuple[str, ...]] = {}
    clipped: set[str] = set()        # stored art came from a line's last run
    measured = []
    for line in lines:
        letters = [char for char in line.text if char != " "]
        runs = core_runs(pixels, size, line.top, line.core, height)
        if len(runs) != len(letters):
            raise ValueError(f"{line.text!r}: {len(runs)} ink runs for {len(letters)} letters")
        for i, (start, end) in enumerate(runs):
            char = letters[i]
            final = i + 1 == len(runs)
            width = end - start + 1          # ink plus its one-pixel shadow
            if field is not None:
                for dy in range(height):
                    for dx in range(width):
                        value = pixels[(line.top + dy) * size + start + dx]
                        if value not in (line.core, line.edge, field):
                            raise ValueError(
                                f"letter {char!r} at x={start + dx} y={line.top + dy} "
                                f"has colour {value}, not core {line.core}, edge "
                                f"{line.edge} or field {field}")
            art = tuple("".join(_normalised(pixels[(line.top + dy) * size + start + dx],
                                            line.core, line.edge)
                                for dx in range(width)) for dy in range(height))
            previous = glyphs.get(char)
            if previous is not None and previous != art:
                if char != ".":
                    if not ((final or char in clipped)
                            and _last_column_only(previous, art)):
                        raise ValueError(f"letter {char!r} has two arts "
                                         f"({line.top}, {start})")
                    # Keep the art with the painted shadow, whatever order the
                    # lines were measured in.
                    fuller = art if _shadow_cells(art) > _shadow_cells(previous) else previous
                    glyphs[char] = fuller
                    if fuller is art:
                        clipped.discard(char)
                else:
                    wide = max((previous, art), key=lambda item: len(item[0]))
                    glyphs[".final"] = wide
                    glyphs["."] = previous if wide is art else art
            else:
                glyphs[char] = art
                if final:
                    clipped.add(char)
                else:
                    clipped.discard(char)
        measured.append((line, runs, letters))
    return glyphs, measured


def merge(glyphs: dict[str, tuple[str, ...]],
          extra: dict[str, tuple[str, ...]]) -> None:
    """Join the alphabets of several screens, refusing a letter with two arts.

    The period is special: a screen that only has sentence-final periods stores
    the wide art under ``.``, a screen with an ellipsis stores the narrow dot
    under ``.`` and the wide one under ``.final``. Which art lands under ``.``
    must not depend on the order the screens are merged in, so both keys are
    resolved together by width: the narrow art always becomes ``.`` and the
    wide one ``.final``.
    """
    periods = {art for char in (".", ".final") for art in (glyphs.get(char), extra.get(char))
               if art is not None}
    for char, art in extra.items():
        if char in (".", ".final"):
            continue
        if char in glyphs and glyphs[char] != art:
            if _shadow_only(glyphs[char], art):
                glyphs[char] = _with_more_shadow(glyphs[char], art)
                continue
            raise ValueError(f"letter {char!r} differs between the measured screens")
        glyphs.setdefault(char, art)
    if periods:
        ordered = sorted(periods, key=lambda art: (len(art[0]), art))
        glyphs["."] = ordered[0]
        if len(ordered) > 1:
            glyphs[".final"] = ordered[-1]
        else:
            glyphs.pop(".final", None)


def advances(glyphs: dict[str, tuple[str, ...]], gap: int = DEFAULT_GAP) -> dict[str, int]:
    """One advance per letter: art width (ink plus shadow) and ``gap`` pixels."""
    if gap < 0:
        raise ValueError(f"gap must not be negative, got {gap}")
    return {char: len(art[0]) + gap for char, art in glyphs.items() if char != ".final"}


def replay(glyphs: dict[str, tuple[str, ...]], measured, pixels: bytes | bytearray, *,
           size: int = DEFAULT_SIZE, height: int = 16,
           field: int = DEFAULT_BACKGROUND) -> None:
    """Prove that the harvested art at the measured positions is the source.

    Like :func:`harvest`, the shadow column of a line's last letter is not
    compared: the game clips it, so that run is allowed to be one column short.
    """
    for line, runs, letters in measured:
        for i, (start, _end) in enumerate(runs):
            char = letters[i]
            at_end = i + 1 == len(runs)
            final = char == "." and i + 1 == len(letters) and line.text.endswith(".") \
                and not line.text.endswith("...")
            art = glyphs[".final" if final and ".final" in glyphs else char]
            last = i + 1 == len(letters)
            width = len(art[0])
            for dy, row in enumerate(art):
                for dx, cell in enumerate(row):
                    if cell == "." or (at_end and dx + 1 == len(row)):
                        continue
                    value = pixels[(line.top + dy) * size + start + dx]
                    if value == (line.core if cell == "1" else line.edge):
                        continue
                    # The shadow column of a line's last letter is clipped by the
                    # game when the line runs into the box edge; the harvested art
                    # keeps the shadow, the screen does not show it.
                    if last and dx == width - 1 and value == field:
                        continue
                    raise ValueError(f"replay differs at {char!r} "
                                     f"x={start + dx} y={line.top + dy}")


@dataclass(frozen=True)
class TranscribedLine:
    """What the pixels of one line band actually say."""

    top: int
    text: str
    unknown: tuple[int, ...] = ()


def alphabet_to_dict(glyphs: dict[str, tuple[str, ...]]) -> dict[str, list[str]]:
    """Serialise a harvested alphabet as plain JSON-friendly rows."""
    return {char: list(art) for char, art in sorted(glyphs.items())}


def alphabet_from_dict(data: dict, name: str = "alphabet") -> dict[str, tuple[str, ...]]:
    """Read an alphabet written by :func:`alphabet_to_dict`.

    The rows are the only content of an alphabet, so they are validated instead
    of trusted: a char key, non-empty rows, one width for all rows, and only the
    three cells the model knows (``1`` ink, ``2`` shadow, ``.`` field).
    """
    if not isinstance(data, dict) or not data:
        raise ValueError(f"{name}: empty alphabet")
    glyphs: dict[str, tuple[str, ...]] = {}
    for char, rows in data.items():
        # ".final" is the one named art: the wide sentence period, kept apart
        # from the narrow ellipsis dot because the two are different pixels.
        if not isinstance(char, str) or (len(char) != 1 and char != ".final"):
            raise ValueError(f"{name}: {char!r} is not a single character")
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"{name}: {char!r} has no rows")
        if any(not isinstance(row, str) or not row for row in rows):
            raise ValueError(f"{name}: {char!r} has an empty row")
        if len({len(row) for row in rows}) != 1:
            raise ValueError(f"{name}: {char!r} has rows of different widths")
        bad = {cell for row in rows for cell in row} - {"1", "2", "."}
        if bad:
            raise ValueError(f"{name}: {char!r} uses {sorted(bad)}")
        glyphs[char] = tuple(rows)
    return glyphs


def _read_art(pixels: bytes | bytearray, top: int, start: int, width: int,
              core: int, edge: int, *, size: int, height: int) -> tuple[str, ...]:
    return tuple("".join(_normalised(pixels[(top + dy) * size + start + dx], core, edge)
                         for dx in range(width)) for dy in range(height))


def _cell_differences(left: tuple[str, ...],
                      right: tuple[str, ...]) -> list[tuple[int, int]]:
    return [(dy, dx) for dy, (a, b) in enumerate(zip(left, right, strict=False))
            for dx, (x, y) in enumerate(zip(a, b, strict=False)) if x != y]


def transcribe(pixels: bytes | bytearray,
               lines: tuple[Line, ...] | list[Line],
               glyphs: dict[str, tuple[str, ...]], *,
               size: int = DEFAULT_SIZE, height: int = DEFAULT_BAND,
               gap: int = DEFAULT_GAP, space: int = DEFAULT_SPACE) -> list[TranscribedLine]:
    """Read the words back out of a screen with a known alphabet.

    This is :func:`harvest` and :func:`render_line` run backwards: one ink run is
    one letter, its art is compared cell for cell with the alphabet, and the gap
    between two runs becomes spaces. No OCR and no confidence: a run that matches
    nothing becomes ``?`` and its x position is reported, so a wrong build is
    named instead of smoothed over.

    The alphabet's ``.final`` (wide sentence period) and ``.`` (ellipsis dot) are
    both read as ``.``; the width tells them apart, so they must stay two entries.
    """
    by_width: dict[int, list[tuple[str, tuple[str, ...]]]] = {}
    for char, art in glyphs.items():
        by_width.setdefault(len(art[0]), []).append(
            ("." if char == ".final" else char, art))
    advance = advances(glyphs, gap)

    lines_read: list[TranscribedLine] = []
    for line in lines:
        runs = core_runs(pixels, size, line.top, line.core, height)
        text = ""
        unknown: list[int] = []
        cursor = None
        for index, (start, end) in enumerate(runs):
            # One run is the ink of one letter; the art adds its one-pixel drop
            # shadow column, exactly as harvest measures it.
            width = end - start + 1
            art = _read_art(pixels, line.top, start, width, line.core, line.edge,
                            size=size, height=height)
            at_end = index + 1 == len(runs)
            match = None
            for char, candidate in by_width.get(width, ()):
                differences = _cell_differences(candidate, art)
                if not differences:
                    match = char
                    break
                # The game clips the shadow column of a line's last letter; that
                # run may differ from the saved art in its last column only.
                if at_end and match is None and all(dx == width - 1
                                                    for _dy, dx in differences):
                    match = char
            if match is None:
                unknown.append(start)
                text += "?"
                cursor = start + width + gap
                continue
            if cursor is not None:
                # A space paints `space` pixels and does not add the letter gap,
                # so whole spaces are what is left after the previous advance.
                text += " " * max(0, round((start - cursor) / space)) if space else ""
            text += match
            cursor = start + advance[match]
        lines_read.append(TranscribedLine(top=line.top, text=text,
                                          unknown=tuple(unknown)))
    return lines_read


def clear_line(pixels: bytearray, line: Line, *, size: int = DEFAULT_SIZE,
               start: int = DEFAULT_START, box: tuple[int, int] | None = None,
               background: int = 1, height: int = 16) -> None:
    left, right = box or (start, size)
    for dy in range(height):
        for x in range(left, right):
            pixels[(line.top + dy) * size + x] = background


def render_line(glyphs: dict[str, tuple[str, ...]], adv: dict[str, int],
                pixels: bytearray, line: Line, text: str, *, size: int = DEFAULT_SIZE,
                start: int = DEFAULT_START, space: int = DEFAULT_SPACE,
                height: int = 16) -> int:
    """Paint ``text`` into the line band; returns the x after the last glyph."""
    x = start
    missing = [char for char in text if char != " " and char not in glyphs]
    if missing:
        raise ValueError(f"missing glyphs: {''.join(missing)}")
    for index, char in enumerate(text):
        if char == " ":
            x += space
            continue
        # Same rule as replay: only a sentence-final period uses the wide art;
        # the last dot of an ellipsis is a dot like its neighbours.
        final = char == "." and index + 1 == len(text) \
            and not text.endswith("...") and ".final" in glyphs
        key = ".final" if final else char
        art = glyphs[key]
        for dy, row in enumerate(art):
            for dx, cell in enumerate(row):
                if cell == ".":
                    continue
                pixels[(line.top + dy) * size + x + dx] = line.core if cell == "1" else line.edge
        # The wide sentence period is painted but only the narrow dot has an
        # advance; advancing by the narrow width would let the final pixels run
        # past the box (or into the next row) without any check noticing. Keep
        # the letter's gap, but count the art that was really painted.
        x += len(art[0]) + (adv[char] - len(glyphs[char][0]))
    return x


def _tile_grid(tiles: bytes | bytearray, tile: int) -> list[list[int]]:
    grid = [[0] * TILE for _ in range(TILE)]
    for y in range(TILE):
        for x in range(TILE):
            base = tile * TILE_BYTES + y * 4 + x // 2
            grid[y][x] = (tiles[base] & 0xF) if x % 2 == 0 else (tiles[base] >> 4)
    return grid


def _pack_grid(grid, count: int) -> bytes:
    blob = bytearray(TILE_BYTES)
    for y in range(TILE):
        for x in range(TILE):
            value = grid[y][x] & 0xF
            blob[y * 4 + x // 2] |= value << (0 if x % 2 == 0 else 4)
    return bytes(blob)


def compose_tiles(pixels: bytes | bytearray, tiles: bytes | bytearray,
                  entries: list[int], *, size: int = DEFAULT_SIZE) -> tuple[bytes, bytes, int]:
    """Rebuild only the cells that changed; reuse a tile, append a new one.

    Returns the new tile block, the new tilemap bytes and the number of appended
    tiles. A cell that already shows the edited 8x8 pattern keeps its entry, so
    a shared blank tile is never painted twice.
    """
    tile_block = bytearray(tiles)
    count = len(tile_block) // TILE_BYTES
    lookup: dict[tuple, int] = {}
    for tile in range(count):
        lookup[tuple(tuple(row) for row in _tile_grid(tile_block, tile))] = tile
    new_entries = list(entries)
    added = 0
    for ty in range(size // TILE):
        for tx in range(size // TILE):
            grid = tuple(tuple(pixels[(ty * TILE + y) * size + tx * TILE + x]
                               for x in range(TILE)) for y in range(TILE))
            entry = entries[ty * 32 + tx]
            old = _tile_grid(tile_block, entry & 0x3FF)
            shown = tuple(tuple(old[7 - y if entry & 0x800 else y][7 - x if entry & 0x400 else x]
                                for x in range(TILE)) for y in range(TILE))
            if grid == shown:
                continue
            tile = lookup.get(grid)
            if tile is None:
                tile = count
                if tile > MAX_TILES:
                    raise ValueError(f"tile index {tile} does not fit the 10-bit "
                                     f"tilemap field; the next bit is the x-flip")
                count += 1
                lookup[grid] = tile
                tile_block += _pack_grid(grid, count)
                added += 1
            new_entries[ty * 32 + tx] = tile | (entry & 0xF000)
    new_map = b"".join(struct.pack("<H", entry) for entry in new_entries)
    return bytes(tile_block), new_map, added


def _place(rom: bytearray, at_offset: int, blob: bytes, consumed: int, *,
           name: str, kind: str, relocate: bool,
           listed: tuple[int, ...]) -> tuple[int, str, tuple[int, ...]]:
    """Write ``blob`` in place, or move a grown stream onto its listed pointers.

    A stream only moves when the job says ``relocate: true`` and names the
    pointer sites; the rewrite set is exactly that list, never a scan. The scan
    still runs as a guard: an aligned word outside the list that points at the
    old address means the pointer inventory is incomplete, and rewriting only
    the listed sites would leave a reader on the abandoned English block.
    """
    if len(blob) <= consumed:
        rom[at_offset:at_offset + len(blob)] = blob
        return at_offset, f"{at_offset:#x} in place ({len(blob)}<={consumed})", ()
    if not relocate:
        raise ValueError(f"{name}: {kind} stream grows from {consumed} to "
                         f"{len(blob)} bytes; set \"relocate\": true and list "
                         f"its pointer sites")
    if not listed:
        raise ValueError(f"{name}: {kind} stream must move, but the job lists "
                         f"no {kind}_pointers; relocation rewrites only listed sites")
    pointer = (GBA_BASE + at_offset).to_bytes(4, "little")
    sites = [at for at in range(0, len(rom) - 3, 4) if rom[at:at + 4] == pointer]
    for site in listed:
        if site not in sites:
            raise ValueError(f"{name}: listed {kind} pointer {site:#x} does not "
                             f"point at {at_offset:#x}")
    outside = [site for site in sites if site not in listed]
    if outside:
        raise ValueError(f"{name}: the aligned word at {outside[0]:#x} also "
                         f"points at {at_offset:#x} but is not a listed "
                         f"{kind} pointer; add it or the reader would keep the "
                         f"old English block")
    allocator = PoolAllocator(bytes(rom), min_run=len(blob) + 64,
                              reserved_ranges=graphic_lock_ranges(bytes(rom)))
    target = allocator.alloc(len(blob) + 32, align=4) + 16
    if target + len(blob) > len(rom):
        raise ValueError(f"relocation target {target:#x} is outside the ROM")
    rom[target:target + len(blob)] = blob
    new_pointer = (GBA_BASE + target).to_bytes(4, "little")
    for site in listed:
        rom[site:site + 4] = new_pointer
    return (target, f"{at_offset:#x} -> {target:#x} ({len(blob)}>{consumed}, "
                    f"{len(listed)} pointer)", tuple(listed))


@dataclass(frozen=True)
class ScreenReport:
    name: str
    lines: tuple[dict, ...]
    sheet_place: str
    map_place: str
    tiles: int
    added: int
    rewritten: dict[str, list[int]] | None = None

    def row(self) -> dict:
        return {"name": self.name, "lines": list(self.lines),
                "sheet": self.sheet_place, "map": self.map_place,
                "tiles": self.tiles, "added": self.added,
                "rewritten": self.rewritten or {"sheet": [], "map": []}}


def apply(rom: bytes, jobs: list[ScreenJob], *, size: int = DEFAULT_SIZE,
          per_row: int = DEFAULT_PER_ROW) -> tuple[bytes, list[ScreenReport]]:
    """Repaint every screen, then place both streams of each screen."""
    patched = bytearray(rom)
    # Compose first: every screen measures the same untouched English ROM, and
    # the alphabets are joined before anything is written.
    composed: list[tuple[ScreenJob, bytearray, int, int, dict, dict]] = []
    glyphs: dict[str, tuple[str, ...]] = {}
    for job in jobs:
        for site in job.sheet_pointers:
            _expect_pointer(patched, site, job.sheet)
        for site in job.map_pointers:
            _expect_pointer(patched, site, job.map)
        pixels, stored, map_stored = decode_screen(patched, job.sheet, job.map,
                                                   per_row=per_row, size=size)
        _verify_screen(pixels, job)
        found, measured = harvest(job.lines, pixels, size=size, height=job.height,
                                  field=job.background)
        replay(found, measured, pixels, size=size, height=job.height,
               field=job.background)
        merge(glyphs, found)
        composed.append((job, pixels, stored, map_stored, found, {}))
    gaps = {job.gap for job in jobs}
    if len(gaps) > 1:
        raise ValueError(f"jobs disagree about the letter gap: {sorted(gaps)}")
    adv = advances(glyphs, gaps.pop() if gaps else DEFAULT_GAP)

    reports: list[ScreenReport] = []
    effective: list[tuple[ScreenJob, int, int]] = []
    for job, pixels, stored, map_stored, _found, _ in composed:
        line_rows = []
        for line in job.lines:
            clear_line(pixels, line, size=size, start=job.start, box=job.box,
                       background=job.background, height=job.height)
            end = render_line(glyphs, adv, pixels, line, line.new_text, size=size,
                              start=job.start, space=job.space, height=job.height)
            left, right = job.box or (job.start, size)
            if end > right:
                raise ValueError(f"{job.name}/{line.new_text!r} ends at {end}, box ends at {right}")
            line_rows.append({"top": line.top, "text": line.text,
                              "new_text": line.new_text,
                              "width_px": end - left, "end_px": end})
        raw, stored_before = _decoded(patched, job.sheet)
        tilemap, _ = _decoded(patched, job.map)
        entries = [struct.unpack_from("<H", tilemap, 2 * i)[0] for i in range(1024)]
        # Pad only up to the highest tile the tilemap actually shows. Padding the
        # block to whole rows would add blank zero tiles that no entry uses and
        # make the recompressed stream grow even when nothing changed.
        needed = (max(entry & 0x3FF for entry in entries) + 1) * TILE_BYTES
        if len(raw) < needed:
            raw = raw + b"\0" * (needed - len(raw))
        tiles, new_map, added = compose_tiles(pixels, raw, entries, size=size)
        packed = compress_lz77(tiles)
        packed_map = compress_lz77(new_map)
        sheet_target, sheet_place, sheet_sites = _place(
            patched, job.sheet, packed, stored, name=job.name, kind="sheet",
            relocate=job.relocate, listed=job.sheet_pointers)
        map_target, map_place, map_sites = _place(
            patched, job.map, packed_map, map_stored, name=job.name, kind="map",
            relocate=job.relocate, listed=job.map_pointers)
        effective.append((job, sheet_target, map_target))
        reports.append(ScreenReport(job.name, tuple(line_rows), sheet_place, map_place,
                                    len(tiles) // TILE_BYTES, added,
                                    {"sheet": list(sheet_sites),
                                     "map": list(map_sites)}))

    # Prove the written ROM decodes back to the composed pixels.
    for job, sheet_target, map_target in effective:
        check, _stored, _map = decode_screen(patched, sheet_target, map_target,
                                             per_row=per_row, size=size)
        expected = next(pixels for candidate, pixels, *_ in composed if candidate is job)
        if bytes(check) != bytes(expected):
            raise ValueError(f"{job.name} at {job.sheet:#x} does not round-trip")
    return bytes(patched), reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rom", type=Path, required=True,
                        help="ROM with the original English screens")
    parser.add_argument("--job", type=Path, action="append", default=[],
                        help="screen job JSON (repeatable)")
    parser.add_argument("--scan", action="store_true",
                        help="list every screen found by record shape and exit")
    parser.add_argument("--out-rom", type=Path, help="write the patched ROM")
    parser.add_argument("--report", type=Path, help="write a JSON report")
    parser.add_argument("--alphabet", type=Path,
                        help="read/write the harvested letter art as JSON")
    parser.add_argument("--read", action="store_true",
                        help="read the screen with --alphabet and compare to the job's new_text")
    parser.add_argument("--height", type=int, default=None,
                        help="rows of one line band, used by --check and --read "
                             f"(default {DEFAULT_BAND}; the Link screens use 12, "
                             "the ending face 20)")
    parser.add_argument("--png", type=Path,
                        help="write one preview PNG per screen into this directory")
    parser.add_argument("--check", action="store_true", help="measure only; the preview is only written with --png")
    args = parser.parse_args(argv)
    if args.scan:
        refs = find_screens(args.rom.read_bytes())
        rows = [{"sheet": f"0x{ref.sheet:07X}", "map": f"0x{ref.map:07X}",
                 "pointer_site": f"0x{ref.pointer_site:07X}"} for ref in refs]
        print(json.dumps({"screens": rows, "count": len(rows)}))
        return 0
    if not args.job:
        parser.error("--job is required unless --scan is given")
    if args.read and not args.alphabet:
        parser.error("--read needs --alphabet: the letters are harvested elsewhere")
    if args.read and (args.check or args.out_rom):
        parser.error("--read only measures; do not combine it with --check or --out-rom")

    jobs: list[ScreenJob] = []
    for path in args.job:
        _data, loaded = load_jobs(path)
        jobs.extend(loaded)
    if args.png:
        args.png.mkdir(parents=True, exist_ok=True)
        rom = args.rom.read_bytes()
        written: set[str] = set()
        for job in jobs:
            target = preview_path(args.png, job.name)
            key = job.name.casefold()
            if key in written:
                raise ValueError(f"two job files use the name {job.name!r}")
            written.add(key)
            _verify_pointers(rom, job)
            pixels, _s, _m = decode_screen(rom, job.sheet, job.map)
            target.write_bytes(screen_png(pixels))
            print(f"{job.name}: {target}")
        if not (args.check or args.out_rom):
            return 0
    if args.check:
        rom = args.rom.read_bytes()
        glyphs: dict[str, tuple[str, ...]] = {}
        for job in jobs:
            _verify_pointers(rom, job)
            pixels, _s, _m = decode_screen(rom, job.sheet, job.map)
            _verify_screen(pixels, job)
            band = args.height if args.height is not None else job.height
            found, measured = harvest(job.lines, pixels, height=band,
                                      field=job.background)
            replay(found, measured, pixels, height=band,
                   field=job.background)
            merge(glyphs, found)
        if args.alphabet:
            args.alphabet.write_text(json.dumps(
                {"alphabet": alphabet_to_dict(glyphs)}, indent=1) + "\n", encoding="utf-8")
        print(f"{len(glyphs)} arts, {len(jobs)} screen(s), {sum(len(j.lines) for j in jobs)} lines"
              + (f", alphabet {args.alphabet}" if args.alphabet else ""))
        return 0

    if args.read:
        glyphs = alphabet_from_dict(
            json.loads(args.alphabet.read_text(encoding="utf-8")).get("alphabet"),
            args.alphabet.name)
        rom = args.rom.read_bytes()
        rows = []
        for job in jobs:
            # A moved screen is read through its pointer words, exactly like
            # ``apply`` writes it; a job without sites uses its measured offset.
            sheet = _listed_target(rom, job.sheet_pointers, job.sheet,
                                   kind="sheet", name=job.name)
            mapping = _listed_target(rom, job.map_pointers, job.map,
                                     kind="map", name=job.name)
            pixels, _s, _m = decode_screen(rom, sheet, mapping)
            band = args.height if args.height is not None else job.height
            read = transcribe(pixels, job.lines, glyphs, height=band,
                              gap=job.gap, space=job.space)
            for line, got in zip(job.lines, read, strict=True):
                rows.append({"screen": job.name, "top": got.top,
                             "expected": line.new_text, "read": got.text,
                             "unknown": list(got.unknown),
                             "ok": got.text == line.new_text and not got.unknown})
                status = "ok" if rows[-1]["ok"] else "MISMATCH"
                print(f"{job.name} {got.top}: {got.text!r} ({status})")
        matched = sum(1 for row in rows if row["ok"])
        data = {"ok": matched == len(rows), "lines": len(rows), "matched": matched,
                "rows": rows}
        if args.report:
            args.report.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n",
                                   encoding="utf-8")
        print(json.dumps({key: data[key] for key in ("ok", "lines", "matched")}))
        return 0 if data["ok"] else 1
    if not args.out_rom:
        parser.error("--out-rom is required unless --check is used")
    patched, reports = apply(args.rom.read_bytes(), jobs)
    args.out_rom.write_bytes(patched)
    for report in reports:
        print(f"{report.name}: {report.tiles} tiles ({report.added} new); "
              f"{report.sheet_place}; {report.map_place}")
    if args.report:
        args.report.write_text(json.dumps(
            {"ok": True, "screens": [row.row() for row in reports]},
            indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
