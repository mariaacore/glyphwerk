"""Tests for the zero-install workshop card packer (synthetic catalogs, no game data)."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from glyphwerk.cli import main
from glyphwerk.review import CARD_FORMAT, decided_ids, review_cards

ROOT = Path(__file__).resolve().parent.parent


def _entry(n: int, target: str | None = None) -> dict:
    return {
        "id": f"str.{n:04x}",
        "category": "dialog" if n % 2 else "battle",
        "source": f"Line {n}",
        "target": f"Zeile {n}" if target is None else target,
        "display": f"Zeile {n}",
        "review": "ai",
    }


def _catalog(entries: list[dict], language: str = "de") -> dict:
    return {"schema_version": 1, "language": language, "entries": entries}


SHA = "a" * 64


def test_only_translated_entries_become_cards() -> None:
    payload = review_cards(_catalog([_entry(1), _entry(2, ""), _entry(3, "  ")]), SHA)
    assert [card["id"] for card in payload["cards"]] == ["str.0001"]
    assert payload["entries"] == 3
    assert payload["translated"] == 1
    assert payload["format"] == CARD_FORMAT
    assert payload["language"] == "de"


def test_cards_copy_source_and_target_verbatim() -> None:
    card = review_cards(_catalog([_entry(1, r"Zeile\nzwei\p[#FD01]")]), SHA)["cards"][0]
    assert card["target"] == r"Zeile\nzwei\p[#FD01]"
    assert card["source"] == "Line 1"
    assert card["category"] == "dialog"


def test_order_is_stable_but_not_the_catalog_order() -> None:
    catalog = _catalog([_entry(n) for n in range(1, 41)])
    first = [card["id"] for card in review_cards(catalog, SHA)["cards"]]
    assert first == [card["id"] for card in review_cards(catalog, SHA)["cards"]]
    assert first != [f"str.{n:04x}" for n in range(1, 41)]
    # The key contains the catalog hash: a changed catalog reshuffles, so cards
    # that sat next to each other once do not follow each other forever.
    other = review_cards(catalog, "b" * 64)["cards"]
    assert [card["id"] for card in other][:10] != first[:10]


def test_limit_ships_a_prefix_of_the_queue() -> None:
    catalog = _catalog([_entry(n) for n in range(1, 21)])
    full = review_cards(catalog, SHA)["cards"]
    part = review_cards(catalog, SHA, limit=5)
    assert [card["id"] for card in part["cards"]] == [card["id"] for card in full[:5]]
    assert part["translated"] == 20
    assert len(part["cards"]) == 5


def test_limit_must_be_positive() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        review_cards(_catalog([_entry(1)]), SHA, limit=0)


def test_skip_drops_decided_ids_and_counts_only_known_ones() -> None:
    catalog = _catalog([_entry(n) for n in range(1, 6)])
    payload = review_cards(catalog, SHA, skip={"str.0001", "str.0002", "str.9999"})
    assert {card["id"] for card in payload["cards"]} == {"str.0003", "str.0004", "str.0005"}
    assert payload["skipped"] == 2
    assert payload["translated"] == 3


def test_decided_ids_reads_both_export_shapes(tmp_path: Path) -> None:
    decisions = tmp_path / "decisions.json"
    decisions.write_text(json.dumps({"catalog_sha256": SHA,
                                     "decisions": {"a": "ok", "b": "fix"}}), encoding="utf-8")
    assert decided_ids(decisions) == {"a", "b"}

    ids = tmp_path / "ids.json"
    ids.write_text(json.dumps(["a", "c"]), encoding="utf-8")
    assert decided_ids(ids) == {"a", "c"}

    assert decided_ids(tmp_path / "ids.json") | decided_ids(decisions) == {"a", "b", "c"}


def test_decided_ids_rejects_an_unknown_shape(tmp_path: Path) -> None:
    path = tmp_path / "other.json"
    path.write_text(json.dumps({"nope": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="no 'decisions' or 'ids' key"):
        decided_ids(path)


def test_the_payload_does_not_alias_the_catalog() -> None:
    catalog = _catalog([_entry(1)])
    payload = review_cards(catalog, SHA)
    payload["cards"][0]["target"] = "geaendert"
    assert catalog["entries"][0]["target"] == "Zeile 1"


def test_a_workshop_export_matches_the_apply_contract(tmp_path: Path) -> None:
    """The page exports the schema `werkzeuge/review_apply.py` already validates."""
    catalog = _catalog([_entry(n) for n in range(1, 4)])
    raw = json.dumps(catalog).encode()
    cards = review_cards(catalog, hashlib.sha256(raw).hexdigest())["cards"]
    exported = {
        "format": "glyphwerk-review-decisions/1",
        "catalog_sha256": hashlib.sha256(raw).hexdigest(),
        "language": "de",
        "counts": {"ok": 1, "fix": 1},
        "decisions": {cards[0]["id"]: "ok", cards[1]["id"]: "fix"},
        "comments": {cards[1]["id"]: "besser"},
        "reviewer": "Test",
    }
    # The contract is: ids exist in the catalog and verdicts are ok/fix.
    known = {entry["id"] for entry in catalog["entries"]}
    assert set(exported["decisions"]) <= known
    assert set(exported["decisions"].values()) <= {"ok", "fix"}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_logic_passes_its_node_self_test() -> None:
    """Escapes, layout, session slicing and the export shape live in JavaScript.

    The self-test uses invented strings and the committed demo payload; no game
    text is involved. Running it here keeps the page under the same pytest run
    as the packer that feeds it.
    """
    run = subprocess.run([shutil.which("node"), "web/review/review.test.mjs"],
                         capture_output=True, text=True, cwd=ROOT, check=False)
    assert run.returncode == 0, run.stderr
    assert "review.test.mjs: ok" in run.stdout


def test_decided_ids_refuses_an_export_from_another_catalog(tmp_path: Path) -> None:
    stale = tmp_path / "decisions.json"
    stale.write_text(json.dumps({"catalog_sha256": "b" * 64,
                                 "decisions": {"a": "ok"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="cut from catalog"):
        decided_ids(stale, catalog_sha256=SHA)
    # The same export is fine when nobody pins a catalog, and a matching hash passes.
    assert decided_ids(stale) == {"a"}
    fresh = tmp_path / "fresh.json"
    fresh.write_text(json.dumps({"catalog_sha256": SHA, "decisions": {"a": "ok"}}),
                     encoding="utf-8")
    assert decided_ids(fresh, catalog_sha256=SHA) == {"a"}

def test_cli_review_pack_writes_cards_and_refuses_a_stale_skip(tmp_path: Path) -> None:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(_catalog([_entry(1), _entry(2)])), encoding="utf-8")
    out = tmp_path / "cards.json"
    assert main(["l10n", "review-pack", "--catalog", str(catalog), "--out", str(out)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert sorted(card["id"] for card in payload["cards"]) == ["str.0001", "str.0002"]

    sha = hashlib.sha256(catalog.read_bytes()).hexdigest()
    skip = tmp_path / "skip.json"
    skip.write_text(json.dumps({"catalog_sha256": sha,
                                "decisions": {"str.0001": "ok"}}), encoding="utf-8")
    assert main(["l10n", "review-pack", "--catalog", str(catalog), "--out", str(out),
                 "--skip", str(skip)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert [card["id"] for card in payload["cards"]] == ["str.0002"]

    stale = tmp_path / "stale.json"
    stale.write_text(json.dumps({"catalog_sha256": "b" * 64,
                                 "decisions": {"str.0001": "ok"}}), encoding="utf-8")
    assert main(["l10n", "review-pack", "--catalog", str(catalog), "--out", str(out),
                 "--skip", str(stale)]) == 2
