# Deterministic mGBA Bot Harness (`glyphwerk.bot`)

Glyphwerk includes a lightweight, deterministic QA playtest architecture built around **normal GBA key inputs only** (no teleport cheats, no flag injection):

## Components
1. **World Router (`glyphwerk.bot.router`)**
   - `WorldGraph`: Shortest-path BFS over map collision grids, warps, map connections, and statically verified `ScriptWarp` transitions.
   - `LiveFlags`: Decodes base WRAM save-block flags (and optional extended flag arrays) exported from mGBA so NPCs whose visibility flag is set (`1` = hidden) automatically unblock their tiles.
   - **Fail-Closed Safety:** Dynamic placeholder warps (`0.0`) and unproven/open script opcode paths are explicitly rejected so the router never invents impossible paths.

2. **mGBA Explorer Script (`glyphwerk/bot/explorer.lua`)**
   - Reads standard BPRE WRAM addresses (overridable via `BOT_WRAM` from your `profiles/*.json`).
   - Logs every encountered in-game PCS string (`T <hex>`) directly from `gStringVar4`, enabling automated detection of untranslated strings, overflow lines, or control-code glitches during unattended runs.
   - Exports live player coordinates and raw flag hex dumps (`req_<n>.txt`) whenever a plan finishes, an edge is blocked, or a cutscene shifts position, then hot-loads the newly planned route (`plan_<n>.lua`).
   - Always emits deterministic termination artifacts: `events.tsv`, `end.ss0`, `end.png`, and `DONE`.

## Profile-driven WRAM addresses

`GameProfile.wram_bpre` uses the same names as `profiles/*.json`
(`battle_flags_addr`, `string_var4_addr`, `base_flags_offset`, ...). Generate the Lua
header that injects them as `BOT_WRAM`:

```bash
mkdir -p bot
glyphwerk bot header \
  --profile profiles/firered_bpre.json \
  --out bot/header.lua \
  --out-dir bot/ \
  --frames 18000 \
  --seconds 300
```

Load `header.lua` before `explorer.lua` in mGBA. `null` profile values are omitted so
the Lua defaults stay active; unknown keys and non-integer values fail loudly. The
`explorer.lua` fallbacks also accept the old short aliases (`battle_flags`,
`string_var4`, `base_flags_off`) for existing local headers, but the JSON names are
canonical.

## Text coverage evidence

`glyphwerk bot coverage` turns runtime traces into a catalog coverage report.
Two instruments write the same PCS bytes in two layouts:

| Instrument | Columns | What it watches |
| --- | --- | --- |
| `mgba_texttrace` | `frame bank map x y hex` | one fixed pointer (default `gStringVar4`) |
| `mgba_textscan` | `frame address hex` | every terminated PCS string found in EWRAM |

```bash
glyphwerk bot coverage \
  --catalog local/catalog.de.json \
  --trace traces/intro.tsv \
  --trace traces/route1.tsv \
  --json reports/coverage.json
```

The report counts an entry as covered only when a complete visible line (one
page, not a fragment inside a longer word) matches the catalog `target` or
`source`. Placeholders such as `[#FD01]` are wildcards because the runtime
substitutes the player name before drawing. Short labels (“Ja”, “Nein”) must
match a whole line. Output includes per-category totals, covered entry IDs,
missing entry IDs and strings that were seen but are not in the catalog — the
latter are the candidates for extraction gaps or hard-coded menu graphics.

This keeps the claim honest: a page that the buffer only partially held does
not count, and a menu label drawn as a tile graphic never appears in a text
trace, so it stays missing rather than being silently credited.

## Usage Pattern
1. Generate the header as shown above (or call `glyphwerk.bot.harness.build_header`).
2. Export map grids, warps, connections, and NPC `(x, y, flag_id)` metadata from your target ROM into your local database or JSON.
3. Instantiate `WorldGraph(..., flags=LiveFlags(base_hex, ext_hex))` on each `req_<n>.txt` request.
4. Write the resulting `RouteStep` sequence to `plan_<n>.lua` and let `explorer.lua` drive mGBA via real directional + `A`/`B` button presses.

## World export: from a Porymap project to a route

`glyphwerk bot world` reads a Porymap project (the same export a mapper opens
from a ROM hack) and builds the graph the router needs:

```bash
glyphwerk bot world \
  --project ~/rr-porymap \
  --flag-ids flags.json \
  --out local/rr-world.json
```

The loader reads `data/maps/map_groups.json`, `data/layouts/layouts.json`,
`maps/<Name>/map.json` and the little-endian block data. A block is walkable
when its collision field (bits 10–11) is zero. Object events become NPC
blockers, warp events become edges, and map connections keep Porymap's offset
sign.

Two rules keep the result honest:

- **Named flags need numeric ids.** Porymap writes `FLAG_HIDE_...`, while live
  RAM is a bitset. Supply `--flag-ids` (a JSON object) or keep an
  `include/constants/flags.h` in the project; without an id the NPC keeps
  blocking. No flag is ever assumed cleared.
- **Unresolvable warps and connections are dropped and listed** under
  `issues`. A missing destination never becomes a guessed edge.

Porymap's dive/emerge connections have no walking direction; they are
reported as an issue instead of becoming a land route.

`--route-from bank,map,x,y --route-to bank,map,x,y` prints the BFS route, so
a new export can be tested before the emulator is started. The JSON written by
`--out` is the input for a cold-boot run; no savestate is required.

### Limits

- The graph uses the collision field only. Ledges, water, Strength boulders,
  Cut trees and one-way script transitions are not modelled yet, so a route
  can be shorter than what the game allows. Treat it as a candidate and prove
  it in the emulator.
- Porymap's dive/emerge connections are reported, not turned into land edges.
- Dynamic destinations (moving truck, Trick House rooms chosen at runtime) stay
  unresolved; a script warp needs explicit proof before it is accepted.

### Real-project check

The loader was run against two public decompilations, each a temporary
checkout; no map data is stored in this repository.

| Project | Maps | Warps | Connections | Flag names | Issues |
|---|---|---|---|---|---|
| `pret/pokeemerald` | 518 | 1,268 | 134 | 774 | 59 |
| `pret/pokefirered` | 425 | 1,217 | 120 | 514 | 77 |

A BFS route from Littleroot Town to Route 101 crossed the map connection in
45 steps. In `pret/pokefirered` a route from the player's bedroom to its
staircase warp came out with the expected tile sequence. The remaining issues
are dive/emerge connections, `MAP_DYNAMIC` script targets and dynamic
interiors.

A route ends on the warp tile; the transition itself is not modelled. The
emulator still has to confirm it, exactly like ledges and one-way scripts. In
a cold-boot state where the game had not yet advanced its story, standing on a
warp tile did not transition, which is why the graph is described as a
candidate route rather than a promise.
