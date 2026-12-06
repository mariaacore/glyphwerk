# Case study: a 32 MB FireRed hack, translated with Glyphwerk

This is the engineering report for a full German translation of **Pokémon
Radical Red 4.1**, a 32 MB FireRed hack. It describes what Glyphwerk did, what
it had to learn, and what the numbers are. No ROM, save, patch or extracted
game text is published here; the case study is reproducible from a base ROM the
reader has to supply.

## Scope

| Metric | Value |
| --- | --- |
| Catalog entries | 12,740 |
| Source characters | 761,235 |
| Source words | ~140,115 |
| Translated entries | 12,740 (100 %) |
| Untranslated entries | 0 |
| Review status | every entry `review: "ai"` |

By category: dialogue 5,838, UI 2,663, move descriptions 879, item
descriptions 719, battle 687, trainer dialogue 661, ROM text 463, ability
descriptions 293, location names 128, move names 107, ability names 96,
character names 79, item names 54, species names 35, nature names 24, type
names 12.

Official Nintendo/PokéAPI German terminology is used throughout; a glossary
pins names such as species, moves, items, abilities, locations, badges and
characters. Placeholders and control codes keep their order and count, and the
catalog is checked mechanically, not by eye.

## What the build had to solve

A translation that "fits" is the hard part, because German is longer than
English and a GBA string lives at a fixed address inside a fixed byte budget.

- **In place only inside the string's own original length.** 3,793 entries
  (4,194 copies) fit and are written inside their own footprint.
- **Otherwise relocate once per entry.** 8,196 entries (8,717 copies) are moved
  into verified `0xFF` free space, and every pointer that referenced them is
  retargeted: 12,074 pointer sites.
- **Never trust `max_bytes` for merged duplicates.** A deduplicated string's
  reported size can come from a different copy, so the builder uses the
  original encoded length of the copy it is about to overwrite.
- **Guards.** A pointer site is retargeted only if it still holds the expected
  `0x08xxxxxx` word, is not a detected table-base literal, not inside a
  compressed graphics block, and not in the ROM header. All 13,744 pointer
  copies were verified byte-exact against the source string.
- **Determinism.** Two builds produce the same output hash.

Result: 616,118 bytes relocated, 759,594 bytes still free, 12,074 pointers
moved, 3 pointer sites deliberately skipped, 751 entries unchanged, 0 problems.

## What native testing changed

Widths were not guessed. A headless `libmgba` harness runs the ROM, applies
scripted key presses, writes frames and can save and load savestates; a local
Apple Vision OCR reads the frames on the Mac. No screenshot is sent to a text
model.

That produced three hard findings:

1. The standard message box draws from x=16 to x=223, so a line holds
   **208 px**. A 241 px line was clipped mid-word in the original build.
2. A third line written with plain `\n` does not scroll; it stays invisible, so
   a standard page must have at most two lines.
3. Full-screen help and the Pokédex use taller/wider windows (232 px, three
   lines), which is why they get a different budget instead of the 208 px rule.

The harness then walked the whole intro through savestates - gender, player
name, rival name, game start - and OCR-verified the start menu, the options
screen, the trainer card and the bag in gameplay. The trainer card also
produced the first confirmed **text graphic** (`TRAINER CARD`), which is a
picture, not a string: no byte sequence in the ROM matches it. That picture has
since been translated and verified on the emulator (see below).

## What Glyphwerk gained

The hack exposed gaps that a single game would not have:

- `l10n width` audits every entry of a catalog against per-window pixel budgets
  and groups the result by category, so reflow work can be planned.
- `l10n build` turns a checked catalog into a ROM with the in-place/relocate
  policy, pointer verification, table-base and graphics guards, and a
  machine-readable report.
- Reflow tooling rewraps pages without changing words or control codes, avoids
  orphan last lines, protects glossary terms across page boundaries, and skips
  windows whose geometry has not been measured yet instead of guessing.
- A graphics inventory plus an OCR pass over the 5,214 referenced LZ77 streams
  in the 256 B-32 KiB range (of 10,010 in total) found the twelve text
  graphics a German version must touch (trainer card,
  status labels, control hints, save warning, copyright line, logos). A tile
  matcher ranks which graphics are actually on a given screen, using a VRAM
  dump of the real screen. The first of those graphics has been redrawn:
  `TRAINER CARD` → `TRAINERPASS`, in place, verified by OCR on both the
  framebuffer and the decoded background layer.

### The first graphic edit

The trainer card title is baked into a 6,144-byte compressed 4 bpp sheet and
composed by the background tilemap from 24 tiles. The toolchain rebuilds the
96x16 strip, keeps the seven `TRAINER` glyphs, draws `PASS` in the sheet's own
7x9 chunky font (`P` and `S` synthesised, `A` copied) and writes back ten
tiles, each of which the map references exactly once. The new stream is eight
bytes smaller, so it stays in place and no pointer moves. A headless run opens
the card from a start-menu savestate; OCR reads `TRAINERPASS` on the
framebuffer and on the decoded background layer. The same recipe applies to
the other eleven text graphics.

Those pieces are not Radical-Red-specific; they are the reason the next
32 MB hack starts with a measured baseline instead of an empty page.

## Cost

Estimated human effort for the same text, assuming 2,000 words per day of
professional game translation: **~70 working days** of translation alone.
Adding in-game context checks, line-break reflow, byte-budget fixes and QA
against the native build, the realistic range is **90-120 person-days**.

Glyphwerk's machine side of that work - extraction, glossary prefill,
translation batches, width audit, reflow and the guarded build - runs in
minutes, and the whole result is reproducible from the catalog. The remaining
human work is exactly the part that should stay human: reading the German in
context and approving entries that are still marked `review: "ai"`.

## Honest limits

- Text is complete. One of the twelve confirmed text graphics is translated
  (`TRAINER CARD` → `TRAINERPASS`, natively verified); the other eleven still
  need the same treatment. A title sheet contains only a subset of the
  alphabet, so such labels need drawn glyphs, not just a string swap.
- Window geometry is measured for the standard box, full-screen help and the
  Pokédex. Battle and description windows still need a native measurement.
- Everything is AI-drafted and needs human review. The build proves that the
  text fits and renders; it does not prove that it reads well.
