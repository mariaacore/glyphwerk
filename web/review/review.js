// Zero-install review workshop: ten cards, two verdicts, no account.
//
// The page is public code; the game text it shows comes from `cards.json`
// next to it (built by werkzeuge/review_webdata.py) and is never committed.
// Without that file the page falls back to `demo-cards.json`, which holds
// invented sentences only.
//
// Verdicts live in localStorage and leave the browser only through the
// export button, which writes the same JSON shape `werkzeuge/review_apply.py`
// already validates.

export const SESSION_SIZE = 10;
export const STATE_KEY = "glyphwerk.review.workshop.v1";
export const ESCAPES = ["\\n", "\\l", "\\p"];

/** Split game text into text, escape and colour-tag runs.

 * Nothing here interprets markup; the caller renders every run as text, so
 * a crafted catalog value cannot inject HTML.
 */
export function segments(value) {
  const runs = [];
  let buffer = "";
  let index = 0;
  const flush = () => {
    if (buffer) {
      runs.push({ kind: "text", value: buffer });
      buffer = "";
    }
  };
  while (index < value.length) {
    const rest = value.slice(index);
    const escape = ESCAPES.find((token) => rest.startsWith(token));
    const tag = /^\[#[0-9A-Fa-f]{4}\]/.exec(rest);
    if (escape) {
      flush();
      runs.push({ kind: "esc", value: escape });
      index += escape.length;
    } else if (tag) {
      flush();
      runs.push({ kind: "tag", value: tag[0] });
      index += tag[0].length;
    } else {
      buffer += value[index];
      index += 1;
    }
  }
  flush();
  return runs;
}

/** Lay the text out the way the game does: `\p` starts a new page. */
export function paginate(value) {
  const pages = [{ lines: [] }];
  let line = "";
  for (const run of segments(value)) {
    if (run.kind === "tag") continue;
    if (run.kind === "esc" && (run.value === "\\n" || run.value === "\\l")) {
      pages.at(-1).lines.push(line);
      line = "";
    } else if (run.kind === "esc") {
      pages.at(-1).lines.push(line);
      line = "";
      pages.push({ lines: [] });
    } else {
      line += run.value;
    }
  }
  pages.at(-1).lines.push(line);
  return pages;
}

/** Validate a cards payload. A silent half-load would spoil every verdict. */
export function readCards(payload) {
  if (!payload || typeof payload !== "object") throw new Error("cards.json is not an object");
  const sha = payload.catalog_sha256;
  if (typeof sha !== "string" || !/^[0-9a-f]{64}$/.test(sha)) {
    throw new Error("cards.json has no catalog_sha256");
  }
  if (!Array.isArray(payload.cards)) throw new Error("cards.json has no cards");
  const seen = new Set();
  for (const card of payload.cards) {
    if (!card || typeof card !== "object") throw new Error("card is not an object");
    if (typeof card.id !== "string" || !card.id) throw new Error("card has no id");
    if (typeof card.target !== "string") throw new Error(`card ${card.id} has no target`);
    if (typeof card.source !== "string") throw new Error(`card ${card.id} has no source`);
    if (seen.has(card.id)) throw new Error(`duplicate card ${card.id}`);
    seen.add(card.id);
  }
  const language = payload.language;
  return {
    sha,
    language: typeof language === "string" && language ? language : "de",
    cards: payload.cards,
    entries: Number(payload.entries) || payload.cards.length,
    translated: Number(payload.translated) || payload.cards.length,
  };
}

/** The ten cards of one sitting, and where the next sitting starts. */
export function sliceSession(cards, cursor, size = SESSION_SIZE) {
  const start = Math.max(0, Math.min(cursor, cards.length));
  return { cards: cards.slice(start, start + size), next: start + size };
}

/** Counts over the whole catalog, not only the visible session. */
export function tally(decisions, entries) {
  let ok = 0;
  let fix = 0;
  for (const verdict of Object.values(decisions)) {
    if (verdict === "ok") ok += 1;
    else if (verdict === "fix") fix += 1;
  }
  return { ok, fix, decided: ok + fix, open: Math.max(0, entries - ok - fix) };
}

/** The download payload; `review_apply.py` reads catalog_sha256 and decisions. */
export function exportPayload({ sha, decisions, entries, reviewer, comments, language }) {
  const counts = tally(decisions, entries);
  return {
    format: "glyphwerk-review-decisions/1",
    catalog_sha256: sha,
    // The sheet speaks the language of the catalog it was cut from; a German
    // default is only the fallback for the checked-in demo cards.
    language: language || "de",
    counts: { ok: counts.ok, fix: counts.fix },
    decided: counts.decided,
    entries,
    reviewer: reviewer || "",
    decisions: { ...decisions },
    comments: { ...comments },
  };
}

/** Merge a stored state into a fresh one, dropping a stale catalog. */
export function adoptState(stored, sha) {
  const fresh = { sha, cursor: 0, decisions: {}, comments: {}, reviewer: "" };
  if (!stored || typeof stored !== "object") return { state: fresh, stale: false };
  if (stored.sha !== sha) return { state: { ...fresh, reviewer: stored.reviewer || "" }, stale: true };
  return {
    state: {
      sha,
      cursor: Number(stored.cursor) || 0,
      decisions: stored.decisions && typeof stored.decisions === "object" ? stored.decisions : {},
      comments: stored.comments && typeof stored.comments === "object" ? stored.comments : {},
      reviewer: typeof stored.reviewer === "string" ? stored.reviewer : "",
    },
    stale: false,
  };
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function renderTarget(value, withPreview) {
  const wrap = el("div", "text");
  const raw = el("p", "raw");
  for (const run of segments(value)) {
    raw.append(el("span", run.kind, run.value));
  }
  wrap.append(raw);
  if (!withPreview) return wrap;
  const preview = el("div", "preview");
  for (const [index, page] of paginate(value).entries()) {
    if (index) preview.append(el("div", "pagebreak", "neue Seite"));
    for (const line of page.lines) preview.append(el("p", "pline", line || "\u00a0"));
  }
  wrap.append(preview);
  return wrap;
}

function loadState() {
  try {
    return JSON.parse(localStorage.getItem(STATE_KEY) || "null");
  } catch (_) {
    return null;
  }
}

function saveState(state) {
  try {
    localStorage.setItem(STATE_KEY, JSON.stringify(state));
  } catch (_) {
    /* private mode: verdicts stay in memory for this sitting */
  }
}

function download(payload) {
  const blob = new Blob([JSON.stringify(payload, null, 1) + "\n"], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "review_decisions.json";
  anchor.click();
  // Revoking in the same tick can cancel the download in some browsers.
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function load() {
  for (const [file, demo] of [["cards.json", false], ["demo-cards.json", true]]) {
    try {
      const res = await fetch(file, { cache: "no-store" });
      if (!res.ok) continue;
      return { ...readCards(await res.json()), demo };
    } catch (_) {
      /* try the next file */
    }
  }
  throw new Error("Weder cards.json noch demo-cards.json gefunden.");
}

function main() {
  const root = document.querySelector("[data-workshop]");
  if (!root) return;
  const list = root.querySelector("[data-cards]");
  const status = root.querySelector("[data-status]");
  const banner = root.querySelector("[data-banner]");
  const progress = root.querySelector("[data-progress]");
  const summary = root.querySelector("[data-summary]");

  load().then((data) => {
    const { state: adopted, stale } = adoptState(loadState(), data.sha);
    const state = adopted;
    if (data.demo) {
      banner.hidden = false;
      banner.textContent = "Demodaten: erfundene Sätze, kein Spieltext. "
        + "Für echte Karten cards.json neben diese Seite legen.";
    } else if (stale) {
      banner.hidden = false;
      banner.textContent = "Neuer Katalog: die Zähler wurden zurückgesetzt, "
        + "dein Name bleibt erhalten.";
    }
    if (!state.reviewer) {
      state.reviewer = localStorage.getItem("glyphwerk.review.reviewer") || "";
    }

    const update = () => {
      const counts = tally(state.decisions, data.entries);
      progress.max = data.entries;
      progress.value = counts.decided;
      status.textContent = `${counts.decided} von ${data.entries} bestätigt`
        + ` (${counts.ok} passt, ${counts.fix} zu ändern)`;
      saveState(state);
    };

    const renderSession = () => {
      const session = sliceSession(data.cards, state.cursor);
      list.replaceChildren();
      summary.hidden = true;
      if (!session.cards.length) {
        // The queue is done, not the review: offer the export instead of a
        // dead end, because this is exactly the moment a reviewer stops.
        finish("Alle Karten durch");
        return;
      }
      for (const card of session.cards) {
        list.append(renderCard(card, state, update));
      }
      const footer = el("div", "session");
      footer.append(el("p", "hint", `${session.cards.length} Karten in dieser Runde. `
        + "Deine Entscheidung bleibt in diesem Browser, bis du sie exportierst."));
      const advance = el("button", "primary", "Nächste 10 Karten");
      advance.addEventListener("click", () => {
        state.cursor = session.next;
        saveState(state);
        renderSession();
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
      footer.append(advance);
      list.append(footer);
    };

    const finish = (heading = "Runde geschafft") => {
      const counts = tally(state.decisions, data.entries);
      summary.hidden = false;
      summary.replaceChildren(
        el("h2", "", heading),
        el("p", "", `Du hast ${counts.decided} von ${data.entries} Texten ein Urteil `
          + `gegeben: ${counts.ok} passt, ${counts.fix} zu ändern.`),
      );
      const name = el("input");
      name.type = "text";
      name.placeholder = "Dein Name für die Credits";
      name.value = state.reviewer;
      name.addEventListener("input", () => {
        state.reviewer = name.value.trim();
        localStorage.setItem("glyphwerk.review.reviewer", state.reviewer);
        saveState(state);
      });
      const exportButton = el("button", "primary", "Urteile exportieren (JSON)");
      exportButton.addEventListener("click", () => {
        download(exportPayload({ ...state, entries: data.entries, language: data.language }));
      });
      summary.append(name, exportButton);

      const hidden = el("p", "hint");
      let timer = null;
      exportButton.addEventListener("click", () => {
        hidden.textContent = "Datei heruntergeladen. Schick sie an die Adresse, "
          + "die in der Einladung stand.";
        clearTimeout(timer);
        timer = setTimeout(() => { hidden.textContent = ""; }, 8000);
      });
      summary.append(hidden);
    };

    for (const button of document.querySelectorAll("[data-finish]")) {
      // Passing `finish` directly would make the click event its `heading`.
      button.addEventListener("click", () => finish());
    }
    renderSession();
    update();
  }).catch((error) => {
    banner.hidden = false;
    banner.textContent = error.message;
  });
}

function renderCard(card, state, update) {
  const article = el("article", "card");
  const head = el("div", "head");
  head.append(el("span", "chip", card.category || "Text"));
  head.append(el("span", "id", card.id));
  article.append(head);
  article.append(renderTarget(card.target, true));

  const source = el("div", "source");
  source.hidden = true;
  source.append(renderTarget(card.source, false));
  const reveal = el("button", "link", "Quelle (EN) anzeigen");
  reveal.addEventListener("click", () => {
    source.hidden = !source.hidden;
    reveal.textContent = source.hidden ? "Quelle (EN) anzeigen" : "Quelle verbergen";
  });
  article.append(reveal, source);

  const verdicts = el("div", "verdicts");
  const comment = el("textarea");
  comment.placeholder = "Vorschlag oder Begründung (optional)";
  comment.value = state.comments[card.id] || "";
  comment.hidden = true;
  comment.addEventListener("input", () => {
    const value = comment.value.trim();
    if (value) state.comments[card.id] = value;
    else delete state.comments[card.id];
    update();
  });

  const decide = (verdict) => {
    if (state.decisions[card.id] === verdict) delete state.decisions[card.id];
    else state.decisions[card.id] = verdict;
    comment.hidden = state.decisions[card.id] !== "fix";
    for (const button of verdicts.children) {
      button.setAttribute("aria-pressed", String(button.dataset.verdict === state.decisions[card.id]));
    }
    update();
  };
  for (const [verdict, label] of [["ok", "Passt"], ["fix", "Ändern"]]) {
    const button = el("button", verdict === "ok" ? "ok" : "fix", label);
    button.dataset.verdict = verdict;
    button.setAttribute("aria-pressed", String(state.decisions[card.id] === verdict));
    button.addEventListener("click", () => decide(verdict));
    verdicts.append(button);
  }
  comment.hidden = state.decisions[card.id] !== "fix";
  article.append(verdicts, comment);
  return article;
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", main);
  } else {
    main();
  }
}
