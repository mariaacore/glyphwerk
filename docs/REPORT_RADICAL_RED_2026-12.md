# Radical Red in German: an honest progress report

*2026-12-07 — status of a full German localization of a 32 MB FireRed hack,
and what the work did to Glyphwerk.*

This report exists because "it works" is easy to say and hard to check. It
separates what is finished from what is not, gives the numbers behind every
claim, and states where Glyphwerk helped, where it did not, and what the hack
taught the toolchain.

## The short version

- **Text:** 12,740 of 12,740 entries translated into German — **100 % drafted,
  0 % human-reviewed**.
- **Build:** deterministic, 0 problems, 0 gate hits, 11.5 s for 32 MB, two
  builds give the same SHA-256.
- **Graphics:** 2 text graphics translated and proven on screen, out of at
  least 13 known candidates; tilesets and sprite fonts are not assessed yet.
- **Overall:** roughly **45–50 %** of a release-quality German version, with
  the remaining half almost entirely human review, graphics and native QA.
  See [How far is it?](#how-far-is-it) for the weighting.

## What was actually done

### Text

| Metric | Value |
| --- | --- |
| Catalog entries | 12,740 |
| Transcribed characters | 847,585 (≈ 106,225 words) |
| Entries translated | 12,740 (100 %) |
| Entries reviewed by a human | 0 |
| `l10n check` errors | 0 |
| Entries that must be relocated (grow beyond their slot) | 8,195 |
| Pointer sites retargeted by the builder | 12,073 |
| Relocated bytes | 615,890 of 1,375,712 free |
| Skipped pointer sites (unsafe: graphics block, table base, header) | 3 |

Translation was done in 220 reviewed batches with a pinned PokeAPI glossary
for official Nintendo terms. Every entry still carries `review: "ai"` and the
batch that produced it; nothing pretends to be reviewed.

German is **10.6 % longer** than the English source on average (median +7.6 %).
That is the whole problem in one number: **64 % of the entries no longer fit
their original byte slot**, so two thirds of the translation depends on the
relocator and on retargeting pointers correctly.

### The build

`glyphwerk l10n build` turns the checked catalog into a ROM:

- in-place whenever the encoded target fits the string's **own** source
  footprint (3,794 entries, 4,195 copies),
- otherwise one shared relocated stream per entry, with only verified pointer
  sites retargeted (8,195 entries, 8,716 copies),
- binary gates (`gfx_pointers`, `rom_header`) both at zero,
- byte-for-byte read-back of every changed entry,
- deterministic output: two runs → `bb179ae7…713a`.

The text-only build is `pokemonradicalred_v41_de.gba`; the two graphic edits are
applied on top of it to `pokemonradicalred_v41_de_gfx4.gba`
(`01bf402b…ccdd`). Both edited sheets are byte-identical to the previous
graphic build, so the graphic work is unchanged and only text moved.

### Graphics

Text is not the whole game. The trainer card title and the title-screen text
are bitmaps, not strings. Both are now German and proven on a native screen:

| Graphic | Before | After | Proof |
| --- | --- | --- | --- |
| Trainer card title | `TRAINER CARD` | `TRAINERPASS` | framebuffer + decoded layer OCR, from a state taken before the screen |
| Title screen | `PRESS START` | `DRÜCKE START` | framebuffer + layer OCR + local vision check |

Both edits stay **in place** (the regenerated streams are smaller than the
originals) and a pixel diff shows the change is confined to the text strip.
The method that made this safe is documented below.

Two findings from the second pass are worth stating because they change how
this should be reproduced:

- **A savestate keeps VRAM.** A state captured *while the card is open* shows
  the old English tiles even with the edited ROM loaded, so it cannot prove a
  graphic edit. The proof above opens the card by scripted key presses from a
  start-menu state; only then is the sheet decompressed from the ROM again.
- **The card caption is proportional, not an 8-pixel grid.** Its advances are
  10, 8, 8, 7, 8, 7 pixels. The hand-built edit looks right because it rewrites
  the whole band, but a faithful reproducer has to keep per-glyph advances.
  That is now a reusable module (`glyphwerk.gfx.stripfont`, PR #83) which
  re-renders the original English band byte-identically.

### Native checks

Headless mGBA with savestates; every screenshot is read by local Apple Vision
OCR, never by a remote vision model:

- full intro, start menu, options, bag, help page, trainer card front — all in
  German. The second card variant (the `BADGES` page) is selected
  conditionally from the same routine; its unlock state was not reproduced, so
  it is **not** claimed here.
- German diacritics (`ä ö ü ß é`) render correctly in the game font — proven by
  the intro text, not assumed;
- the standard message box fits **208 px** per line; a 241 px line was cut
  mid-word on the native build, which is how that number was found;
- a page with three lines does **not** scroll: the third line is invisible.

### Distribution: translation as a patch, not a ROM

The German build is distributed as a **BPS patch** plus a small
`index.json`. A real 32 MB pair produced an **895,839-byte patch (2.67 % of
the ROM)**; encoding takes under a second and the decoder reproduces the
patched ROM byte for byte.

`glyphwerk release create` writes the patch, decodes it again before writing,
and merges a deterministic release entry (source size, source CRC32, patch
CRC32, target CRC32, SHA-1/SHA-256, base label). `web/patcher.html` applies it
locally in the browser: the base ROM is read with the File API and never
uploaded; wrong base files and damaged patches are rejected before anything is
written. This is the channel a community release page can use without hosting
a ROM.

### Automated text coverage: what the bot can and cannot prove

The bot instruments record every terminated PCS string that passes through
RAM. On 99 early-game savestates (intro, naming, menus, options, bag, help,
trainer card) with an A-button autoplay the scanner saw **930 distinct strings**;
the strict matcher credited **29 catalog entries (0.23 %)** because those states only contain the
first minutes of the game. The number is deliberately strict:

- a page counts only as a whole line, never as a fragment inside a longer word;
- short labels (“Ja”, “Nein”) must be the whole line;
- placeholders such as `[#FD01]` are wildcards because the runtime substitutes
  them before drawing;
- menu labels drawn as tile graphics never appear in a text trace and are not
  credited.

That makes 0.23 % an honest **infrastructure** result, not a translation
metric: the pipeline can observe what the game actually displayed and can name
the strings it did not find in the catalog. Reaching a meaningful coverage
percentage needs a scripted playthrough, not a bigger scanner.

## What Glyphwerk did — and what it did not

**Did:** extract pointer-referenced text, build and pin a glossary, run
translation batches, audit every line against measured pixel budgets, reflow
pages without changing words or control codes, model planned relocations,
write the ROM with guards, and produce a deterministic report.

**Did not:** choose the German wording on its own authority, review its own
output, translate a single graphics asset without a human-built tile map, or
prove the game is playable end to end.

This distinction matters. Glyphwerk is a toolchain, not an oracle: it makes the
mechanical parts cheap and makes its own mistakes visible.

## What Radical Red contributed back to Glyphwerk

Every gap this 32 MB hack exposed became a merged change. These are the
upstream PRs that exist **because** of this project:

| PR | What the hack forced |
| --- | --- |
| #63 | Onboarding a ROM into a planning profile without guessing addresses |
| #64 | `wram_bpre` in the mGBA harness (bot hooks) |
| #66 | Conservative pointer-text extraction with strict PCS validation |
| #68, #69 | Glossary prefill; hyphens and spaces as the same separator |
| #70 | Planned relocation (`placement: relocate`) in the catalog |
| #71 | Coverage per text category |
| #72 | Window reserves and worst-case placeholder sizes |
| #73 | SHA-pinned PokeAPI snapshot |
| #75 | 1.0.0 packaging |
| #77 | `l10n width`: audit every entry, even without window fields |
| #78 | Onboarding a 32 MB hack as a public planning profile |
| #79 | Case study with the first natively verified graphic edit |
| #80 | This honest progress report |
| #81 | Verified BPS releases and a dependency-free browser patcher |
| #82 | Runtime trace parser + `glyphwerk bot coverage` |
| #76 | `l10n build`: catalog + manifest → ROM, in-place first (open and green at the time of writing; it reproduces this project's build byte for byte) |

Three failure classes were discovered here and are now guarded:

1. **`max_bytes` is not a write budget.** For merged duplicate strings it can
   come from a larger copy and reach into the next string. Only the encoded
   source length is safe.
2. **OCR is not proof.** Apple Vision reads noise as words; a graphics candidate
   needs a tile match against a real VRAM dump and a native screen.
3. **"Index ≠ 0" is not ink.** Title and menu art paint their backdrop with a
   non-zero palette index, so a naive layer probe declares every layer equal.
   Comparing real palette colours gives IoU 1.000 for the right layer.

### Does translation "train" Glyphwerk?

Not in the machine-learning sense — there is no model that improves by itself.
What improves is the **corpus of measured behaviour**: 208 px boxes, three-line
pages that do not scroll, umlaut coverage, relocation budgets, palette-correct
layer probes. Each one is now a number or a test that the next hack inherits.
The honest formulation: Radical Red did not train Glyphwerk; it *audited* it,
and the audit was turned into code and tests (327 tests with the graphics
reuse, more with the bot and release branches; `ruff` clean).

## The window was narrower than the audit assumed

Every width check so far used 208 px, the measured standard message box. That is
correct for dialogue and wrong for everything else, and there was no second
number to use: the bag, the move summary and the help screens had never been
measured natively.

The English source turns out to be a usable ruler. Nintendo's own line breaks
show what each window can hold, so the longest English line of a category is a
*lower bound* on its width. Taking the 99.5th percentile of English line widths
(rounded up to 8 px, capped at 232 px because a 240 px screen cannot show more)
gives:

| Category | Window (from source) | German entries wider than that |
| --- | --- | --- |
| move descriptions | 136 px | 817 of 879 |
| dialogue | 232 px | 423 of 5,838 |
| ui / help | 224 px | 198 of 2,663 |
| battle | 224 px | 26 of 687 |
| trainer dialogue | 200 px | 44 of 661 |
| item descriptions | 216 px | 71 of 719 |
| ability descriptions | 200 px | 18 of 293 |
| location names | 120 px | 3 of 128 |

The move-description box is the headline: it is only ~136 px wide, not 208.
The 673 entries the previous audit called "over 208 px" have been clipped far
more badly than that, and 817 of 879 German move descriptions do not fit. This
is not something a reflow can fix — German needs roughly 20 characters per line
there, so those texts have to be rewritten tersely, which is real translation
work rather than line breaking.

Everything the source cannot settle (the exact pixel width of each window, and
which entries are drawn in a second, wider window) still needs native
measurement. The point of the table is that it is now possible to aim a pass at
the right number instead of at a guess, and that the remaining work is bigger
than the old audit suggested.

## What the model review found

Five models on OVHcloud AI Endpoints read slices of the catalog (dialogue, UI,
battle, descriptions, names). Their output was not trusted: each finding was
re-checked against the English source, and only meaning errors were kept.
Rewordings that were merely different were dropped, and suggestions that
replaced German UI names with English ones were rejected.

Seven corrections survived (batch 220), all of them in descriptions where a
literal translation shifted the mechanics:

- Shell Bell heals when the holder *deals* damage, not when it is hit;
- Amulet Coin doubles the `Preisgeld`, not `Kampfgeld` (official term);
- multi-strike items raise the number of hits, not the accuracy;
- Quick Claw is a chance to move first, not a guarantee;
- Gear Up sets the gears in motion and strengthens Plus/Minus allies;
- Dragon Fang boosts `Drachen`-type moves;
- the TM/VM help used `beigebracht bekommen`, which is not German.

The other 150+ findings were noise or taste. That ratio is the honest result of
asking models to review a machine translation: useful as a filter, useless as a
reviewer.

## How far is it?

Weights are a judgement call, stated openly so they can be argued with.

| Area | Done | Weight | Contribution |
| --- | --- | --- | --- |
| Text drafted | 12,740 / 12,740 | 30 % | 30 |
| Text human-reviewed | 0 / 12,740 | 20 % | 0 |
| Line width / reflow | every dialogue page that fits the standard box is now ≤ 208 px; ~1,600 entries in other windows still clip, mostly move descriptions (see below) | 10 % | 6.5 |
| Graphics | 2 of ≥13 known; tilesets/sprite fonts unassessed | 15 % | ~2 |
| Native QA / playthrough | intro, menus, card, bag, help — a small slice of the game | 20 % | ~2 |
| Packaging (patch, release notes, hardware test) | deterministic build, BPS patch verified, index written; no hardware test | 5 % | 4 |
| **Total** | | | **≈ 45 %** |

Read it two ways:

- **Machine-doable work: ~94 % done.** Extraction, translation, build, audit,
  reflow and the two proven graphics are finished and reproducible.
- **Release-quality German version: ~45 % done.** The missing half is human
  review (the largest single block), graphics beyond the two proven ones, and
  playing the game.

The 12,740 translations being `review: "ai"` is not a formality: no German
player should see this build before a person has read it.

## Time: what was really saved

- 106,225 words at a professional 2,000 words/day ≈ **53 translator-days** of
  drafting.
- The draft, the build and the audit took **~2 days** of orchestration.
- Reviewing 106,225 words at 4,000 words/day ≈ **27 reviewer-days** — cheaper
  than drafting, but still weeks of work.
- 12,074 pointer retargetings and 8,196 relocations are not work a human should
  do by hand at all; at 30 s per site that alone would be ~100 hours of
  error-prone hex editing.

So the honest claim is not "months saved". It is: *the drafting and the
mechanical rewriting are done; the review is not, and it is the part that
decides whether the result is good.*

## Reproduce it

The commands are public; the game, the catalog and the manifest stay private.

```bash
# 1. Build the private catalog + pointer manifest from your own ROM
glyphwerk extract --rom game.gba --out catalog.json --manifest pointers.json

# 2. Translate (PO/XLIFF round trip or an AI draft you review)
glyphwerk l10n export --catalog catalog.json --out de.po
glyphwerk l10n check  --catalog catalog.json --profile profile.json

# 3. Audit widths against the measured box
glyphwerk l10n width --catalog catalog.json --profile profile.json \
    --window msgbox_standard --exclude-category rom_text --out width.json

# 4. Build and verify
glyphwerk l10n build --catalog catalog.json --rom game.gba \
    --manifest pointers.json --out game.de.gba --report build.json
```

## Method and disclosure

- Text drafted by an AI agent in reviewed batches; every entry marked
  `review: "ai"` with its batch.
- Screenshots read by local Apple Vision OCR only.
- Graphics edits verified against a frame-pair of screenshot and VRAM dump and
  by a local vision check.
- No ROM, save, patch or extracted game text is part of this repository.
