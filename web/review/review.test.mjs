// Node self-test for web/review/review.js. Run: node web/review/review.test.mjs
// Synthetic strings only: the demo payload here is invented, not game text.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  adoptState, exportPayload, paginate, readCards, segments, sliceSession, tally,
} from "./review.js";

const SHA = "a".repeat(64);
const card = (id, target = "Hallo", source = "Hello") => ({ id, target, source, category: "Dialog" });

// --- segments ---------------------------------------------------------------
assert.deepEqual(segments("Hallo"), [{ kind: "text", value: "Hallo" }]);
assert.deepEqual(segments("a\\nb"), [
  { kind: "text", value: "a" },
  { kind: "esc", value: "\\n" },
  { kind: "text", value: "b" },
]);
assert.deepEqual(segments("x[#FD01]y"), [
  { kind: "text", value: "x" },
  { kind: "tag", value: "[#FD01]" },
  { kind: "text", value: "y" },
]);
// A backslash that is not an escape stays text: `\\d` is not a control code.
assert.deepEqual(segments("\\d"), [{ kind: "text", value: "\\d" }]);
// Markup in the catalog is data, never HTML: it stays inside a text run.
assert.deepEqual(segments("<b>x</b>"), [{ kind: "text", value: "<b>x</b>" }]);
// Bracket syntax that is not a four-digit hex tag stays text.
assert.deepEqual(segments("[#F]"), [{ kind: "text", value: "[#F]" }]);

// --- paginate ---------------------------------------------------------------
assert.deepEqual(paginate("eins\\nzwei"), [
  { lines: ["eins", "zwei"] },
]);
assert.deepEqual(paginate("a\\lb"), [
  { lines: ["a", "b"] },
]);
assert.deepEqual(paginate("seite1\\pseite2"), [
  { lines: ["seite1"] },
  { lines: ["seite2"] },
]);
// Empty text still has one page and one line, so the layout stays predictable.
assert.deepEqual(paginate(""), [{ lines: [""] }]);
// A colour tag does not consume a character of the line.
assert.deepEqual(paginate("[#FD01]rot"), [{ lines: ["rot"] }]);

// --- readCards --------------------------------------------------------------
const payload = { catalog_sha256: SHA, entries: 120, translated: 100,
                  cards: [card("a"), card("b")] };
const read = readCards(payload);
assert.equal(read.sha, SHA);
assert.equal(read.cards.length, 2);
assert.equal(read.entries, 120);

for (const broken of [
  null,
  {},
  { cards: [] },
  { catalog_sha256: "abc", cards: [] },
  { catalog_sha256: SHA },
  { catalog_sha256: SHA, cards: [{}] },
  { catalog_sha256: SHA, cards: [{ id: "a", target: "x" }] },
  { catalog_sha256: SHA, cards: [{ id: "", target: "x", source: "y" }] },
  { catalog_sha256: SHA, cards: [card("a"), card("a")] },
]) {
  assert.throws(() => readCards(broken), Error);
}

// --- sliceSession -----------------------------------------------------------
const cards = Array.from({ length: 23 }, (_, index) => card(`c${index}`));
assert.deepEqual(sliceSession(cards, 0).cards.map((c) => c.id).slice(0, 2), ["c0", "c1"]);
assert.equal(sliceSession(cards, 0).cards.length, 10);
assert.equal(sliceSession(cards, 20).cards.length, 3);
assert.equal(sliceSession(cards, 20).next, 30);
// A cursor past the end yields no cards instead of throwing.
assert.equal(sliceSession(cards, 99).cards.length, 0);

// --- tally / exportPayload --------------------------------------------------
const decisions = { a: "ok", b: "fix", c: "ok" };
assert.deepEqual(tally(decisions, 120), { ok: 2, fix: 1, decided: 3, open: 117 });
// Verdicts outside ok/fix are not counted as decided; the sheet already rejects them.
assert.deepEqual(tally({ a: "maybe" }, 10), { ok: 0, fix: 0, decided: 0, open: 10 });

const exported = exportPayload({ sha: SHA, decisions, entries: 120,
                                reviewer: "  Test ", comments: { b: "besser" } });
assert.equal(exported.catalog_sha256, SHA);
assert.equal(exported.language, "de");
// A sheet cut from another catalog keeps that language instead of claiming German.
assert.equal(exportPayload({ sha: SHA, decisions: {}, entries: 1, language: "fr" }).language, "fr");
assert.deepEqual(exported.counts, { ok: 2, fix: 1 });
assert.deepEqual(exported.decisions, decisions);
assert.deepEqual(exported.comments, { b: "besser" });
assert.equal(exported.reviewer, "  Test ");
// The export must not alias the live state: a later verdict may not leak out.
exported.decisions.a = "fix";
assert.equal(decisions.a, "ok");

// --- adoptState -------------------------------------------------------------
const fresh = adoptState(null, SHA);
assert.equal(fresh.stale, false);
assert.deepEqual(fresh.state, { sha: SHA, cursor: 0, decisions: {}, comments: {}, reviewer: "" });

const resumed = adoptState({ sha: SHA, cursor: 20, decisions, comments: { b: "x" },
                             reviewer: "Anna" }, SHA);
assert.equal(resumed.stale, false);
assert.equal(resumed.state.cursor, 20);
assert.deepEqual(resumed.state.decisions, decisions);

// A rebuilt catalog invalidates verdicts but keeps the name for the credits.
const stale = adoptState({ sha: "b".repeat(64), cursor: 20, decisions, reviewer: "Anna" }, SHA);
assert.equal(stale.stale, true);
assert.deepEqual(stale.state.decisions, {});
assert.equal(stale.state.cursor, 0);
assert.equal(stale.state.reviewer, "Anna");

// --- the committed demo payload --------------------------------------------
// It is public: it must stay valid JSON (a bad escape breaks the whole page)
// and it must stay invented. Real cards are built into cards.json, never here.
const demo = readCards(JSON.parse(
  readFileSync(new URL("./demo-cards.json", import.meta.url), "utf8")));
assert.equal(demo.sha, "0".repeat(64));
assert.ok(demo.cards.length >= 1);
for (const item of demo.cards) {
  assert.ok(item.id.startsWith("demo."), `public demo card must be marked: ${item.id}`);
}

console.log("review.test.mjs: ok");
