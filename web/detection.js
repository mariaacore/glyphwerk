// Which release does this file belong to?
//
// A BPS patch is built against exactly one base ROM. Before applying anything,
// a patcher has to answer one question: is the file the player selected the
// base this release expects, some other dump, a patched copy, or a different
// game entirely?
//
// This module answers it from the release manifest alone, without uploading a
// byte and without knowing anything about a specific game. It is the detection
// half of the shared patch contract; `patcher.js` is the applying half.
//
// A release entry names one base by size and any of CRC32, MD5, SHA-1 and
// SHA-256. Size and CRC32 are cheap and always present; the longer digests are
// checked only when the manifest carries them, so an old `release.json` keeps
// working unchanged.

import { crc32 } from "./patcher.js";

export { crc32 };

/* ---------------------------------------------------------------- MD5 ---- */

const MD5_S = [
  7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
  5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
  4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
  6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21,
];

const MD5_K = (() => {
  const table = new Uint32Array(64);
  for (let i = 0; i < 64; i++) table[i] = Math.floor(Math.abs(Math.sin(i + 1)) * 2 ** 32) >>> 0;
  return table;
})();

function rotl(value, bits) {
  return ((value << bits) | (value >>> (32 - bits))) >>> 0;
}

/** MD5 of a byte array, returned as lowercase hex. Identity check, not crypto. */
export function md5Hex(bytes) {
  const length = bytes.length;
  const withPadding = new Uint8Array((((length + 8) >>> 6) + 1) * 64);
  withPadding.set(bytes);
  withPadding[length] = 0x80;
  const bitLength = length * 8;
  const view = new DataView(withPadding.buffer);
  view.setUint32(withPadding.length - 8, bitLength >>> 0, true);
  view.setUint32(withPadding.length - 4, Math.floor(bitLength / 2 ** 32), true);

  let a0 = 0x67452301;
  let b0 = 0xefcdab89;
  let c0 = 0x98badcfe;
  let d0 = 0x10325476;
  const words = new Uint32Array(16);

  for (let offset = 0; offset < withPadding.length; offset += 64) {
    for (let i = 0; i < 16; i++) words[i] = view.getUint32(offset + i * 4, true);
    let a = a0;
    let b = b0;
    let c = c0;
    let d = d0;
    for (let i = 0; i < 64; i++) {
      let f;
      let g;
      if (i < 16) {
        f = (b & c) | (~b & d);
        g = i;
      } else if (i < 32) {
        f = (d & b) | (~d & c);
        g = (5 * i + 1) & 15;
      } else if (i < 48) {
        f = b ^ c ^ d;
        g = (3 * i + 5) & 15;
      } else {
        f = c ^ (b | ~d);
        g = (7 * i) & 15;
      }
      const rotated = rotl((a + f + MD5_K[i] + words[g]) >>> 0, MD5_S[i]);
      a = d;
      d = c;
      c = b;
      b = (b + rotated) >>> 0;
    }
    a0 = (a0 + a) >>> 0;
    b0 = (b0 + b) >>> 0;
    c0 = (c0 + c) >>> 0;
    d0 = (d0 + d) >>> 0;
  }

  return [a0, b0, c0, d0]
    .map((word) => {
      const hex = [];
      for (let i = 0; i < 4; i++) hex.push(((word >>> (i * 8)) & 0xff).toString(16).padStart(2, "0"));
      return hex.join("");
    })
    .join("");
}

/* --------------------------------------------------------------- SHA-1 ---- */

export async function sha1Hex(bytes) {
  if (globalThis.crypto?.subtle) {
    const digest = await globalThis.crypto.subtle.digest("SHA-1", bytes);
    return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
  }
  const { createHash } = await import("node:crypto");
  return createHash("sha1").update(bytes).digest("hex");
}

export async function sha256Hex(bytes) {
  if (globalThis.crypto?.subtle) {
    const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
    return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
  }
  const { createHash } = await import("node:crypto");
  return createHash("sha256").update(bytes).digest("hex");
}

/* -------------------------------------------------------------- match ---- */

/**
 * Compare a file against one release entry.
 *
 * Returns `{ status, detail }` where status is one of
 * `match`, `too-short`, `size`, `crc32`, `md5`, `sha1`, `sha256`, `no-base`.
 * The first failing check is reported, so the message can name the cheapest
 * reason ("wrong file size") instead of a hash mismatch that follows from it.
 *
 * @param {Uint8Array} bytes
 * @param {object} entry a release entry or a flat `release.json`
 * @param {{deep?: boolean}} [options] check long digests too (default: true)
 */
export async function identify(bytes, entry, options = {}) {
  const base = entry?.base && typeof entry.base === "object" ? entry.base : entry;
  if (!base || typeof base !== "object") return { status: "no-base", detail: "Manifest nennt keine Basis." };
  const expectedSize = base.size ?? base.baseSize;
  const expectedCrc = base.crc32 ?? base.baseCrc32;
  const expectedMd5 = base.md5 ?? base.baseMd5;
  const expectedSha1 = base.sha1 ?? base.baseSha1;
  const expectedSha256 = base.sha256 ?? base.baseSha256;

  if (typeof expectedSize !== "number") {
    return { status: "no-base", detail: "Manifest nennt keine Basisgröße." };
  }
  if (bytes.length !== expectedSize) {
    return {
      status: "size",
      detail: `Datei ist ${bytes.length} Byte groß, erwartet werden ${expectedSize}.`,
      actual: { size: bytes.length },
    };
  }
  if (expectedCrc && crc32(bytes) !== Number.parseInt(expectedCrc, 16)) {
    return { status: "crc32", detail: "Größe stimmt, CRC32 nicht — andere Version oder bereits gepatcht." };
  }
  const deep = options.deep !== false;
  if (!deep) return { status: "match", detail: "Größe und CRC32 stimmen.", actual: { size: bytes.length } };
  if (expectedMd5) {
    const actual = md5Hex(bytes);
    if (actual !== expectedMd5.toLowerCase()) return { status: "md5", detail: "MD5 stimmt nicht.", actual };
  }
  if (expectedSha1) {
    const actual = await sha1Hex(bytes);
    if (actual !== expectedSha1.toLowerCase()) return { status: "sha1", detail: "SHA-1 stimmt nicht.", actual };
  }
  if (expectedSha256) {
    const actual = await sha256Hex(bytes);
    if (actual !== expectedSha256.toLowerCase()) return { status: "sha256", detail: "SHA-256 stimmt nicht.", actual };
  }
  return { status: "match", detail: "Alle im Manifest genannten Prüfsummen stimmen.", actual: { size: bytes.length } };
}

/**
 * Pick the release a file belongs to.
 *
 * @param {Uint8Array} bytes
 * @param {object|object[]} manifest `{ releases: [...] }`, a single entry, or an array
 * @returns {Promise<{match: object|null, checked: number, nearest: object|null}>}
 */
export async function identifyRelease(bytes, manifest) {
  const releases = Array.isArray(manifest) ? manifest : (manifest?.releases ?? [manifest]);
  const results = [];
  for (const entry of releases) {
    if (!entry) continue;
    results.push({ entry, result: await identify(bytes, entry) });
  }
  const match = results.find((row) => row.result.status === "match")?.entry ?? null;
  const nearest = results.find((row) => row.result.status !== "no-base") ?? null;
  return {
    match,
    checked: results.length,
    nearest: nearest ? { id: nearest.entry.id, status: nearest.result.status, detail: nearest.result.detail } : null,
  };
}
