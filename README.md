# Glyphwerk (GBA)

**Safety-first localization, version-porting, quality-gate, and deterministic QA-bot toolkit for Game Boy Advance (Gen-3 engine) ROM projects.**

> **Deutsch:** Siehe [README.de.md](README.de.md) für die vollständige deutsche Dokumentation.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

---

## Why Glyphwerk?

Translating large GBA Gen-3 projects (vanilla FireRed/LeafGreen or expanded CFRU-based builds) quickly runs into subtle binary hazards that simple text injectors miss:
- **Accidental pointer retargeting inside LZ77 graphics or map borders** causing silent tile corruption
- **Table-base literals mistaken for text pointers** (`ldr rB, =sTable` + `lsls`/`adds`), breaking entire struct arrays
- **`libc strcpy` stopping on `0x00` (Gen-3 space)** when a translation shifts where the first space appears
- **Unaligned XSE script pointers (`loadpointer`, `msgbox`, `bufferstring`, `trainerbattle`)** missed by 4-byte-aligned scanners
- **Pixel-width box overflows** in 208 px dialog boxes or 230 px Pokédex frames
- **Painful version ports** when upstream releases a new base ROM build

Glyphwerk packages the **codec, profile-driven relocator, version-porting matcher, binary safety gates, LZ77 tile tools, and deterministic mGBA QA-bot router** into one zero-dependency MIT-licensed Python toolkit.

## In production

Glyphwerk grew out of the German fan translation of Pokémon Unbound. It is the public, ROM-free version of the safety rules that project's own build applies: in-place-first relocation, table-base and graphics guards, the binary gates and the width linter. Both final releases of 8 December 2026 were built and checked that way:

- [v2.1.0](https://github.com/pokemon-unbound-de/pokemon-unbound-de/releases/tag/port-v2.1.0) for Unbound 2.1.1.1 (current Unbound version)
- [v1.1.0](https://github.com/pokemon-unbound-de/pokemon-unbound-de/releases/tag/v1.1.0) for Unbound 1.0.1

The translation ships patches only, never ROMs.

**Community:** [Glyphwerk International](https://discord.gg/f57UWx5xPc) is the Discord for more ROM hack translations in every language. Next project there: a German translation of Pokémon Radical Red.

**New here?** Issues labeled [`good first issue`](https://github.com/glyphwerk/glyphwerk/labels/good%20first%20issue) are small, need no ROM, and say which file to touch. See [CONTRIBUTING.md](CONTRIBUTING.md).

**Where it is going:** [ROADMAP.md](ROADMAP.md) lists the five building blocks for Glyphwerk 1.0: Atlas, hosted workshop, Studio, bot and decompiler tooling.

---

## Core Architecture

```
Translation JSON/CSV + Game Profile (profiles/*.json)
          │
          ▼
 ┌──────────────────────┐    ┌──────────────────────────┐
 │ glyphwerk.codec      │───▶│ glyphwerk.gates          │
 │ PCS codec + px width │    │ text_diff, terminology   │
 └──────────┬───────────┘    └──────────────────────────┘
            ▼
 ┌──────────────────────┐    ┌──────────────────────────┐
 │ glyphwerk.rom        │───▶│ glyphwerk.gates (binary) │
 │ in-place-first, pool │    │ gfx_pointers, strcpy,    │
 │ alloc, table_guard,  │    │ rom_header, secret_scan  │
 │ 4B + XSE ptrs, locks │    └──────────────────────────┘
 └──────────┬───────────┘
            ▼
 ┌──────────────────────┐    ┌──────────────────────────┐
 │ glyphwerk.porter     │    │ glyphwerk.bot            │
 │ anchor_match,        │    │ Flag-aware BFS router +  │
 │ dex_wrap, tables,    │    │ mGBA explorer.lua        │
 │ external flips BPS   │    └──────────────────────────┘
 └──────────────────────┘
```

## Quickstart (Zero Real ROMs Required)

```bash
pip install -e ".[dev]"

# Run the synthetic unit & integration tests (no real ROM needed)
pytest -v

# Run the self-contained 64-KB synthetic ROM build + safety-gate demo
python examples/minimal_synthetic_demo/run_demo.py

# Asset QA: catch a graphics bug that a normal build does not notice (docs/QA_DEMO.md)
python examples/asset_qa_demo/run_demo.py --out asset_qa_demo_out

# Screen preview: draw a synthetic 256x256 screen, decode it back and write a PNG
python examples/screen_preview_demo/run_demo.py --out screen_preview_demo_out

# Encode/decode Gen-3 PCS strings & measure pixel widths from the CLI
glyphwerk encode "Pokéball-Größe\nZeile 2"
glyphwerk width "Hallo Welt!\nDas passt sauber." --max-px 208
glyphwerk secret-scan .
```

## Key Features
- **Zero-Dependency Gen-3 PCS Codec (`glyphwerk.codec.pcs`)**: Full EN/DE/FR/IT/ES character map, `FC` argument-length awareness, `FD`/`F7`/`F8`/`F9` tokens, `\p` vs `\pk\mn` protection, `[#HHHH]` lossless raw-byte roundtrip.
- **Pixel-Accurate Width Linter & Balanced Wrapper (`glyphwerk.codec.width`, `glyphwerk.porter.dex_wrap`)**: Uses BPRE advance widths + worst-case buffer expansion (`FD xx`), plus optimal balanced N-line wrapping (e.g. `<= 230 px` for Pokédex boxes).
- **Language Profiles & One-Byte Remap Planning (`glyphwerk.language`, CLI `glyphwerk language`)**: Ships machine-checkable EN/DE/FR/IT/ES alphabets and probe strings, flags missing or unencodable glyphs and NFC drift in a catalog, and plans a Russian one-byte remap from free PCS slots without recycling Latin glyphs. Planning profiles stay visibly unusable until native font and window probes exist.
- **In-Place-First Relocator with Graphic & Table Guards (`glyphwerk.rom`)**: Protects preceding `0xFF` terminators (`+2 B`), locks all referenced GBA BIOS `0x10` LZ77 streams (`graphic_lock_ranges`), detects Thumb `ldr`+`lsls`/`adds` table-base literals (`table_guard`), tracks both 4B-aligned and unaligned XSE script pointers, and supports fail-closed pointer lock lists.
- **Conservative ROM text extraction (CLI `glyphwerk extract`)**: invert aligned and XSE pointers into a private catalog and pointer-site manifest, with strict PCS validation, control-code argument lengths, boundary checks, byte-share filtering and deduplication. The output stays in your project; Glyphwerk ships no game text. See [Text extraction](docs/TEXT_EXTRACTION.md).
- **Translator Exchange via gettext PO and XLIFF 2.0 (`glyphwerk.l10n`, CLI `glyphwerk l10n`)**: export a catalog to PO or XLIFF for Weblate, Crowdin, Lokalise, Phrase, memoQ, Trados or Poedit, import it back with source-drift protection, and check every string for encodability, control-code parity, window width and lines per page, and in-place byte budget, with GitHub annotations and coverage. `glyphwerk l10n width` audits every translated line against a native-calibrated window width, even when the catalog has no window fields, and lists the widest entries per category. `glyphwerk l10n fill` prefills exact, unambiguous terms from a PokeAPI-built glossary and marks them as AI drafts. `glyphwerk l10n build` then writes the catalog into the ROM: in-place inside each string's own source footprint, one shared relocated stream per grown entry, retargeting only safe pointer sites and verifying every byte. A local review workshop (`glyphwerk l10n review`) lets a team edit, comment and approve AI drafts with live checks, style rules and two-person consensus; `glyphwerk l10n stats` reports progress and achievements as JSON, an HTML page and a badge. See [Localization pipeline](docs/LOCALIZATION_PIPELINE.md).
- **Hard Binary Quality Gates (`glyphwerk.gates`)**:
  - `gfx_pointers`: zero retargeted pointer-like words inside LZ77 graphic blocks
  - `strcpy_safety`: Thumb `BL strcpy` literal-source scanner catching `0x00` space-length shifts
  - `rom_header`: zero modified pointers referencing `0x08000000..0x080001FF`
  - `text_diff` & `terminology`: control-code parity, `\ll` scroll typos, glued buffers, blocklist enforcement
  - `secret_scan`: prevents committing ROMs, saves, credentials, or local machine paths
- **External BPS Wrapper (`glyphwerk.porter.bps`)**: Calls user-installed `flips` externally without vendoring GPLv3 code.
- **Deterministic Bot Harness (`glyphwerk.bot`)**: Flag-aware BFS world router (`LiveFlags` + fail-closed verified script warps) + BPRE mGBA `explorer.lua`.

## FAQ

### Which languages and games?

**Games:** Glyphwerk is built for the Gen-3 GBA engine. It ships one complete profile, [`profiles/firered_bpre.json`](profiles/firered_bpre.json) (FireRed BPRE Rev 0), and a template for expanded 32 MB CFRU-style builds, [`profiles/cfru_template.json`](profiles/cfru_template.json), whose addresses you fill in for your own project, plus a [Radical Red 4.1 template](profiles/radicalred_v41_template.json) that shows how a 32 MB FireRed hack is onboarded without guessing a single address. Other Gen-3 games need their own profile; none has been tested yet. The mGBA bot script (`explorer.lua`) defaults to FireRed RAM addresses; other addresses can be generated from a profile with `glyphwerk bot header` (`BOT_WRAM`).

**What does not depend on the language:** pointer scanning (4-byte and unaligned XSE), free-space allocation, the binary gates (`gfx_pointers`, `rom_header`, the table guard) and version porting between base-ROM builds work on bytes and addresses, not on words.

**What depends on the language:** the character table and the glyph widths.
- The codec ([`glyphwerk/codec/pcs.py`](glyphwerk/codec/pcs.py)) has the Western Gen-3 character table built in (English, German, French, Italian, Spanish).
- Glyph widths come from [`glyphwerk/codec/font_widths_bpre.json`](glyphwerk/codec/font_widths_bpre.json) (FireRed's Western font). `FontWidths.load(path)` accepts another width file.
- The game profile ([schema](docs/GAME_PROFILE_SCHEMA.md)) records box sizes (`windows`) and worst-case buffer widths (`buffer_max_px`). The width linter takes the box limit as an argument (`max_line_px`, CLI `--max-px`).

**Japanese:** not supported today, and we have not tested a Japanese ROM. Japanese Gen-3 ROMs use their own character table and font. Support would need a Japanese character table, Japanese glyph widths, and a way to choose table and widths per profile (today the table is fixed in the codec).

**Contributions welcome:** if you want to add a profile for another game, region or language, please open an issue first and say which ROM (game code from the header at `0xAC`) it is for and where your offsets come from. Profiles contain offsets and sizes only: never attach ROMs, saves or dumped game text.

## Documentation
- [Architecture (EN)](docs/ARCHITECTURE.md) · [Architektur (DE)](docs/ARCHITECTURE.de.md)
- [Game Profile Schema](docs/GAME_PROFILE_SCHEMA.md)
- [Atlas: one database for the whole pipeline (schema v0, draft)](docs/ATLAS.md)
- [Studio: the local workshop on one atlas (v0, prototype)](docs/STUDIO.md)
- [Review workshop without installation: static page, private cards](docs/REVIEW_WORKSHOP.md)
- [Hosted workshop for many projects: work package, data model, tasks](docs/HOSTED_WORKSHOP.md)
- [Text extraction: pointer-referenced PCS strings](docs/TEXT_EXTRACTION.md)
- [Onboarding a ROM hack: draft planning profiles from structural counts](docs/ROM_HACK_ONBOARDING.md)
- [Localization pipeline: PO exchange and game checks](docs/LOCALIZATION_PIPELINE.md)
- [Agent skills for Claude Code, Codex and others](docs/AGENT_SKILLS.md)
- [Graphics: manifest, PNG round trip and labels in the game font](docs/GRAPHICS.md)
- [Baked strip fonts: measure a pixel label and re-render it](docs/STRIP_FONTS.md)
- [AI drafts with your own API key or a local model](docs/AI_PROVIDERS.md): Anthropic or any OpenAI-compatible API, or Ollama and llama.cpp; models per role, budget and quota stop, every draft checked
- [Case study: a 32 MB FireRed hack translated with Glyphwerk](docs/CASE_STUDY_RADICAL_RED.md)
- [Progress report: how far the Radical Red translation is, and what the hack taught Glyphwerk](docs/REPORT_RADICAL_RED_2026-12.md)
- [Guarded release and native print checks](docs/GUARDED_RELEASE.md)
- [Planning game and language profiles](docs/LANGUAGE_PROFILES.md)
- [Engineering Lessons Learned (DE/EN)](docs/ERKENNTNISSE.md)
- [Bot Harness Guide](docs/BOT_HARNESS.md) · [Web patcher: BPS releases in the browser](docs/WEB_PATCHER.md)
- [Multi-Agent Review Workflow](docs/MULTI_AGENT_WORKFLOW.md)
- [Legal Notice](LEGAL_NOTICE.md)

## Thanks

- **Maria**: tests, language profiles, text extraction, ROM-hack onboarding and the glossary
- **DMkiller**: research on RAM layout and save data in CFRU-based games
- **Leitplanke**: advice on graphics and on working with decompilation symbols
- **Fabian**: the first review workshop, the project website and the wiki

## License
MIT — see [LICENSE](LICENSE) and [LEGAL_NOTICE.md](LEGAL_NOTICE.md).
