"""Review workshop: a local browser tool for translation teams.

``glyphwerk l10n review`` serves the catalog on ``127.0.0.1`` only. Every entry
is a card with source, current draft and live checks (font, control codes,
width, lines, bytes, glossary and the team's style rules). Reviewers edit,
comment and approve; once an entry has ``consensus`` approvals it loses
``review: ai``. Changes are written to ``--out`` in the normal catalog format,
so PO/XLIFF export, ``l10n check`` and ``l10n stats`` work on the result.

Style rules (``--style``) are how a team makes AI drafts read like people wrote
them: a sentence length limit, phrases to avoid and preferred wordings::

    {"max_sentence_words": 16,
     "avoid": [{"pattern": "\\\\bEs ist wichtig\\\\b", "hint": "Sag es direkt."}],
     "prefer": [{"from": "Sie", "to": "du", "hint": "Das Spiel duzt.", "whole_word": true}]}

The server needs no internet access and loads nothing from outside. Requests
must carry the session token that is embedded in the page and a local Host
header, so other websites in the same browser cannot write to the catalog.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import secrets
import threading
from collections.abc import Collection
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from glyphwerk.codec.width import FontWidths
from glyphwerk.glossary import TermBase
from glyphwerk.l10n import Finding, check_entry, validate_catalog
from glyphwerk.profile import GameProfile
from glyphwerk.stats import catalog_stats

_CONTROL = re.compile(r"\{[^}]*\}|\[[^\]]*\]|\\[nlp]")
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_MAX_BODY = 256 * 1024


@dataclass
class StyleRules:
    max_sentence_words: int | None = None
    avoid: list[tuple[re.Pattern, str, str]] = field(default_factory=list)
    prefer: list[tuple[re.Pattern, str, str]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> StyleRules:
        limit = data.get("max_sentence_words")
        if limit is not None and (type(limit) is not int or limit < 1):
            raise ValueError("max_sentence_words must be a positive integer")
        avoid = [(re.compile(r["pattern"], re.IGNORECASE), r["pattern"], str(r.get("hint", "")))
                 for r in data.get("avoid", [])]
        prefer = []
        for rule in data.get("prefer", []):
            pattern = re.escape(rule["from"])
            if rule.get("whole_word", True):
                pattern = rf"(?<!\w){pattern}(?!\w)"
            prefer.append((re.compile(pattern), str(rule["to"]), str(rule.get("hint", ""))))
        return cls(limit, avoid, prefer)

    @classmethod
    def load(cls, path: str | Path | None) -> StyleRules:
        if not path:
            return cls()
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def plain_text(target: str) -> str:
    """Target without control codes and with breaks as spaces, for style checks."""
    return " ".join(_CONTROL.sub(" ", target).split())


def style_findings(entry_id: str, target: str, rules: StyleRules) -> list[Finding]:
    text = plain_text(target)
    if not text:
        return []
    out = []
    if rules.max_sentence_words:
        for sentence in _SENTENCE.split(text):
            words = len(sentence.split())
            if words > rules.max_sentence_words:
                out.append(Finding(entry_id, "style-long-sentence",
                                   f"Sentence has {words} words (team limit {rules.max_sentence_words}): "
                                   f"{sentence[:60]}", "warning"))
    for regex, _pattern, hint in rules.avoid:
        if match := regex.search(text):
            out.append(Finding(entry_id, "style-avoid", f"Avoid {match.group(0)!r}. {hint}".strip(), "warning"))
    for regex, replacement, hint in rules.prefer:
        if match := regex.search(text):
            out.append(Finding(entry_id, "style-prefer",
                               f"Prefer {replacement!r} over {match.group(0)!r}. {hint}".strip(), "warning"))
    return out


# --- zero-install workshop ---------------------------------------------------
#
# ``glyphwerk l10n review`` needs a Python process on the reviewer's machine.
# The community workshop is the opposite: a static page (``web/review/``) that
# shows ten cards and asks for two verdicts. The page cannot carry game text,
# so it loads a ``cards.json`` built here; the file is private, the page is not.

CARD_FORMAT = "glyphwerk-review-cards/1"


def card_order_key(catalog_sha: str, entry_id: str) -> str:
    """Stable per-catalog order for the workshop cards.

    Digesting the id separates neighbours, so the first ten cards of an
    alphabetical catalog are not ten variations of the same phrase. The key
    includes the catalog hash: an edited catalog reshuffles, an unchanged one
    keeps an order a reviewer can resume.
    """
    return hashlib.sha256(f"{catalog_sha}:{entry_id}".encode()).hexdigest()


def decided_ids(
    path: str | Path, *, catalog_sha256: str | None = None
) -> set[str]:
    """Read decided ids from a workshop export (``decisions``) or an ``ids`` list.

    ``catalog_sha256`` pins the catalog the export belongs to. Verdicts about
    ids from another catalog would silently hide fresh cards, so a mismatch is
    refused instead of guessed. A bare ``ids`` list carries no hash and is
    accepted as before.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, list):
        return {str(item) for item in data}
    if isinstance(data, dict) and isinstance(data.get("decisions"), dict):
        exported = data.get("catalog_sha256")
        if (
            catalog_sha256 is not None
            and isinstance(exported, str)
            and exported != ""
            and exported != catalog_sha256
        ):
            raise ValueError(
                f"{path}: export was cut from catalog {exported[:12]}, "
                f"not {catalog_sha256[:12]}"
            )
        return {str(key) for key in data["decisions"]}
    if isinstance(data, dict) and isinstance(data.get("ids"), list):
        return {str(item) for item in data["ids"]}
    raise ValueError(f"{path}: no 'decisions' or 'ids' key")


def review_cards(catalog: dict, catalog_sha: str, *, limit: int | None = None,
                 skip: Collection[str] = ()) -> dict:
    """Build the cards payload the static page fetches.

    Only entries with a target are shipped: a card without a translation has
    nothing to judge. ``skip`` drops ids a previous export already decided, so
    the next deployment does not show the same cards again.
    """
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")
    entries = catalog["entries"]
    skip = set(skip)
    cards = [
        {
            "id": entry["id"],
            "category": entry.get("category", ""),
            "source": entry.get("source", ""),
            "target": entry["target"],
        }
        for entry in entries
        if (entry.get("target") or "").strip() and entry["id"] not in skip
    ]
    cards.sort(key=lambda card: card_order_key(catalog_sha, card["id"]))
    translated = len(cards)
    if limit is not None:
        cards = cards[:limit]
    return {
        "format": CARD_FORMAT,
        "catalog_sha256": catalog_sha,
        "language": catalog.get("language") or "de",
        "entries": len(entries),
        "translated": translated,
        "skipped": sum(1 for entry in entries if entry["id"] in skip),
        "cards": cards,
        "note": ("private: contains game text; serve next to web/review/index.html, "
                 "do not commit"),
    }


class Workshop:
    """Catalog state plus the operations the browser calls. Thread-safe, writes after each change."""

    def __init__(self, catalog: dict, profile: GameProfile, out: str | Path, *, fonts: FontWidths | None = None,
                 glossary: list[dict] | None = None, style: StyleRules | None = None, reviewer: str = "reviewer",
                 consensus: int = 1):
        validate_catalog(catalog)
        if consensus < 1:
            raise ValueError("consensus must be at least 1")
        if not reviewer.strip():
            raise ValueError("reviewer name must not be empty")
        self.catalog = json.loads(json.dumps(catalog))
        self.profile, self.out = profile, Path(out)
        base = fonts or FontWidths.load()
        self.fonts = FontWidths(base.width_by_byte, profile.buffer_max_px)
        self.glossary = glossary
        self.termbase = TermBase(glossary) if glossary else None
        self.style = style or StyleRules()
        self.reviewer, self.consensus = reviewer.strip(), consensus
        self.by_id = {entry["id"]: entry for entry in self.catalog["entries"]}
        self.lock = threading.Lock()

    def findings(self, entry: dict, target: str | None = None) -> list[dict]:
        probe = dict(entry) if target is None else {**entry, "target": target}
        found = check_entry(probe, self.profile, self.fonts, self.termbase)
        found += style_findings(probe["id"], probe.get("target", ""), self.style)
        return [f.as_dict() for f in found]

    def card(self, entry: dict) -> dict:
        keys = ("id", "source", "target", "display", "window", "context", "category", "review", "translated_by",
                "reviewed_by", "comments")
        return {**{k: entry[k] for k in keys if k in entry}, "findings": self.findings(entry)}

    def entries(self) -> list[dict]:
        with self.lock:
            return [self.card(entry) for entry in self.catalog["entries"]]

    def check(self, entry_id: str, target: str) -> list[dict]:
        entry = self._entry(entry_id)
        return self.findings(entry, _clean_target(target))

    def save(self, entry_id: str, *, target: str | None = None, approve: bool = False,
             comment: str | None = None) -> dict:
        with self.lock:
            entry = self._entry(entry_id)
            if target is not None:
                target = _clean_target(target)
                if target != entry.get("target", ""):
                    entry["target"] = target
                    entry["translated_by"] = self.reviewer
                    entry.pop("reviewed_by", None)  # approvals were for the old wording
                    if entry.get("review") != "ai":
                        entry.pop("review", None)
            if comment:
                if not isinstance(comment, str) or len(comment) > 2000:
                    raise ValueError("comment must be a string of at most 2000 characters")
                entry.setdefault("comments", []).append({"by": self.reviewer, "text": comment})
            if approve:
                if not entry.get("target"):
                    raise ValueError(f"{entry_id}: nothing to approve, the entry has no translation")
                errors = [f for f in self.findings(entry) if f["severity"] == "error"]
                if errors:
                    raise ValueError(f"{entry_id}: fix {len(errors)} check errors before approving")
                approved = entry.setdefault("reviewed_by", [])
                if self.reviewer not in approved:
                    approved.append(self.reviewer)
                if len(approved) >= self.consensus:
                    entry.pop("review", None)
            self._write()
            return self.card(entry)

    def stats(self) -> dict:
        with self.lock:
            return catalog_stats(self.catalog, self.profile, fonts=self.fonts, glossary=self.glossary)

    def _entry(self, entry_id: str) -> dict:
        if not isinstance(entry_id, str) or entry_id not in self.by_id:
            raise KeyError(f"Unknown entry id: {entry_id!r}")
        return self.by_id[entry_id]

    def _write(self) -> None:
        validate_catalog(self.catalog)
        tmp = self.out.with_name(self.out.name + ".tmp")
        tmp.write_text(json.dumps(self.catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                       newline="\n")
        tmp.replace(self.out)


def _clean_target(target: object) -> str:
    if not isinstance(target, str):
        raise ValueError("target must be a string")
    if len(target) > 20000:
        raise ValueError("target is too long")
    # The browser sends real line breaks; the catalog uses \n notation.
    return target.replace("\r\n", "\n").replace("\n", "\\n")


def make_handler(workshop: Workshop, token: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "glyphwerk-review"

        def log_message(self, *_args) -> None:  # keep the terminal quiet
            return

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "connect-src 'self'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: object) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

        def _host_ok(self) -> bool:
            port = self.server.server_port
            return self.headers.get("Host", "") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            if not self._host_ok():
                return self._json(403, {"error": "local access only"})
            if self.path == "/":
                return self._send(200, page(token, workshop).encode("utf-8"), "text/html; charset=utf-8")
            if self.headers.get("X-Glyphwerk-Token") != token:
                return self._json(403, {"error": "missing session token"})
            if self.path == "/api/entries":
                return self._json(200, workshop.entries())
            if self.path == "/api/stats":
                return self._json(200, workshop.stats())
            return self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_ok() or self.headers.get("X-Glyphwerk-Token") != token:
                return self._json(403, {"error": "local access with session token only"})
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self._json(415, {"error": "JSON only"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > _MAX_BODY:
                return self._json(413, {"error": "body size"})
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("body must be an object")
                if self.path == "/api/check":
                    return self._json(200, workshop.check(body.get("id"), body.get("target")))
                if self.path == "/api/save":
                    return self._json(200, workshop.save(body.get("id"), target=body.get("target"),
                                                         approve=bool(body.get("approve")),
                                                         comment=body.get("comment") or None))
            except (KeyError, ValueError) as exc:
                return self._json(400, {"error": str(exc).strip("'\"")})
            return self._json(404, {"error": "not found"})

    return Handler


def serve(workshop: Workshop, *, port: int = 8765, open_browser: bool = False) -> None:
    session_key = secrets.token_urlsafe(24)  # random per run, not a credential
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(workshop, session_key))
    url = f"http://127.0.0.1:{server.server_port}/"
    print(json.dumps({"ok": True, "url": url, "out": str(workshop.out), "reviewer": workshop.reviewer,
                      "consensus": workshop.consensus}), flush=True)
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def page(token: str, workshop: Workshop) -> str:
    title = f"Review · {workshop.catalog.get('language', '')} · {workshop.profile.profile_id}"
    return (_PAGE.replace("__TITLE__", html.escape(title))
            .replace("__TOKEN__", json.dumps(token))
            .replace("__REVIEWER__", json.dumps(workshop.reviewer))
            .replace("__CONSENSUS__", str(workshop.consensus)))


_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#f7f6f2;--card:#fff;--ink:#1c1b18;--mute:#6a655c;--line:#dedad1;--accent:#0f6b4f;--err:#b42318;
--warn:#a15c07;--ai:#5b3fb5}
@media (prefers-color-scheme:dark){:root{--bg:#131311;--card:#1c1c19;--ink:#efece5;--mute:#a29d93;--line:#34322d;
--accent:#5cc79c;--err:#ff8a7a;--warn:#f2b45a;--ai:#b5a4ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,sans-serif}
header{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:.8rem max(4vw,16px);
z-index:1}h1{font-size:1.4rem;margin:0}.row{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center}
.sum{color:var(--mute);font-size:.95rem}main{max-width:1000px;margin:0 auto;padding:1rem max(4vw,16px) 4rem}
select,input,textarea,button{font:inherit;color:inherit}select,input{padding:.35rem .5rem;border:1px solid var(--line);
border-radius:6px;background:var(--card)}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:1rem;margin:0 0 1rem}
.card h2{font-size:.95rem;margin:0 0 .4rem;font-family:ui-monospace,monospace;overflow-wrap:anywhere}
.ctx{color:var(--mute);font-size:.9rem;margin:0 0 .5rem}.src{white-space:pre-wrap;background:var(--bg);
padding:.5rem .6rem;border-radius:6px;margin:0 0 .5rem;overflow-wrap:anywhere}
textarea{width:100%;min-height:4.5em;padding:.5rem .6rem;border:1px solid var(--line);border-radius:6px;
background:var(--card);resize:vertical}
ul.f{margin:.4rem 0;padding-left:1.1rem;font-size:.92rem}li.error{color:var(--err)}li.warning{color:var(--warn)}
.tag{display:inline-block;font-size:.8rem;padding:.05rem .45rem;border-radius:999px;border:1px solid currentColor}
.tag.ai{color:var(--ai)}.tag.ok{color:var(--accent)}.tag.err{color:var(--err)}
button{border:1px solid var(--line);background:var(--card);border-radius:6px;padding:.35rem .8rem;cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}button:disabled{opacity:.5}
.meta{color:var(--mute);font-size:.85rem}.msg{font-size:.9rem;margin-left:.4rem}
</style></head><body>
<header><div class="row"><h1>__TITLE__</h1></div>
<div class="row"><span class="sum" id="sum">Loading…</span>
<label>Show <select id="filter"><option value="ai">AI drafts</option><option value="errors">With errors</option>
<option value="todo">Untranslated</option><option value="all">All</option></select></label>
<input id="q" type="search" placeholder="Search id or text"></div></header>
<main id="list"></main>
<script>
const TOKEN=__TOKEN__, ME=__REVIEWER__, NEED=__CONSENSUS__;
const H={"Content-Type":"application/json","X-Glyphwerk-Token":TOKEN};
let entries=[];
const el=(t,c,x)=>{const n=document.createElement(t);if(c)n.className=c;if(x!=null)n.textContent=x;return n};
const show=s=>(s||"").replaceAll("\\\\n","\\n");
async function api(path,body){const r=await fetch(path,body?{method:"POST",headers:H,body:JSON.stringify(body)}
:{headers:H});const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);return d}
function renderFindings(ul,list){ul.replaceChildren(...list.map(f=>{const li=el("li",f.severity,f.code+": "+f.message);
return li}))}
function card(e){
 const c=el("section","card");c.dataset.id=e.id;
 const h=el("h2",null,e.id+" ");
 if(e.review==="ai")h.append(el("span","tag ai","AI draft"));
 else if(e.target&&(e.reviewed_by||[]).length)h.append(el("span","tag ok","approved "+e.reviewed_by.length+"/"+NEED));
 c.append(h);
 const ctx=[e.context,e.window&&("window "+e.window),e.category].filter(Boolean).join(" · ");
 if(ctx)c.append(el("p","ctx",ctx));
 c.append(el("div","src",show(e.source)));
 const ta=el("textarea");ta.value=show(e.target);ta.setAttribute("aria-label","Translation of "+e.id);c.append(ta);
 const ul=el("ul","f");renderFindings(ul,e.findings);c.append(ul);
 const meta=[e.translated_by&&("written by "+e.translated_by),(e.reviewed_by||[]).length&&("approved by "+
  e.reviewed_by.join(", "))].filter(Boolean).join(" · ");
 if(meta)c.append(el("p","meta",meta));
 for(const k of e.comments||[])c.append(el("p","meta",k.by+": "+k.text));
 const cm=el("input");cm.placeholder="Comment (optional)";cm.style.width="100%";cm.style.margin=".3rem 0";c.append(cm);
 const row=el("div","row"),save=el("button",null,"Save"),ok=el("button","primary","Approve as "+ME),msg=el("span","msg");
 row.append(save,ok,msg);c.append(row);
 let t;ta.addEventListener("input",()=>{clearTimeout(t);t=setTimeout(async()=>{try{renderFindings(ul,
  await api("/api/check",{id:e.id,target:ta.value}))}catch(x){msg.textContent=x.message}},250)});
 async function send(approve){save.disabled=ok.disabled=true;msg.textContent="";
  try{const n=await api("/api/save",{id:e.id,target:ta.value,approve,comment:cm.value});
   Object.assign(e,n);for(const k of ["review","reviewed_by","comments"])if(!(k in n))delete e[k];
   c.replaceWith(card(e));refreshStats()}
  catch(x){msg.textContent=x.message;save.disabled=ok.disabled=false}}
 save.onclick=()=>send(false);ok.onclick=()=>send(true);
 return c}
function visible(e){const f=document.getElementById("filter").value,q=document.getElementById("q").value.toLowerCase();
 if(q&&!(e.id+" "+e.source+" "+(e.target||"")).toLowerCase().includes(q))return false;
 if(f==="ai")return e.review==="ai";if(f==="todo")return !e.target;
 if(f==="errors")return e.findings.some(x=>x.severity==="error");return true}
function render(){const list=document.getElementById("list");const shown=entries.filter(visible).slice(0,200);
 list.replaceChildren(...(shown.length?shown.map(card):[el("p","sum","Nothing here. Try another filter.")]))}
async function refreshStats(){const s=(await api("/api/stats")).summary;document.getElementById("sum").textContent=
 s.translated+"/"+s.total+" translated · "+s.reviewed+" reviewed · "+s.ai_drafts+" AI drafts · "+s.errors+" errors"}
(async()=>{entries=await api("/api/entries");if(!entries.some(e=>e.review==="ai"))
 document.getElementById("filter").value="all";render();refreshStats()})();
document.getElementById("filter").onchange=render;document.getElementById("q").oninput=render;
</script></body></html>
"""
