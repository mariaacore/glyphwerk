# Web patcher: translations as BPS releases

Glyphwerk ships translations as **BPS patches**, not as ROMs. A release is two
files that can live on any static host:

```
<release-id>-<version>.bps   the patch
index.json                   the machine-readable release list
```

`glyphwerk release create` builds both, verifies the patch by decoding it, and
merges a deterministic entry into `index.json`. The browser patcher in `web/`
applies that patch locally. The base ROM is read with the File API and never
uploaded; the page has no server component and no analytics.

## Why BPS and not a patched ROM

- A patch contains the differences only (a 32 MB ROM translation can fit in
  under 1 MB), so it is cheap to download and store.
- The base ROM stays with the player. The patch cannot be used without the
  exact file it was built from, and Glyphwerk never redistributes game bytes.
- BPS carries source size, source CRC32, target CRC32 and a patch CRC32. Both
  the Python decoder and the browser patcher refuse a wrong base or a damaged
  patch before writing anything.

## Build a release

```bash
glyphwerk release create \
  --base rom/game.gba \
  --patched rom/game.de.gba \
  --out-dir dist/ \
  --id game_de \
  --name "Game – Deutsch" \
  --version 1.0.0 \
  --base-label "Game (US)" \
  --released 2026-12-07
```

`dist/index.json` then contains:

```json
{
  "schema_version": 1,
  "releases": [
    {
      "id": "game_de",
      "name": "Game – Deutsch",
      "version": "1.0.0",
      "language": "de",
      "format": "bps",
      "patch": {
        "file": "game_de-1.0.0.bps",
        "size": 895839,
        "sha256": "…",
        "crc32": "…"
      },
      "base": { "label": "Game (US)", "sha1": "…", "size": 33554432 },
      "patched": { "sha1": "…", "sha256": "…", "size": 33554432 },
      "released": "2026-12-07"
    }
  ]
}
```

Verify a downloaded release against the index without applying it to the
player's file:

```bash
glyphwerk release verify \
  --base rom/game.gba \
  --patch dist/game_de-1.0.0.bps \
  --index dist/index.json \
  --id game_de \
  --version 1.0.0
```

## Which file did the player pick?

`web/detection.js` answers that from the manifest alone, before any patch is
applied. It compares size and CRC32 first and only then the long digests, so the
error message can say "wrong file size" instead of a hash mismatch that merely
follows from it.

```js
import { identifyRelease } from "./detection.js";

const result = await identifyRelease(bytes, manifest); // { releases: [...] }
if (!result.match) {
  // result.nearest names the closest entry and why it did not match
  show(`Diese Datei passt zu keiner Version. ${result.nearest?.detail ?? ""}`);
}
```

`match`, `size`, `crc32`, `md5`, `sha1`, `sha256`, `no-base` are the possible
statuses, in the order the checks run. A manifest that only carries size and
CRC32 — such as the current flat `release.json` — still identifies a file; the
long digests are checked when they are present.

`web/detection.test.mjs` covers the module with synthetic bytes and the known
digests of `abc`, and runs under `pytest` together with the Python tests, so the
two halves of the contract cannot drift apart silently.

## Browser patcher contract

`web/patcher.html` + `web/patcher.js` are dependency-free ES modules.

1. Load `releases/index.json` relative to the page (`./releases/index.json` by
   default; see `web/patcher.html`). Each row must follow the schema above.
2. The patch URL is resolved relative to the index file, so a release folder
   can be copied as a unit. `patch.file` is a filename, not an absolute URL.
3. The player drops a ROM and a patch (or picks a release from the list).
4. `applyBps(base, patch)` checks the base size, base CRC32, patch CRC32 and
   target CRC32; SHA-1 hashes are shown as an additional human-readable check.
5. The result is offered as a download. Nothing is sent over the network.

`patcher.js` also runs in Node and is covered by `web/selftest.mjs`. The Python
test suite cross-checks the JavaScript decoder against the Python encoder on a
real release pair, so the two implementations cannot silently diverge.

## Integrating another project's patcher

The module boundary is intentionally small:

- `parseBpsHeader(patch) -> {sourceSize, targetSize, metadata, sourceCrc32,
  targetCrc32, patchCrc32, bodyStart}`
- `applyBps(base, patch) -> Uint8Array`
- `crc32(bytes) -> number`
- `sha1Hex(bytes) -> Promise<string>`

An existing community patcher can keep its UI and call these functions, or
serve this `web/` folder as-is and only replace `web/releases/index.json`.
Because everything is static, GitHub Pages, Netlify, Codeberg Pages or a
project's own web space work without CORS or server configuration.

## Limits

- Only the `bps` format is implemented. IPS/UPS are deliberately not accepted;
  they cannot verify the base file reliably.
- The patcher needs the exact base size and CRC32. Trimmed, headered or
  pre-patched ROMs are rejected with a German error message instead of
  producing a silently broken file.
- Patches are release artifacts. Keep `.bps` files and `index.json` out of the
  source repository unless the project explicitly publishes release assets
  there; never commit the base or patched ROM.
