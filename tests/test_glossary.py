import json

import pytest

from glyphwerk import glossary, l10n
from glyphwerk.cli import main
from glyphwerk.profile import GameProfile

PROFILE = GameProfile.from_dict({"schema_version": 1, "profile_id": "s", "title": "S",
                                 "windows": {"msgbox_standard": {"max_line_px": 208, "max_lines": 2}}})
TERMS = [
    {"source": "Glare", "target": "Schlangenblick", "kind": "move"},
    {"source": "Punch", "target": "Schlag", "kind": "move"},
    {"source": "Mega Punch", "target": "Megahieb", "kind": "move"},
    {"source": "Psychic", "target": "Psycho", "kind": "type"},
    {"source": "Psychic", "target": "Psychokinese", "kind": "move"},
    {"source": "Bag", "target": "Beutel", "kind": "menu", "categories": ["menu"]},
]


def test_required_term_whole_words_longest_first_and_alternatives():
    base = glossary.TermBase(TERMS)
    assert base.missing("Use Glare!", "Setze Giftblick ein!") == [("Glare", ["Schlangenblick"])]
    assert base.missing("Use Glare!", "Setze Schlangenblick ein!") == []
    assert base.missing("Glaring sun", "Grelle Sonne") == []
    assert base.missing("Mega Punch hit!", "Megahieb trifft!") == []
    assert base.missing("Psychic power", "Psychokinese-Kraft") == []
    assert base.missing("Psychic power", "Geisteskraft") == [("Psychic", ["Psycho", "Psychokinese"])]


def test_categories_limit_where_a_term_applies():
    base = glossary.TermBase(TERMS)
    assert base.missing("Bag", "Tasche", "menu") == [("Bag", ["Beutel"])]
    assert base.missing("Bag", "Tasche", "dialogue") == []
    assert base.missing("Bag", "Tasche") == []


def test_catalog_check_reports_glossary_findings():
    catalog = {"schema_version": 1, "language": "de", "entries": [
        {"id": "a", "source": "Glare", "target": "Giftblick", "window": "msgbox_standard"},
        {"id": "b", "source": "Glare", "target": "Schlangenblick", "window": "msgbox_standard"},
        {"id": "c", "source": "Glare", "target": ""}]}
    findings = l10n.check_catalog(catalog, PROFILE, glossary=TERMS)
    assert [(f.id, f.code) for f in findings] == [("a", "glossary"), ("c", "untranslated")]
    assert "Schlangenblick" in findings[0].message


def test_glossary_validation():
    with pytest.raises(ValueError, match="terms"):
        glossary.validate_glossary({"terms": []})
    with pytest.raises(ValueError, match="target"):
        glossary.validate_glossary({"terms": [{"source": "Glare", "target": " "}]})
    with pytest.raises(ValueError, match="categories"):
        glossary.validate_glossary({"terms": [{"source": "a", "target": "b", "categories": "menu"}]})


def write_csv(folder, name, header, rows):
    lines = [",".join(header)] + [",".join(str(cell) for cell in row) for row in rows]
    (folder / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


def pokeapi_folder(tmp_path):
    write_csv(tmp_path, "languages.csv", ["id", "iso639", "iso3166", "identifier", "official", "order"],
              [[6, "de", "de", "de", 1, 6], [9, "en", "us", "en", 1, 9]])
    write_csv(tmp_path, "move_names.csv", ["move_id", "local_language_id", "name"],
              [[137, 9, "Glare"], [137, 6, "Schlangenblick"], [5, 9, "Mega Punch"], [5, 6, "Megahieb"], [7, 9, "Only English"]])
    write_csv(tmp_path, "pokemon_species_names.csv", ["pokemon_species_id", "local_language_id", "name", "genus"],
              [[6, 9, "Charizard", "Flame Pokemon"], [6, 6, "Glurak", "Flammen-Pokemon"]])
    return tmp_path


def test_from_pokeapi_csv_pairs_names_by_id(tmp_path):
    built = glossary.from_pokeapi_csv(pokeapi_folder(tmp_path))
    pairs = {(t["kind"], t["source"], t["target"]) for t in built["terms"]}
    assert pairs == {("move", "Mega Punch", "Megahieb"), ("move", "Glare", "Schlangenblick"),
                     ("species", "Charizard", "Glurak")}
    assert built["kinds"] == ["species", "move"] and built["status"] == "generated"
    with pytest.raises(ValueError, match="xx"):
        glossary.from_pokeapi_csv(tmp_path, target="xx")


def test_cli_build_and_enforce_glossary(tmp_path, capsys):
    folder = pokeapi_folder(tmp_path)
    out = tmp_path / "de_terms.json"
    assert main(["l10n", "glossary", "--pokeapi-csv", str(folder), "--out", str(out)]) == 0
    catalog = tmp_path / "cat.json"
    catalog.write_text(json.dumps({"schema_version": 1, "entries": [
        {"id": "m1", "source": "Charizard used Glare!", "target": "Glurak setzt Giftblick ein!",
         "window": "msgbox_standard"}]}), encoding="utf-8")
    profile = tmp_path / "p.json"
    profile.write_text(json.dumps({"schema_version": 1, "profile_id": "s", "title": "S",
                                   "windows": {"msgbox_standard": {"max_line_px": 208, "max_lines": 2}}}),
                       encoding="utf-8")
    capsys.readouterr()
    assert main(["l10n", "check", "--catalog", str(catalog), "--profile", str(profile), "--glossary", str(out)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert [f["code"] for f in report["findings"]] == ["glossary"]
    with pytest.raises(SystemExit):
        main(["l10n", "glossary", "--out", str(out)])


def test_glossary_records_the_snapshot_and_a_pin_detects_changes(tmp_path):
    folder = pokeapi_folder(tmp_path)
    built = glossary.from_pokeapi_csv(folder)
    snap = built["pokeapi_snapshot"]
    assert sorted(snap["files"]) == ["languages.csv", "move_names.csv", "pokemon_species_names.csv"]
    assert snap["snapshot_sha256"] == glossary.snapshot_digest(snap["files"]) and snap["pinned"] is False
    assert all(len(digest) == 64 for digest in snap["files"].values())

    pin = glossary.make_pin(snap["files"], ref="abc123")
    assert glossary.verify_pin(snap["files"], pin) == []
    pinned = glossary.from_pokeapi_csv(folder, pin=pin)
    assert pinned["pokeapi_snapshot"]["pinned"] is True and pinned["pokeapi_snapshot"]["pokeapi_ref"] == "abc123"
    assert pinned["terms"] == built["terms"]

    (folder / "move_names.csv").write_text("move_id,local_language_id,name\n5,9,Mega Punch\n5,6,Anders\n",
                                           encoding="utf-8")
    with pytest.raises(ValueError, match="move_names.csv: SHA-256"):
        glossary.from_pokeapi_csv(folder, pin=pin)
    write_csv(folder, "item_names.csv", ["item_id", "local_language_id", "name"], [[1, 9, "Ball"], [1, 6, "Ball"]])
    problems = glossary.verify_pin(glossary.snapshot_hashes(folder), pin)
    assert "item_names.csv: read but not pinned" in problems
    (folder / "pokemon_species_names.csv").unlink()
    assert "pokemon_species_names.csv: pinned but missing" in glossary.verify_pin(glossary.snapshot_hashes(folder), pin)


def test_pin_validation_and_digest_mismatch(tmp_path):
    hashes = glossary.snapshot_hashes(pokeapi_folder(tmp_path))
    with pytest.raises(ValueError, match="schema_version"):
        glossary.verify_pin(hashes, {"files": hashes})
    pin = glossary.make_pin(hashes)
    pin["snapshot_sha256"] = "0" * 64
    assert glossary.verify_pin(hashes, pin) == ["snapshot_sha256 does not match the pinned files"]


def test_cli_write_pin_then_build_against_it(tmp_path, capsys):
    folder = pokeapi_folder(tmp_path)
    out, pin = tmp_path / "terms.json", tmp_path / "pokeapi_pin.json"
    base = ["l10n", "glossary", "--pokeapi-csv", str(folder), "--out", str(out)]
    assert main(base + ["--write-pin", str(pin), "--pokeapi-ref", "v2-test"]) == 0
    first = json.loads(capsys.readouterr().out)
    written = json.loads(pin.read_text(encoding="utf-8"))
    assert written["pokeapi_ref"] == "v2-test" and written["snapshot_sha256"] == first["snapshot_sha256"]
    assert main(base + ["--pin", str(pin)]) == 0
    assert json.loads(capsys.readouterr().out)["pinned"] is True
    (folder / "languages.csv").write_text("id,iso639,iso3166,identifier,official,order\n9,en,us,en,1,9\n"
                                          "6,de,de,de,1,6\n", encoding="utf-8")
    assert main(base + ["--pin", str(pin)]) == 2
    assert "languages.csv: SHA-256" in capsys.readouterr().err
    assert main(base + ["--pin", str(pin), "--write-pin", str(pin)]) == 2


TERMS_FILL = [
    {"source": "Glare", "target": "Schlangenblick", "kind": "move"},
    {"source": "Psychic", "target": "Psycho", "kind": "type"},
    {"source": "Psychic", "target": "Psychokinese", "kind": "move"},
    {"source": "Bag", "target": "Beutel", "kind": "menu", "categories": ["menu"]},
]


def _fill_catalog():
    return {"schema_version": 1, "language": "de", "entries": [
        {"id": "a", "source": "Glare"},
        {"id": "b", "source": "Bag", "category": "menu"},
        {"id": "c", "source": "Bag", "category": "dialogue"},
        {"id": "d", "source": "Psychic"},
        {"id": "e", "source": "Use Glare!"},
        {"id": "f", "source": "Glare", "target": "Giftblick", "translated_by": "ana"},
    ]}


def test_fill_from_glossary_only_exact_unambiguous_categories():
    filled, report = l10n.fill_from_glossary(_fill_catalog(), TERMS_FILL)
    entries = {entry["id"]: entry for entry in filled["entries"]}
    assert entries["a"]["target"] == "Schlangenblick"
    assert entries["a"]["review"] == "ai" and entries["a"]["translated_by"] == "PokeAPI glossary"
    assert entries["b"]["target"] == "Beutel" and entries["b"]["category"] == "menu_names"
    assert "target" not in entries["c"]  # category does not match
    assert "target" not in entries["d"]  # Psychic has two targets: no guessing
    assert "target" not in entries["e"]  # not a whole-string match
    assert entries["f"]["target"] == "Giftblick"  # existing translation kept
    assert report == {"matched": 4, "filled": 2, "already_translated": 1, "ambiguous": 1,
                      "by_kind": {"menu": 1, "move": 1}}


def test_fill_from_glossary_overwrite_replaces_ai_drafts():
    filled, report = l10n.fill_from_glossary(_fill_catalog(), TERMS_FILL, overwrite=True)
    entries = {entry["id"]: entry for entry in filled["entries"]}
    assert entries["f"]["target"] == "Schlangenblick"
    assert report["already_translated"] == 0 and report["filled"] == 3


def test_cli_fill_writes_catalog(tmp_path, capsys):
    catalog = tmp_path / "cat.json"
    catalog.write_text(json.dumps(_fill_catalog()), encoding="utf-8")
    terms = tmp_path / "terms.json"
    terms.write_text(json.dumps({"language": "de", "terms": TERMS_FILL}), encoding="utf-8")
    out = tmp_path / "filled.json"

    assert main(["l10n", "fill", "--catalog", str(catalog), "--glossary", str(terms), "--out", str(out)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["filled"] == 2 and report["coverage"]["translated"] == 3
    assert json.loads(out.read_text(encoding="utf-8"))["entries"][0]["target"] == "Schlangenblick"
    with pytest.raises(SystemExit):
        main(["l10n", "fill", "--catalog", str(catalog), "--out", str(out)])


def test_fill_matches_terms_around_table_padding_and_keeps_it():
    catalog = {"schema_version": 1, "language": "de", "entries": [
        {"id": "p", "source": "  Glare "},
        {"id": "q", "source": "Glare!"},
    ]}
    filled, report = l10n.fill_from_glossary(catalog, TERMS_FILL)
    entries = {entry["id"]: entry for entry in filled["entries"]}
    assert entries["p"]["target"] == "  Schlangenblick "
    assert "target" not in entries["q"]
    assert report["matched"] == 1 and report["filled"] == 1


def test_hyphen_and_space_variants_are_the_same_term_and_mask_shorter_names():
    terms = [
        {"source": "Savage Spin-Out", "target": "Wirbelnder Insektenhieb", "kind": "move"},
        {"source": "Spin Out", "target": "Reifendrehung", "kind": "move"},
        {"source": "Never-Ending Nightmare", "target": "Ewige Nacht", "kind": "move"},
        {"source": "Nightmare", "target": "Albtraum", "kind": "move"},
    ]
    base = glossary.TermBase(terms)
    assert base.missing("Savage Spin Out", "Wirbelnder Insektenhieb") == []
    assert base.missing("Savage Spin-Out", "Wirbelnder Insektenhieb") == []
    assert base.missing("Never Ending Nightmare", "Ewige Nacht") == []
    assert base.missing("Spin Out", "Reifendrehung") == []
    assert base.missing("Use Nightmare!", "Setze Albtraum ein!") == []
    # The longer name wins: its own target is required, not the shorter move's.
    assert base.missing("Savage Spin Out", "Reifendrehung") == [
        ("Savage Spin-Out", ["Wirbelnder Insektenhieb"])]


def test_line_break_escapes_are_separators_not_letters():
    terms = [
        {"source": "Bite", "target": "Biss", "kind": "move"},
        {"source": "Bug Bite", "target": "Käferbiss", "kind": "move"},
    ]
    base = glossary.TermBase(terms)
    # "\\n" before the name must not look like the word character "n".
    assert base.missing("I can teach\\nBug Bite.", "Ich kann Käferbiss beibringen.") == []
    assert base.missing("I can teach\\pBug Bite.", "Ich kann Käferbiss beibringen.") == []
    assert base.missing("I can teach\\lBug Bite.", "Ich kann Käferbiss beibringen.") == []
    # The longer term still wins: the plural-less "Bite" alone is not enough.
    assert base.missing("I can teach\\nBug Bite.", "Ich kann Biss beibringen.") == [
        ("Bug Bite", ["Käferbiss"])]


def test_terms_split_by_a_line_break_match_on_both_sides():
    terms = [
        {"source": "Safari Zone", "target": "Safari-Zone", "kind": "place"},
        {"source": "Poké Ball", "target": "Pokéball", "kind": "item"},
    ]
    base = glossary.TermBase(terms)
    # The source breaks the name; the target hyphenates it. Both count as used.
    assert base.missing("The Safari\\nZone is awesome!", "Die Safari-\\nZone ist toll!") == []
    assert base.missing("A Poké\\nBall rolled away.", "Ein Poké-\\nball rollte weg.") == []
    # A target that never mentions the term is still reported.
    assert base.missing("The Safari\\nZone is awesome!", "Der Park ist toll!") == [
        ("Safari Zone", ["Safari-Zone"])]


def test_term_comparison_ignores_box_breaks_capitals_and_hyphens():
    terms = [
        {"source": "Prismania Kaufhaus", "target": "Prismania Kaufhaus", "kind": "location"},
        {"source": "Ghost", "target": "Geist", "kind": "type"},
        {"source": "Alomomola", "target": "Mamolida", "kind": "species"},
    ]
    terms[0]["source"] = "Celadon Dept. Store"
    base = glossary.TermBase(terms)
    # The box breaks the name without a hyphen; the term has a space.
    assert base.missing("Get your items at the Celadon Dept. Store!",
                        "Hol dir deine Items im Prismania\\nKaufhaus!") == []
    # Type names appear in capitals in the dex notation.
    assert base.missing("Works differently for the Ghost-type.",
                        "Funktioniert bei GEIST-PKMN anders.") == []
    # A different species name is still reported, capitals or not.
    assert base.missing("The membrane around Alomomola heals.",
                        "Die Schicht um MAMOLIDA heilt.") == []
    assert base.missing("The membrane around Alomomola heals.",
                        "Die Schicht um es heilt.") == [("Alomomola", ["Mamolida"])]


def test_hyphen_joining_is_indistinguishable_from_a_compound():
    """Documented limitation: ``Arena-\\nLeiter`` reads as ``Arenaleiter``.

    A line-break hyphen joins a word just like the hyphen inside ``Safari-Zone``
    or ``Poké-Ball``, so the check cannot tell the official compound from two
    words split at the line. It errs on the side of not reporting a translator
    who hyphenated a long name, which is the common, harmless case.
    """
    terms = [{"source": "Gym Leader", "target": "Arenaleiter", "kind": "character"}]
    base = glossary.TermBase(terms)
    assert base.missing("Defeat our Gym\\nLeader!", "Besiege unseren Arena-\\nLeiter!") == []
    # Two separate words with a real space are still a violation.
    assert base.missing("Defeat our Gym\\nLeader!", "Besiege unseren Arena Leiter!") == [
        ("Gym Leader", ["Arenaleiter"])]
