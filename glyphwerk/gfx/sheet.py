"""Baked label strips inside a compressed sheet: harvest, repaint, fit in place.

Radical Red's menus draw many words as pixels: a sheet of 4 bpp tiles is
compressed into the ROM, a tilemap shows a fixed run of its tiles, and no text
engine is involved. Translating one means redrawing pixels inside that run, and
four such labels were done with four one-off scripts. This module is the same
work as data:

* :class:`Sheet` opens an LZ77 stream, verifies the pointer that addresses it,
  and hands out the tile block the screen shows.
* :class:`SheetLabel` describes one label: which tiles form the strip, the
  English text that is visible there (so the font can be measured from the
  pixels themselves), the replacement text, and the letterforms that German
  needs but English never had.
* :func:`apply` repaints every label, recompresses each sheet and refuses the
  whole batch if one stream no longer fits where it was stored.

No ROM offsets are hard-coded; a job file names them. Everything except the
final byte write is pure data, which is what the tests exercise.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from glyphwerk.gfx.lz77 import compress_lz77, decompress_lz77
from glyphwerk.gfx.stripfont import (
    Glyph,
    Strip,
    StripFont,
    build_font,
    fit_pitch,
    fit_proportional,
    render,
    reproduces,
)
from glyphwerk.rom.relocate import PoolAllocator, graphic_lock_ranges

TILE_BYTES = 32


def _offset(value: int | str) -> int:
    return value if type(value) is int else int(value, 0)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Sheet:
    """One compressed sheet in the ROM and the tiles read from it."""

    offset: int
    raw: bytes
    stored: int
    capacity: int | None = None

    @classmethod
    def open(cls, rom: bytes, offset: int, *, pointers: tuple[int, ...] = (),
             capacity: int | None = None) -> Sheet:
        raw, stored = decompress_lz77(rom, offset)
        want = (0x08000000 + offset).to_bytes(4, "little")
        for site in pointers:
            if rom[site:site + 4] != want:
                raise ValueError(f"pointer at {site:#x} is "
                                 f"{int.from_bytes(rom[site:site + 4], 'little'):#010x}, "
                                 f"expected {0x08000000 + offset:#010x}")
        if capacity is not None:
            if capacity < stored:
                raise ValueError(f"capacity {capacity} is smaller than the stored {stored} bytes")
            tail = rom[offset + stored:offset + capacity]
            if len(tail) != capacity - stored or set(tail) - {0x00, 0xFF}:
                raise ValueError(f"capacity {capacity:#x} reaches past the free tail at "
                                 f"{offset + stored:#x}; it must be 00 or FF up to the end")
        return cls(offset, raw, stored, capacity)

    @property
    def room(self) -> int:
        """Bytes usable before the next block starts."""
        return self.capacity if self.capacity is not None else self.stored

    @property
    def tiles(self) -> int:
        return len(self.raw) // TILE_BYTES

    def block(self, tiles: tuple[int, ...]) -> bytes:
        """The listed tiles in the given order, as one contiguous block."""
        if not tiles:
            raise ValueError("tile list is empty")
        if max(tiles) >= self.tiles:
            raise ValueError(f"tile {max(tiles)} outside a sheet of {self.tiles} tiles")
        return b"".join(self.raw[t * TILE_BYTES:(t + 1) * TILE_BYTES] for t in tiles)


@dataclass(frozen=True)
class SheetLabel:
    """One label strip to repaint, independent of any ROM."""

    name: str
    sheet: int
    tiles: tuple[int, ...]
    cols: int
    new_text: str
    text: str | None = None
    glyphs: dict[str, Glyph] = field(default_factory=dict)
    font: dict | None = None
    background: int = 0
    rows: tuple[int, int] | None = None
    positions: tuple[int, ...] | None = None
    keep_rows: tuple[int, ...] = ()
    clear_rows: tuple[int, int] | None = None
    clear_cols: tuple[int, int] | None = None
    clear: str = "box"
    align: str = "left"
    space: int | None = None
    start: int | None = None
    capacity: int | None = None
    pointers: tuple[int, ...] = ()
    source_sha256: str | None = None
    relocate: bool = False
    monospace: bool = False
    proportional: bool = False
    insets: dict[str, int] = field(default_factory=dict)
    max_pitch: int = 8

    @classmethod
    def from_dict(cls, row: dict, where: str) -> SheetLabel:
        for key in ("name", "sheet", "tiles", "new_text"):
            if key not in row:
                raise ValueError(f"{where}: missing {key!r}")
        tiles = tuple(_offset(t) for t in row["tiles"])
        cols = row.get("cols", len(tiles))
        if cols < 1 or len(tiles) % cols:
            raise ValueError(f"{where}: {len(tiles)} tiles do not fill {cols} columns")
        glyphs = {}
        for char, art in (row.get("glyphs") or {}).items():
            if len(char) != 1:
                raise ValueError(f"{where}: glyph key {char!r} is not one character")
            lines = tuple(art["rows"] if isinstance(art, dict) else art)
            advance = art.get("advance") if isinstance(art, dict) else None
            glyphs[char] = Glyph(lines, advance or len(lines[0]) + 1)
        rows = tuple(row["rows"]) if row.get("rows") else None
        positions = tuple(row["positions"]) if row.get("positions") else None
        clear = tuple(row["clear_rows"]) if row.get("clear_rows") else None
        cols_clear = tuple(row["clear_cols"]) if row.get("clear_cols") else None
        mode = str(row.get("clear", "box"))
        if mode not in ("box", "ink"):
            raise ValueError(f"{where}: clear must be 'box' or 'ink', not {mode!r}")
        align = str(row.get("align", "left"))
        if align not in ("left", "center"):
            raise ValueError(f"{where}: align must be 'left' or 'center', not {align!r}")
        if align == "center" and row.get("start") is not None:
            raise ValueError(f"{where}: align='center' and start= contradict each other")
        if row.get("proportional") and row.get("monospace"):
            raise ValueError(f"{where}: proportional and monospace contradict each other")
        if row.get("proportional") and not row.get("text"):
            raise ValueError(f"{where}: proportional needs the visible text to measure")
        return cls(
            name=str(row["name"]), sheet=_offset(row["sheet"]), tiles=tiles, cols=int(cols),
            new_text=str(row["new_text"]), text=row.get("text"),
            glyphs=glyphs, font=row.get("font"), background=int(row.get("background", 0)),
            rows=rows, positions=positions,
            keep_rows=tuple(row.get("keep_rows", ())), clear_rows=clear, clear_cols=cols_clear,
            clear=mode, align=align,
            space=row.get("space"), start=row.get("start"),
            capacity=_offset(row["capacity"]) if row.get("capacity") is not None else None,
            pointers=tuple(_offset(p) for p in row.get("pointers", ())),
            source_sha256=row.get("source_sha256"),
            relocate=bool(row.get("relocate", False)),
            monospace=bool(row.get("monospace", False)),
            proportional=bool(row.get("proportional", False)),
            insets={str(char): int(value)
                    for char, value in (row.get("insets") or {}).items()},
            max_pitch=int(row.get("max_pitch", 8)),
        )


@dataclass(frozen=True)
class DonorReport:
    """What one donated strip contributed, for the JSON report."""

    name: str
    sheet: int
    letters: tuple[str, ...]
    width_px: int
    text_px: int
    glyphs: int

    def row(self) -> dict:
        return {"name": self.name, "sheet": f"{self.sheet:#x}",
                "letters": "".join(self.letters), "width_px": self.width_px,
                "text_px": self.text_px, "glyphs": self.glyphs}


@dataclass(frozen=True)
class LabelReport:
    name: str
    sheet: int
    tiles: int
    width_px: int
    needed_px: int
    fits: bool
    stored_before: int
    stored_after: int
    capacity: int | None = None
    relocated_to: int | None = None
    rewritten_pointers: tuple[int, ...] = ()

    def row(self) -> dict:
        return {"name": self.name, "sheet": f"{self.sheet:#x}", "tiles": self.tiles,
                "width_px": self.width_px, "needed_px": self.needed_px, "fits": self.fits,
                "stored_before": self.stored_before, "stored_after": self.stored_after,
                "capacity": self.capacity,
                "relocated_to": f"{self.relocated_to:#x}" if self.relocated_to else None,
                "pointers_rewritten": [f"{site:#x}" for site in self.rewritten_pointers]}


def _ink_width(font: StripFont, text: str) -> int:
    """The width the line really inks, without the trailing cell gap."""
    # The trailing gap after the last glyph is not ink, so it is not width. The
    # cell is wider than the letter when the advance leaves a gap of ``g``
    # pixels; subtracting 1 was only right for ``g == 1``.
    width = font.measure(text)
    if text and text[-1] != " ":
        glyph = font.glyphs.get(text[-1])
        # A missing letter is the caller's error, not a reason to guess a width.
        if glyph is not None:
            width -= glyph.advance - len(glyph.rows[0])
    return width


def _centred(font: StripFont, label: SheetLabel, strip: Strip) -> StripFont:
    """Put the rendered line in the middle of the clear range.

    ``clear_cols`` is ``[start, end)`` - exactly the columns :func:`paint`
    replaces - so the usable width is ``right - left``, not ``right - left + 1``.
    """
    if font.missing(label.new_text):
        # The caller turns this into the named "no glyph for ..." error; a
        # KeyError here would hide which letter is missing.
        return font
    left, right = label.clear_cols or (0, strip.width)
    text_px = _ink_width(font, label.new_text)
    if text_px > right - left:
        raise ValueError(f"{label.name}: text needs {text_px}px but the clear range "
                         f"is only {right - left}px wide")
    start = left + (right - left - text_px) // 2
    return font.__class__(font.glyphs, font.top, font.height, font.shades,
                          font.background, font.space, start)


def _font(label: SheetLabel, strip: Strip):
    if label.font is not None:
        # A strip with an outline or a shadow row cannot be split into glyph
        # runs: every column looks inked. The hand-written edits of such labels
        # carried the geometry and the letterforms as data, and so does a job.
        spec = label.font
        font = StripFont(dict(label.glyphs), int(spec["top"]), int(spec["height"]),
                         tuple(spec["shades"]), label.background, int(spec["space"]),
                         int(spec.get("start", spec.get("start_px", 0))))
        if label.align == "center":
            font = _centred(font, label, strip)
        elif label.start is not None:
            font = font.__class__(font.glyphs, font.top, font.height, font.shades,
                                  font.background, font.space, label.start)
        missing = font.missing(label.new_text)
        if missing:
            raise ValueError(f"{label.name}: no glyph for {''.join(missing)!r}")
        return font
    if label.text is None:
        raise ValueError(f"{label.name}: a known text or an explicit font is required")
    if label.monospace:
        font = fit_pitch(strip, label.text, rows=label.rows, max_pitch=label.max_pitch)
    elif label.proportional:
        font = fit_proportional(strip, label.text, rows=label.rows, insets=label.insets)
    else:
        font = build_font(strip, label.text,
                          rows=label.rows,
                          positions=list(label.positions) if label.positions else None)
    if label.space is not None:
        font = font.__class__(font.glyphs, font.top, font.height, font.shades,
                              font.background, label.space, font.start)
    if label.start is not None:
        font = font.__class__(font.glyphs, font.top, font.height, font.shades,
                              font.background, font.space, label.start)
    if label.glyphs:
        font = font.with_glyphs(label.glyphs)
    if label.align == "center":
        font = _centred(font, label, strip)
    missing = font.missing(label.new_text)
    if missing:
        raise ValueError(f"{label.name}: no glyph for {''.join(missing)!r}")
    return font


def paint(strip: Strip, font, label: SheetLabel) -> Strip:
    """Overwrite the text band with the new text, leaving the frame alone.

    ``clear="box"`` (the default) replaces the whole box with the rendered
    patch. ``clear="ink"`` only repaints pixels that belong to the old glyphs,
    so a plaque keeps its rounded corners and any scenery colour inside the
    box; new ink is still written over them, which lets a longer word grow.

    The ink set is the font's shades plus every palette index that actually
    appears in the measured art of the old text. A highlight baked with a fixed
    hex index is not in ``shades``; without the second source it would survive
    as a ghost pixel next to the new word.
    """
    patch = render(font, label.new_text, width=strip.width, height=strip.height)
    top, bottom = label.clear_rows or (font.top, font.top + font.height)
    if label.clear_rows is None:
        for glyph in (font.glyphs[c] for c in label.new_text if c != " "):
            first = font.top + font.height - len(glyph.rows)
            top, bottom = min(top, first), max(bottom, font.top + font.height)
    left, right = label.clear_cols or (0, strip.width)
    columns = [list(column) for column in strip.columns]
    ink: set[int] = set()
    if label.clear == "ink":
        ink.update(font.shades)
        for char in label.text or "":
            glyph = font.glyphs.get(char)
            if not glyph:
                continue
            first = font.top + font.height - len(glyph.rows)
            for gy, row in enumerate(glyph.rows):
                for cell in row:
                    if cell == ".":
                        continue
                    ink.add(font.shade_at(first + gy) if cell == "#" else int(cell, 16))
        ink.discard(strip.background)
    for x in range(max(0, left), min(strip.width, right)):
        for y in range(max(0, top), min(strip.height, bottom)):
            if y in label.keep_rows:
                continue
            value = patch[x][y]
            if ink and value == strip.background and columns[x][y] not in ink:
                continue
            columns[x][y] = value
    return Strip(tuple(tuple(column) for column in columns), strip.background)


def repaint(sheet: Sheet, label: SheetLabel) -> tuple[bytes, LabelReport]:
    """Return the edited sheet data (not compressed) plus a report."""
    block = sheet.block(label.tiles)
    if label.source_sha256 and _sha(block) != label.source_sha256:
        raise ValueError(f"{label.name}: strip pixels changed ({_sha(block)[:16]} != "
                         f"{label.source_sha256[:16]}); wrong ROM or already translated")
    strip = Strip.from_tiles(block, list(range(len(label.tiles))), cols=label.cols,
                             background=label.background)
    font = _font(label, strip)
    left, right = label.clear_cols or (0, strip.width)
    text_px = _ink_width(font, label.new_text)
    if font.start < left or font.start + text_px > right:
        raise ValueError(f"{label.name}: text runs from x={font.start} to "
                         f"x={font.start + text_px} but the clear range is "
                         f"{left}..{right} (end exclusive)")
    edited = paint(strip, font, label)
    new_block = edited.to_tiles(list(range(len(label.tiles))), cols=label.cols)
    raw = bytearray(sheet.raw)
    for index, tile in enumerate(label.tiles):
        raw[tile * TILE_BYTES:(tile + 1) * TILE_BYTES] = new_block[index * TILE_BYTES:(index + 1) * TILE_BYTES]
    needed = font.start + font.measure(label.new_text)
    report = LabelReport(label.name, label.sheet, len(label.tiles), strip.width, needed,
                         needed <= strip.width, sheet.stored, 0, sheet.capacity)
    return bytes(raw), report


def harvest(rom: bytes, labels: list[SheetLabel], letters: str) -> tuple[dict[str, dict], list[DonorReport]]:
    """Collect letterforms from measured strips as a job ``glyphs`` fragment.

    One sheet rarely holds every letter a German label needs: the PC atlas has
    ``CANCEL``, ``CLOSE`` and ``CLOSE BOX`` but no ``H`` or ``I``. Another strip
    of the same baked font supplies them. This function trusts a donor only when
    its own English text is reproduced pixel for pixel from the pixels it
    measured, and it refuses two donors that disagree about a letter's art, so
    a borrowed glyph is always a measurement and never a drawing. The widest
    advance wins: a trailing glyph can only be measured with the minimum gap,
    while a glyph that has a neighbour behind it measures the real spacing.
    """
    fragment: dict[str, dict] = {}
    sources: dict[str, str] = {}
    reports: list[DonorReport] = []
    for label in labels:
        if label.text is None:
            raise ValueError(f"{label.name}: a donor needs the visible English text")
        sheet_ = Sheet.open(rom, label.sheet, pointers=label.pointers, capacity=label.capacity)
        block = sheet_.block(label.tiles)
        if label.source_sha256 and _sha(block) != label.source_sha256:
            raise ValueError(f"{label.name}: strip pixels changed ({_sha(block)[:16]} != "
                             f"{label.source_sha256[:16]}); wrong ROM or already translated")
        strip = Strip.from_tiles(block, list(range(len(label.tiles))), cols=label.cols,
                                 background=label.background)
        font = _font(label, strip)
        band = label.rows or (font.top, font.top + font.height)
        if not reproduces(strip, font, label.text, band):
            raise ValueError(f"{label.name}: the harvested font does not reproduce "
                             f"{label.text!r} pixel for pixel; pass rows/positions")
        found: list[str] = []
        for char in letters:
            glyph = font.glyphs.get(char)
            if glyph is None:
                continue
            rows = list(glyph.rows)
            if char in fragment:
                if fragment[char]["rows"] != rows:
                    raise ValueError(f"{char!r} looks different in donors "
                                     f"{sources[char]!r} and {label.name!r}")
                rows = fragment[char]["rows"]
            fragment[char] = {"rows": rows,
                              "advance": max(glyph.advance, fragment[char]["advance"]
                                             if char in fragment else 0)}
            sources[char] = label.name
            found.append(char)
        reports.append(DonorReport(label.name, label.sheet, tuple(found), strip.width,
                                   font.measure(label.text), len(font.glyphs)))
    missing = [char for char in letters if char not in fragment]
    if missing:
        raise ValueError(f"no donor has {''.join(missing)!r}")
    return fragment, reports


def _words_for(rom: bytes, target: int) -> list[int]:
    """Every aligned word in the ROM that addresses ``target``."""
    word = (0x08000000 + target).to_bytes(4, "little")
    found: list[int] = []
    position = rom.find(word)
    while position != -1:
        if position % 4 == 0:
            found.append(position)
        position = rom.find(word, position + 1)
    return found


def _rewrite_pointers(rom: bytearray, old: int, new: int,
                      sites: tuple[int, ...], block: int) -> tuple[int, ...]:
    """Point the listed ``sites`` at ``new`` and refuse to leave strays.

    Only the job's pointers are rewritten: rewriting every aligned word equal
    to the old address also hits data that merely looks like a pointer (an
    unrelated table entry, a word inside a compressed payload). Any *other*
    aligned word that still addresses the old block after the rewrite means
    the job's pointer list is incomplete, so the sheet would be moved while a
    reader kept the old bytes - that fails by name instead of being patched.
    Words inside the freshly written block are the block's own data.
    """
    old_word = (0x08000000 + old).to_bytes(4, "little")
    new_word = (0x08000000 + new).to_bytes(4, "little")
    for site in sites:
        if rom[site:site + 4] != old_word:
            raise ValueError(f"pointer at {site:#x} is "
                             f"{int.from_bytes(rom[site:site + 4], 'little'):#010x}, "
                             f"expected {0x08000000 + old:#010x}")
        rom[site:site + 4] = new_word
    strays = [site for site in _words_for(rom, old) if not new <= site < new + block]
    if strays:
        raise ValueError(f"sheet {old:#x}: relocation target {new:#x} would leave "
                         f"{len(strays)} unlisted aligned word(s) on the old block: "
                         f"{', '.join(f'{site:#x}' for site in strays)}")
    return tuple(sites)


def apply(rom: bytes, labels: list[SheetLabel]) -> tuple[bytes, list[LabelReport]]:
    """Repaint every label; all-or-nothing on compression and fit.

    All labels of one sheet are painted before that sheet is compressed, so a
    sheet is encoded and placed exactly once. Deciding per label would shrink
    the sheet's usable room after an in-place write and relocate a sheet whose
    final stream still fits its original slot.

    A sheet that no longer compresses into its old space is moved only when
    every job on it sets ``relocate``: the block goes into verified free ``FF``
    space and every aligned pointer that addressed the old offset is
    rewritten. The old block is left untouched, so a stale reader cannot crash
    on a hole.
    """
    patched = bytearray(rom)
    groups: dict[int, list[int]] = {}
    for index, label in enumerate(labels):
        groups.setdefault(label.sheet, []).append(index)
    rows: list[LabelReport | None] = [None] * len(labels)
    for offset, indices in groups.items():
        group = [labels[i] for i in indices]
        pointers = tuple(dict.fromkeys(p for label in group for p in label.pointers))
        capacities = {label.capacity for label in group} - {None}
        if len(capacities) > 1:
            raise ValueError(f"sheet {offset:#x}: jobs disagree about capacity {sorted(capacities)}")
        capacity = capacities.pop() if capacities else None
        sheet = Sheet.open(bytes(patched), offset, pointers=pointers, capacity=capacity)
        current = sheet
        painted: list[tuple[int, LabelReport]] = []
        for index, label in zip(indices, group, strict=True):
            raw, report = repaint(current, label)
            current = Sheet(offset, raw, sheet.stored, sheet.capacity)
            painted.append((index, report))
        packed = compress_lz77(current.raw, vram_safe=True)
        placed = offset
        if len(packed) > sheet.room:
            missing = [label.name for label in group if not label.relocate]
            if missing:
                raise ValueError(f"{', '.join(missing)}: compressed sheet grows from "
                                 f"{sheet.stored} to {len(packed)} bytes and only "
                                 f"{sheet.room} are usable here; set relocate")
            if not pointers:
                raise ValueError(f"{', '.join(label.name for label in group)}: relocation "
                                 f"needs the sheet's pointers in the job")
            allocator = PoolAllocator(patched, min_run=len(packed) + 64,
                                      reserved_ranges=graphic_lock_ranges(patched))
            try:
                placed = allocator.alloc(len(packed) + 32, align=4) + 16
            except MemoryError as exc:
                raise ValueError(
                    f"{', '.join(label.name for label in group)}: no free block "
                    f"fits the grown sheet ({len(packed)} bytes): {exc}") from exc
            if placed + len(packed) > len(patched):
                raise ValueError(f"sheet {offset:#x}: relocation target {placed:#x} "
                                 f"is outside the ROM")
            patched[placed:placed + len(packed)] = packed
            rewritten = _rewrite_pointers(patched, offset, placed, pointers, len(packed))
        else:
            patched[offset:offset + len(packed)] = packed
            rewritten = ()
        for index, report in painted:
            if not report.fits:
                raise ValueError(f"{labels[index].name}: text needs {report.needed_px}px, "
                                 f"strip is {report.width_px}px")
            rows[index] = LabelReport(report.name, offset, report.tiles, report.width_px,
                                      report.needed_px, report.fits, report.stored_before,
                                      len(packed), report.capacity,
                                      placed if placed != offset else None,
                                      rewritten)
    return bytes(patched), [row for row in rows if row is not None]


def load_jobs_from_dict(data: dict, name: str = "jobs") -> tuple[dict, list[SheetLabel]]:
    """Read a manifest; ``font`` and ``glyphs`` at the top level are defaults.

    A plaque sheet repeats one letterform set across many labels, and writing
    the same glyph table into every job is how the tables drift apart. Job
    fields win over the manifest defaults.
    """
    defaults = {key: data[key] for key in ("font", "glyphs") if key in data}
    labels = []
    for index, row in enumerate(data.get("jobs", [])):
        merged = dict(defaults)
        merged.update(row)
        labels.append(SheetLabel.from_dict(merged, f"{name}: job {index + 1}"))
    if not labels:
        raise ValueError(f"{name}: no jobs")
    return data, labels


def load_jobs(path: str | Path) -> tuple[dict, list[SheetLabel]]:
    source = Path(path)
    return load_jobs_from_dict(json.loads(source.read_text(encoding="utf-8")), source.name)
