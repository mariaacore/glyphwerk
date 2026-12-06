// Node self-test for web/detection.js. Run: node web/detection.test.mjs
// Synthetic byte arrays only — no ROM, no game data.
import assert from "node:assert/strict";
import { crc32, md5Hex, identify, identifyRelease, sha1Hex } from "./detection.js";

const ascii = (text) => new Uint8Array([...text].map((ch) => ch.charCodeAt(0)));

// Known digests of "abc": if the implementations are wrong, nothing else here
// means anything.
assert.equal(md5Hex(ascii("abc")), "900150983cd24fb0d6963f7d28e17f72");
assert.equal(md5Hex(new Uint8Array(0)), "d41d8cd98f00b204e9800998ecf8427e");
assert.equal(await sha1Hex(ascii("abc")), "a9993e364706816aba3e25717850c26c9cd0d89d");
assert.equal(crc32(ascii("123456789")), 0xcbf43926);

const base = ascii("0123456789abcdef".repeat(64));
const other = ascii("0123456789abcdef".repeat(63)); // same bytes, shorter

function entryFor(bytes, extra = {}) {
  return {
    id: "demo",
    version: "1.0.0",
    base: { size: bytes.length, crc32: crc32(bytes).toString(16).padStart(8, "0"), ...extra },
  };
}

// Size, CRC32, MD5, SHA-1, SHA-256 in the order the patcher should report them.
const full = entryFor(base, {
  md5: md5Hex(base),
  sha1: await sha1Hex(base),
});
assert.equal((await identify(base, full)).status, "match");
assert.equal((await identify(other, full)).status, "size");
assert.equal((await identify(base.slice(1), full)).status, "size");

const sameSize = base.slice();
sameSize[7] ^= 0xff;
assert.equal((await identify(sameSize, full)).status, "crc32");

// A manifest without the long digests still identifies a file.
const cheap = entryFor(base);
assert.equal((await identify(base, cheap)).status, "match");

// A wrong MD5 is caught even when size and CRC32 were forged to match.
assert.equal((await identify(base, { base: { size: base.length, crc32: entryFor(base).base.crc32, md5: "0".repeat(32) } })).status, "md5");

// The flat release.json shape (fields on the entry itself) is accepted.
const flat = { id: "flat", baseSize: base.length, baseCrc32: entryFor(base).base.crc32 };
assert.equal((await identify(base, flat)).status, "match");

// Several releases: exactly one matches, and a near miss is reported.
const wrongGame = entryFor(ascii("something else entirely"));
const picked = await identifyRelease(base, { releases: [wrongGame, full] });
assert.equal(picked.match?.id, "demo");
assert.equal(picked.checked, 2);

const missed = await identifyRelease(ascii("nope"), { releases: [wrongGame, full] });
assert.equal(missed.match, null);
assert.equal(missed.nearest?.status, "size");

assert.equal((await identify(base, {})).status, "no-base");

process.stdout.write(JSON.stringify({ ok: true, checks: 15 }) + "\n");
