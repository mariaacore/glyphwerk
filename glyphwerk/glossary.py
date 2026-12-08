"""Term base for translation catalogs: required target terms and a PokeAPI builder.

Glossary JSON (compatible with simple ``terms`` lists used by other Gen-3 translators)::

    {"language": "de", "terms": [
        {"source": "Glare", "target": "Schlangenblick", "kind": "move"},
        {"source": "Psychic", "target": "Psycho", "kind": "type", "categories": ["type_names"]}]}

A term applies to a catalog entry when its ``source`` appears as a whole word in
the entry's source text and, if the term lists ``categories``, the entry's
``category`` is one of them. The translation must then contain the term's
``target``. Spaces and hyphens are interchangeable, so a CSV ``Savage Spin-Out``
matches a game's ``Savage Spin Out``. When one source term has several targets
(``Psychic`` is a type and a move), any of them is accepted. Longer terms win
over the terms they contain.

``from_pokeapi_csv`` builds a glossary offline from the CSV export of the PokeAPI
project (``data/v2/csv`` in github.com/PokeAPI/pokeapi), so official names for
species, moves, items, abilities, types and natures come from one public source.
The glossary records the SHA-256 of every CSV file it read; a pin file
(``make_pin`` / ``verify_pin``) makes later builds refuse a different snapshot,
so the term base only changes when a team updates the pin on purpose.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

POKEAPI_FILES = {
    "species": ("pokemon_species_names.csv", "pokemon_species_id"),
    "move": ("move_names.csv", "move_id"),
    "item": ("item_names.csv", "item_id"),
    "ability": ("ability_names.csv", "ability_id"),
    "type": ("type_names.csv", "type_id"),
    "nature": ("nature_names.csv", "nature_id"),
}


def validate_glossary(data: dict) -> list[dict]:
    terms = data.get("terms")
    if not isinstance(terms, list) or not terms:
        raise ValueError("Glossary needs a non-empty terms list")
    for number, term in enumerate(terms, 1):
        for field in ("source", "target"):
            if not isinstance(term.get(field), str) or not term[field].strip():
                raise ValueError(f"Glossary term {number}: {field} must be a non-empty string")
        categories = term.get("categories", [])
        if not isinstance(categories, list) or not all(isinstance(c, str) for c in categories):
            raise ValueError(f"Glossary term {number}: categories must be a list of strings")
    return terms


def load_glossary(path: str | Path) -> list[dict]:
    return validate_glossary(json.loads(Path(path).read_text(encoding="utf-8")))


def _word(term: str) -> re.Pattern[str]:
    """Whole-word pattern that treats spaces and hyphens as interchangeable.

    Official names differ between sources (``Savage Spin-Out`` in a CSV export,
    ``Savage Spin Out`` in game text), and a longer name must mask the shorter
    move contained in it (``Spin Out``). Normalizing the separators makes the
    longest-first masking work for those pairs.
    """
    parts = [part for part in re.split(r"[\s-]+", term.strip()) if part]
    body = r"[\s-]+".join(re.escape(part) for part in parts)
    return re.compile(r"(?<![\w])" + body + r"(?![\w])")


# Source notation stores line and page breaks as the two characters ``\n``,
# ``\l`` and ``\p``. For term matching they are separators, not the trailing
# letters of the previous word: in ``"teach\\nBug Bite"`` the name at the start
# of the new line must still be seen as a whole word, otherwise a shorter term
# inside it wins and the longer one never masks it.
_BREAK_ESCAPES = re.compile(r"\\[nlp]")


def _plain(text: str) -> str:
    """Canonical comparison form for a required term.

    The box breaks a name where it needs to: ``Safari-\\nZone`` and ``Poké-\\nball``
    join again into one word, while ``Prismania\\nKaufhaus`` keeps a space. The
    dex prints names in capitals (``GEIST-PKMN``, ``LEDYBAs``). Comparing raw
    strings against the glossary's ``Safari-Zone`` / ``Prismania Kaufhaus`` /
    ``Geist`` would report those as missing terms, so both sides are reduced to
    their words: a hyphen used as a line break disappears, a break becomes the
    space it replaced, padding dots vanish and case is ignored.
    """
    text = re.sub(r"-\\[nlp]", "", text)          # hyphen + break: one word
    text = _BREAK_ESCAPES.sub(" ", text)         # a plain break was a space
    text = text.replace("\\.", "")
    text = re.sub(r"\s+", " ", text)
    return text.replace("-", "").casefold()


class TermBase:
    """Pre-compiled glossary; ``missing(source, target, category)`` lists violated terms."""

    def __init__(self, terms: list[dict]) -> None:
        grouped: dict[str, list[dict]] = defaultdict(list)
        for term in validate_glossary({"terms": terms}):
            grouped[term["source"]].append(term)
        # Longest first, so "Mega Punch" masks the "Punch" inside it.
        self._sources = sorted(grouped, key=len, reverse=True)
        self._terms = grouped
        self._patterns = {source: _word(source) for source in self._sources}

    def required_terms(self, source: str, category: str | None = None) -> list[str]:
        """Human-readable ``"Glare → Schlangenblick"`` hints for the terms that apply to ``source``."""
        return [f"{term} → {' / '.join(allowed)}" for term, allowed in self.missing(source, "", category)]

    def missing(self, source: str, target: str, category: str | None = None) -> list[tuple[str, list[str]]]:
        text = _BREAK_ESCAPES.sub(" ", source)
        problems = []
        for term_source in self._sources:
            pattern = self._patterns[term_source]
            if not pattern.search(text):
                continue
            applicable = [t for t in self._terms[term_source]
                          if not t.get("categories") or category in t["categories"]]
            text = pattern.sub(lambda m: "\0" * len(m.group(0)), text)
            if not applicable:
                continue
            allowed = sorted({t["target"] for t in applicable})
            if not any(_plain(choice) in _plain(target) for choice in allowed):
                problems.append((term_source, allowed))
        return problems


def _read_names(path: Path, id_column: str) -> dict[int, dict[int, str]]:
    names: dict[int, dict[int, str]] = defaultdict(dict)
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            names[int(row[id_column])][int(row["local_language_id"])] = row["name"].strip()
    return names


def _language_id(csv_dir: Path, code: str) -> int:
    with (csv_dir / "languages.csv").open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["identifier"] == code:
                return int(row["id"])
    raise ValueError(f"Language {code!r} is not in languages.csv")


def snapshot_hashes(csv_dir: str | Path, kinds: tuple[str, ...] = tuple(POKEAPI_FILES)) -> dict[str, str]:
    """SHA-256 of every PokeAPI CSV file the builder reads (``languages.csv`` plus the present kind files)."""
    folder = Path(csv_dir)
    names = ["languages.csv"] + [POKEAPI_FILES[kind][0] for kind in kinds]
    return {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
            for name in sorted(set(names)) if (folder / name).is_file()}


def snapshot_digest(hashes: dict[str, str]) -> str:
    """One SHA-256 for the whole snapshot: over the sorted ``name  sha256`` lines."""
    lines = "".join(f"{name}  {digest}\n" for name, digest in sorted(hashes.items()))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def make_pin(hashes: dict[str, str], *, ref: str | None = None) -> dict:
    pin = {"schema_version": 1, "snapshot_sha256": snapshot_digest(hashes), "files": dict(sorted(hashes.items()))}
    if ref:
        pin["pokeapi_ref"] = ref
    return pin


def verify_pin(hashes: dict[str, str], pin: dict) -> list[str]:
    """Differences between the CSV files on disk and a pin; an empty list means the snapshot matches."""
    if pin.get("schema_version") != 1 or not isinstance(pin.get("files"), dict) or not pin["files"]:
        raise ValueError("PokeAPI pin needs schema_version 1 and a non-empty 'files' object")
    problems = []
    for name, digest in sorted(pin["files"].items()):
        if name not in hashes:
            problems.append(f"{name}: pinned but missing")
        elif hashes[name] != digest:
            problems.append(f"{name}: SHA-256 {hashes[name]} differs from pin {digest}")
    problems += [f"{name}: read but not pinned" for name in sorted(set(hashes) - set(pin["files"]))]
    if not problems and pin.get("snapshot_sha256") not in (None, snapshot_digest(hashes)):
        problems.append("snapshot_sha256 does not match the pinned files")
    return problems


def from_pokeapi_csv(csv_dir: str | Path, *, source: str = "en", target: str = "de",
                     kinds: tuple[str, ...] = tuple(POKEAPI_FILES), pin: dict | None = None) -> dict:
    """Pair PokeAPI names by id. Missing files are skipped; the result says which kinds were used.

    The result records the SHA-256 of every CSV file read, so a glossary can be traced to
    one PokeAPI snapshot. With ``pin`` the build refuses a folder whose files differ.
    """
    folder = Path(csv_dir)
    hashes = snapshot_hashes(folder, kinds)
    if pin is not None and (problems := verify_pin(hashes, pin)):
        raise ValueError("PokeAPI CSV snapshot differs from the pin: " + "; ".join(problems))
    source_id, target_id = _language_id(folder, source), _language_id(folder, target)
    terms, used = [], []
    for kind in kinds:
        filename, id_column = POKEAPI_FILES[kind]
        path = folder / filename
        if not path.is_file():
            continue
        used.append(kind)
        for _, by_language in sorted(_read_names(path, id_column).items()):
            if by_language.get(source_id) and by_language.get(target_id):
                terms.append({"source": by_language[source_id], "target": by_language[target_id], "kind": kind})
    if not terms:
        raise ValueError("No term pairs found; check the CSV folder and language codes")
    snapshot = {"files": hashes, "snapshot_sha256": snapshot_digest(hashes), "pinned": pin is not None}
    if pin is not None and pin.get("pokeapi_ref"):
        snapshot["pokeapi_ref"] = pin["pokeapi_ref"]
    return {"language": target, "source_language": source, "status": "generated",
            "note": "Built from the PokeAPI CSV export; review before enforcing.", "kinds": used,
            "pokeapi_snapshot": snapshot, "terms": terms}
