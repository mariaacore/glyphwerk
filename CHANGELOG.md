# Changelog

## Unreleased

### `l10n width`: pages taller than the window
- `width_audit` now also counts the lines of every page against the window's `max_lines` (or a `--max-lines` override). A fixed page (`\n`) does not scroll, so a third line is clipped; a page with `\l` scrolls on purpose and stays silent. Only growth over the source page is reported, so pre-existing English pages with more lines do not fail the audit. The report adds `overfull_page_entries` and `overfull_pages`.

### Studio: the local workshop (#114)
- `glyphwerk studio import | open | export | receive`: one atlas per hack project, edited in the browser on `127.0.0.1`. Texts and pointer sites are imported straight from the ROM, which is registered by hash only. See [docs/STUDIO.md](docs/STUDIO.md).
- Every save records its author, the target it was made against and whether it replaced an AI draft. A save against a stale base, and every row of an incoming exchange package, becomes an open suggestion that the owner takes over or rejects.
- The owner shares texts explicitly. `export exchange` writes only those, in the `glyphwerk-exchange` v1 format of the online workshop.
- `export ops` builds the selected texts with `l10n build` and its gates and returns a SHA-pinned operation file, checked by applying it again. `export style-pairs` writes human corrections of AI drafts for a style learner.
- `glyphwerk.rom.operations.operations_from_diff`: an operation file from two ROMs of the same size; nearby changes are merged into one operation.

### `l10n build` pool gates (#87)
- A full free-space pool no longer crashes the build with `MemoryError`. Each entry that does not fit becomes a problem, is listed in `no_space_entries`, and the build goes on, so one run shows every entry that needs space. No ROM is written; the report is.
- New gate `glyphwerk.gates.pool_targets`: every retargeted pointer must land inside a declared pool and on bytes that were free (`0xFF`) in the base ROM. `l10n build` runs it on its own relocations (`gates.pool_targets`); other build tools can pass their changed sites and pools. Reviewed exceptions must still match.

### `l10n build` pointer gates (#86, #88, #42)
- Interior references: before writing, the build lists every ROM word that points *into* a changed string (in-place copies and copies left behind by a relocation). Each one is a problem unless `--pointer-review` classifies it as incidental `data`; real readers and stale reviews keep blocking (#86).
- Skipped pointer sites are listed per entry with their reason (`header`, `table_base`, `gfx`, `stale`). Skipped sites that the game still reads are reported as `missing_relocations`; `--strict-relocations` turns them into problems for release builds (#88).
- `docs/GUARDED_RELEASE.md` shows one script operand and one incidental data pattern with the same target, and a test proves that only the reviewed data case passes (#42).

## 1.0.0 (2026-12-08)

The localization release. Glyphwerk is now a full pipeline for translation teams: standard exchange formats, official terms, AI drafts with your own API key or a local model, human review with consensus, coverage per kind of text, progress you can see, and graphics without hex work. Everything is checked against the game's font, windows and byte budget. No breaking changes for existing profiles, operations files or gates.

### Translators work in the tools they know (#43, #44)
- `glyphwerk l10n export` / `import`: gettext PO and XLIFF 2.0 for Weblate, Crowdin, Lokalise, Phrase, memoQ, Trados and Poedit.
- The import refuses entries whose source changed, unknown ids and unconfirmed (fuzzy/initial) translations. Unsafe XML (DOCTYPE, entities, inline markup) is rejected.
- `glyphwerk l10n check` checks every string: font encodability, control-code parity, width and lines per page, byte budget. With `--format github` the findings appear as PR annotations.
- `placement: "relocate"` marks a string the project has decided to move; an over-budget string then gives a `relocation` warning instead of a `byte-budget` error (#70, Maria).

### Audit line widths (#77)
- `glyphwerk l10n width` measures every translated entry against a window, even when the catalog has no `window` fields: a default window, per-entry overrides, a pixel-limit override, category exclusions, per-category counts and the widest entries.
- `--strict` fails CI on overflow. Line counts are not audited, because scrolling texts may use more lines than the box shows at once.
- Native calibration: the standard message box fits 208 px per line; a 241 px German line was clipped mid-word on hardware-accurate mGBA. Full-screen help text is audited separately at 232 px.

### Official terms (#46, #48, #68, #69, #73)
- `glyphwerk l10n glossary` builds a term base from the PokeAPI CSV export (species, moves, items, abilities, types, natures).
- The glossary records the SHA-256 of every CSV file it read. `--write-pin` / `--pin` pin the PokeAPI snapshot, so a later build refuses changed, missing or extra files (#73).
- `l10n check --glossary` enforces the term base, optionally per category. Spaces and hyphens count as the same separator, so a longer name masks the shorter one inside it (#69, Maria).
- `glyphwerk l10n fill` prefills entries whose whole source is one unambiguous term and marks them as AI drafts (#68, Maria).
- `display` forms for fixed slots, such as a full name plus the short form that fits; a display that is not a real abbreviation gives a warning.
- `glyphwerk dex-official` fills Pokédex entries with the official PokeAPI flavor texts that fit the Pokédex window: the version of the source text first, then other versions, repairs listed per entry, never a silent shortening, and a `--check` gate. Offline from the CSV export by default, online with a cache on request ([docs](docs/POKEDEX_OFFICIAL.md)).
- Dev container for a zero-setup start.

### Build the checked catalog (#76)
- `glyphwerk l10n build` writes a catalog into a base ROM from the pointer-site manifest: in-place inside each string's own source footprint, one shared relocated stream per grown entry, retargeting only safe pointer sites, byte-exact readback and the binary gates.
- Manifest budgets such as `max_bytes` are never trusted for writes; the encoded source length decides the footprint. Header, table-base and LZ77-graphic sites are skipped, and a grown entry with no safe site fails the build.
- `--dry-run` verifies, reports and hashes without writing a ROM. The JSON report is deterministic.

### Release patches without an external tool (#81)
- `glyphwerk release create | verify | info` builds `<id>-<version>.bps` with a pure-Python BPS writer, decodes the patch again before writing it, and merges a deterministic `index.json`.
- The reader checks source size and the source, patch and target CRC32.
- `web/patcher.html` applies a patch in the browser, locally, with no upload. A Node self-test checks it against the Python writer.
- `glyphwerk bps create | apply` uses the same pure-Python code; with `--flips-bin` it calls an installed Floating IPS instead. No GPLv3 binary is bundled.

### Runtime text coverage from traces (#82)
- `glyphwerk bot coverage --catalog … --trace …` reads both trace layouts of the mGBA instruments and matches visible lines against a catalog.
- Matching is strict: whole lines only, short labels must fill a line, and placeholders such as `[#FD01]` are wildcards.
- The report gives totals per category, covered and missing ids, and strings that were seen but are not in the catalog, as leads for extraction gaps or tile graphics.

### Coverage per kind of text (#71)
- `glyphwerk l10n coverage --by-category` checks a catalog against a list of 58 Gen-3 text categories (name tables, descriptions, dialogue, menus) and reports each one as missing, incomplete or complete.
- Expected counts come from `{"category": n}` or from a reference catalog, so a half-extracted table shows up as incomplete. Output as JSON or a Markdown table; `--strict` for CI.

### Windows and placeholders (#72)
- Profiles can keep a reserve per window (`reserve_px`) and give each window its own placeholder sizes (`placeholders`): a length limit times the widest glyph, a measured maximum, prefixes and extra room. The width check then measures every line with the longest possible names.

### Text extraction and new games (#63, #66)
- `glyphwerk extract` turns pointer-referenced text into a private catalog plus a pointer-site manifest, with strict validation and deduplication. The output stays in your private project (#66, Maria).
- A script-referenced field prompt directly behind a bytecode operand is extracted as its own message when it starts like a sentence and no longer accepted string covers it. `0x02` is both an operand and the letter `Á`, so the old boundary check dropped such text.
- `glyphwerk onboard` drafts a planning profile for a ROM hack from structural facts. The report holds only counts, sizes and the input SHA-256; planning profiles cannot patch a ROM (#63, Maria).

### Languages (#45, #62)
- GBA game and language planning profiles: CFRU and Gen-3 bases (#45).
- Language profiles for English, German, French, Italian and Spanish; `glyphwerk language list | check | plan` checks a text or a catalog against a target alphabet. Russian and Simplified Chinese stay planning profiles; `language plan` drafts a one-byte remap from free slots without recycling Latin glyphs (#62, Maria).

### AI drafts with your own API key or a local model (#47, #53, #57, #65)
- `glyphwerk ai suggest` drafts untranslated entries through an API with your own key (Anthropic, any OpenAI-compatible endpoint) or through a local model. The key is read from an environment variable and never stored.
- Local models: Ollama, a llama.cpp server or a GGUF file loaded in-process, pinned with SHA-256. Local endpoints must be loopback unless `allow_remote` is set (#65).
- Every draft passes the game checks. Failing drafts get one retry with the findings. Accepted drafts stay marked `review: ai` until a person confirms them.
- Routing over several providers, accounts and instances: provider chains, own call caps, failover, a circuit breaker, parallel batches, and quota stops from a usage file per account. `routing.strategy: "quota"` sends each batch to the account furthest from its stop threshold.
- `--style` puts the review team's house style into the prompt.
- Agent skills for Claude Code (`skills/*/SKILL.md`) and `skills/AGENTS.md` for Codex and other agents: translate a batch, fix check findings, build the glossary, prepare review.

### Review and progress (#55, #56)
- `glyphwerk l10n review` is a local browser workshop on 127.0.0.1:
  - cards with live checks, comments and approvals by name;
  - `--consensus 2` for two-person sign-off; entries with errors cannot be approved;
  - team style rules (sentence length, phrases to avoid, preferred words). The German example rules were measured from 309 reviewer edits.
- `glyphwerk l10n stats` reports coverage per group, AI drafts waiting, errors per rule, contributions per person, achievements and next steps. Output as JSON, a static HTML page and a shields.io badge; `--previous` shows the change since an earlier run.

### Graphics without hex work (#58, #60)
- `glyphwerk gfx describe | export | import | label` with an asset manifest (offset, LZ77, 4/8bpp, palette, capacity, source hash, pointers).
- Indexed PNG round trip. Import writes byte-guarded operations and refuses size, palette, index-range, hash and space violations. Unchanged pixels never rewrite stored bytes.
- `gfx label` sets a caption with the game font and width table.
- `runtime_indices`: import refuses pixels on palette indices the game recolours at runtime, such as lit windows at night (#60).
- `gfx import --relocate-to`: a grown LZ77 block moves to free space with a 16-byte margin, listed pointers are rewritten, the old block stays untouched (#60).
- `gfx inventory` counts every LZ77 graphic the ROM really references and, with `--window MIN:MAX`, the share a renderer or OCR pass never looked at - so "no text graphics left" is a number instead of an assumption.
- `gfx sheet-label` repaints words that are pixels inside a compressed sheet: the font is measured from the visible English, `glyphs` supply letterforms German needs, `source_sha256` pins the strip and `relocate` moves a grown sheet with its pointers.
- `gfx harvest-glyphs` collects those missing letterforms from another measured strip and writes a `glyphs` fragment a job can paste: a donor only counts when its own text is reproduced pixel for pixel, two donors may not disagree about a letter's art, and the widest advance wins because a trailing glyph can only be measured with the minimum gap.
- `gfx sheet-label` now batches a sheet: every job on it is painted before the sheet is compressed and placed once, so a label that shrinks the stream no longer makes a later label look too big for a sheet that still fits. `align: "center"` centres a word in a fixed plaque, `clear: "ink"` repaints only the old letterforms so a frame and the scenery inside it survive, and top-level `font`/`glyphs` are shared defaults for many labels on one sheet.
- `clear_rows`/`clear_cols` are documented and enforced as `[start, end)`: centring uses the same exclusive end as painting, so a centred word is no longer one pixel off and a word wider than its clear range is refused instead of silently cut. `proportional: true` exposes the proportional-line fitter (mixed letter and word gaps, `insets` for cells that start left of their ink) as a job field; `monospace` and `proportional` are mutually exclusive, and a `capacity` written as hex no longer crashes the sheet reader. A relocation that finds no free block reports the sheet names instead of a bare `MemoryError`.

### Safety, bot and project
- Guarded in-place ROM operations with interior-reference checks, plus native print evidence (#37).
- `glyphwerk bot header` builds the mGBA harness header from a profile; `wram_bpre` values now reach the Lua script (#64, Maria).
- Issue forms for language requests, game and ROM-hack profiles and starter tasks (#39).
- CI checks relative Markdown links (#54, thanks @NginxL).
- Tests: CLI smoke tests, Western romance letters, LZ77 and 4bpp edge cases (#32, #33, #34, thanks @zzheng0823-lgtm); a one-line error for invalid hex in `glyphwerk decode` (#36, thanks @Iamgs05); LZ77, byte scanning, repository scan, BPS wrapper and table errors (#61, Maria).
- A planning profile for a 32 MB FireRed hack. Its header still says BPRE, but no address is carried over until it is measured against a pinned build, so `require_verified_rom()` rejects the profile (#78, Maria).
- A case study of that hack: what the toolchain gained, the first natively verified text-graphic edits, and an honest progress report with the weights behind the estimate. Counts only, no ROM, save, patch or game text (#78, #79, #80, Maria).

### Known issues
Found while checking this release; each is tracked as an issue and is due before or right after the tag.
- **BPS (#81):** the number encoding and the SourceCopy/TargetCopy offsets do not follow the BPS format yet. Patches from `glyphwerk release` round-trip in Glyphwerk and in the web patcher, but Floating IPS and other BPS patchers reject them, and Glyphwerk cannot read their patches. Until this is fixed, build public patches with `glyphwerk bps create --flips-bin …`.
- **`l10n build` (#76):**
  - An in-place write does not yet check pointers that reach into the middle of a string.
  - A full free-space pool raises an error instead of reporting the entry.
  - Pointer sites that are skipped on relocation appear only as a count in the report.

### Thanks
Maria (@mariaacore) wrote the tests of #61, the language profiles, text extraction, ROM-hack onboarding, the harness fix, planned relocation, the glossary improvements, the catalog build (#76), the release patches and web patcher (#81), runtime trace coverage (#82) and the case study (#78–#80) in this release. Thanks also to DMkiller, Leitplanke and Fabian (see the README).

**Full changelog:** v0.1.2...v1.0.0
