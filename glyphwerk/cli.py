"""Unified CLI entry point for Glyphwerk (GBA)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path

from glyphwerk import (
    __version__,
    ai,
    categories,
    extract,
    glossary,
    l10n,
    l10n_build,
    language,
    onboard,
    review,
    stats,
)
from glyphwerk.bot import harness as bot_harness
from glyphwerk.codec.pcs import decode, encode
from glyphwerk.codec.width import FontWidths, lint_text
from glyphwerk.gates.gfx_pointers import check_gfx_pointers
from glyphwerk.gates.native_print import check_native_prints
from glyphwerk.gates.rom_header import check_rom_header_pointers
from glyphwerk.gates.secret_scan import scan_directory
from glyphwerk.gates.strcpy_safety import check_strcpy_safety
from glyphwerk.porter.bps import apply_bps, create_bps
from glyphwerk.porter.dex_wrap import wrap_balanced
from glyphwerk.profile import load_profile
from glyphwerk.rom.operations import apply_operations, interior_references, offset, sha256


def _cmd_encode(args: argparse.Namespace) -> int:
    raw, bad = encode(args.text, terminate=args.terminate)
    print(json.dumps({"hex": raw.hex(" ").upper(), "bytes": len(raw), "unencodable": bad}))
    return 1 if bad else 0


def _cmd_decode(args: argparse.Namespace) -> int:
    try:
        raw = bytes.fromhex(args.hex.replace(" ", ""))
    except ValueError:
        print(f"error: not valid hex: {args.hex}", file=sys.stderr)
        return 2
    print(decode(raw))
    return 0


def _cmd_width(args: argparse.Namespace) -> int:
    rep = lint_text(args.text, max_line_px=args.max_px, max_lines=args.max_lines)
    print(
        json.dumps(
            {
                "ok": rep.ok,
                "line_widths": rep.line_widths,
                "max_line_px": rep.max_line_px,
                "overflow_lines": rep.overflow_lines,
                "unencodable": rep.unencodable,
            }
        )
    )
    return 0 if rep.ok else 1


def _cmd_dex_wrap(args: argparse.Namespace) -> int:
    res = wrap_balanced(args.text, max_line_px=args.max_px, max_lines=args.max_lines)
    print(json.dumps({"ok": res.ok, "changed": res.changed, "line_widths": res.line_widths, "text": res.text}))
    return 0 if res.ok else 1


def _cmd_dex_official(args: argparse.Namespace) -> int:
    from glyphwerk import dex_official as dx
    from glyphwerk import l10n

    catalog = l10n.load_catalog(args.catalog)
    if args.max_px or args.max_lines:
        if not (args.max_px and args.max_lines):
            raise SystemExit("--max-px and --max-lines go together")
        window = dx.Window(args.max_px, args.max_lines)
    else:
        if not args.profile:
            raise SystemExit("Give --profile (window from the game profile) or --max-px and --max-lines")
        spec = load_profile(args.profile).windows.get(args.window)
        if spec is None:
            raise SystemExit(f"Window {args.window!r} is not in the profile")
        window = dx.Window(spec.limit_px, spec.max_lines)
    fonts = FontWidths.load(args.font_widths) if args.font_widths else None
    if args.check:
        findings = dx.check(catalog, window, fonts=fonts)
        for f in findings:
            print(f"{f['id']}: {f['code']}: {f['message']}")
        print(f"[gate:dex_official] findings={len(findings)} -> {'RED' if findings else 'GREEN'}")
        return 1 if findings else 0
    langs = (args.source_lang, args.target_lang)
    if args.online:
        source = dx.load_online(args.cache or ".glyphwerk-pokeapi-cache", languages=langs)
    elif args.pokeapi_csv:
        pin = json.loads(Path(args.pin).read_text(encoding="utf-8")) if args.pin else None
        source = dx.load_csv(args.pokeapi_csv, languages=langs, pin=pin)
    else:
        raise SystemExit("Give --pokeapi-csv DIR (offline, the default way) or --online")
    never = tuple(x for x in (args.never_source.split(",") if args.never_source is not None
                              else dx.DEFAULT_NEVER_SOURCE.get(args.target_lang, ())) if x)
    out, report = dx.choose(catalog, source, source_language=args.source_lang, target_language=args.target_lang,
                            window=window, never_source=never, fonts=fonts, overwrite=args.overwrite)
    if args.out:
        _out(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.report:
        rp = _out(args.report)
        rp.write_text(dx.report_markdown(report), encoding="utf-8")
        rp.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(dx.report_markdown(report))
    return 0


def _cmd_gate(args: argparse.Namespace) -> int:
    base = Path(args.base).read_bytes()
    patched = Path(args.patched).read_bytes()
    prof = load_profile(args.profile) if args.profile else None
    rc = 0

    gfx = check_gfx_pointers(base, patched)
    print(f"[gate:gfx_pointers] findings={len(gfx)} -> {'RED' if gfx else 'GREEN'}")
    if gfx:
        rc = 1

    hdr_end = prof.header_guard_end if prof else 0x200
    hdr = check_rom_header_pointers(base, patched, header_guard_end=hdr_end)
    print(f"[gate:rom_header] findings={len(hdr)} -> {'RED' if hdr else 'GREEN'}")
    if hdr:
        rc = 1

    strcpy_addr = args.strcpy_addr or (prof.strcpy_addr if prof else None)
    if strcpy_addr is not None:
        sc = check_strcpy_safety(base, patched, strcpy_addr=strcpy_addr)
        print(f"[gate:strcpy_safety] findings={len(sc)} -> {'RED' if sc else 'GREEN'}")
        if sc:
            rc = 1
    return rc


def _cmd_bps(args: argparse.Namespace) -> int:
    if args.action == "create":
        create_bps(args.base, args.second, args.out, flips_bin=args.flips_bin)
    else:
        apply_bps(args.base, args.second, args.out, flips_bin=args.flips_bin)
    print(f"OK: {args.out}")
    return 0


def _cmd_release(args: argparse.Namespace) -> int:
    from glyphwerk import release

    if args.action == "create":
        entry = release.create_release(
            args.base, args.patched, args.out_dir,
            release_id=args.id, name=args.name, version=args.version,
            language=args.language, base_label=args.base_label or "",
            project=args.project or "", notes=args.notes or "",
            released=args.released,
        )
        if args.release_json:
            fragment = release.release_json_fragment(entry, release_url=args.release_url or "")
            _out(args.release_json).write_text(
                json.dumps(fragment, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8", newline="\n",
            )
        print(json.dumps({"ok": True, "out_dir": args.out_dir, "patch": entry["patch"]["file"],
                          "patch_size": entry["patch"]["size"], "patched_sha256": entry["patched"]["sha256"]},
                         ensure_ascii=False))
        return 0
    if args.action == "verify":
        expected = args.expect_sha256
        if expected is None and args.index:
            index = release.load_index(args.index)
            slot = release._find(index, args.id, args.version)
            if slot < 0:
                raise ValueError(f"release {args.id!r} is not in {args.index}")
            expected = index["releases"][slot]["patched"]["sha256"]
        result = release.verify_release(args.base, args.patch, expected_sha256=expected)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1
    info = release.patch_header(args.patch)
    print(json.dumps({"ok": True, **info}, ensure_ascii=False))
    return 0


def _cmd_secret_scan(args: argparse.Namespace) -> int:
    findings = scan_directory(args.path, extra_banned_substrings=args.ban or ())
    for f in findings:
        print(f"RED [{f.rule}] {f.path}: {f.detail}")
    print(f"[secret-scan] path={args.path} findings={len(findings)} -> {'RED' if findings else 'GREEN'}")
    return 1 if findings else 0


def _cmd_extract(args: argparse.Namespace) -> int:
    kinds = tuple(part.strip() for part in args.pointer_kinds.split(",") if part.strip()) \
        if args.pointer_kinds else None
    result = extract.extract_file(
        args.rom,
        language=args.language,
        source_language=args.source_language,
        dedupe=not args.no_dedupe,
        min_letters=args.min_letters,
        min_core_share=args.min_core_share / 100.0,
        max_bytes=args.max_bytes,
        min_offset=args.min_offset,
        max_offset=args.max_offset,
        pointer_kinds=kinds,
        allow_inner=args.allow_inner,
        budget=args.budget,
        slot_cap=args.slot_cap,
    )
    _out(args.out).write_text(json.dumps(result.catalog, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8", newline="\n")
    if args.manifest:
        _out(args.manifest).write_text(json.dumps(result.manifest, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8", newline="\n")
    summary = result.summary()
    summary.update({"out": args.out, "manifest": args.manifest})
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def _out(path: str | Path) -> Path:
    """Return an output path whose parent directory exists.

    A command can spend minutes parsing a ROM and then fail on the last line
    only because ``reports/`` or a fresh ``--out`` directory was not created
    yet. ``--out`` is a location the caller chooses, not an input contract, so
    creating its parent is the helpful behaviour.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _write_new_text(path: Path, text: str, *, force: bool) -> None:
    mode = "w" if force else "x"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _default_profile_id(rom_path: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(rom_path).stem).strip("._-").lower()
    return f"{stem or 'rom'}_draft"


def _cmd_onboard(args: argparse.Namespace) -> int:
    rom = Path(args.rom).read_bytes()
    profile_id = args.profile_id or _default_profile_id(args.rom)
    title = args.title or f"Draft profile for {Path(args.rom).name}"
    result = onboard.draft_profile(
        rom,
        profile_id=profile_id,
        title=title,
        min_run_bytes=args.min_run_bytes,
    )
    out = Path(args.out)
    report_path = Path(args.report) if args.report else None
    if report_path is not None and report_path.resolve() == out.resolve():
        raise ValueError("--out and --report must be different files")
    targets = [out] + ([report_path] if report_path is not None else [])
    if not args.force:
        existing = [str(path) for path in targets if path.exists()]
        if existing:
            raise ValueError(f"refusing to overwrite existing file(s): {', '.join(existing)} (use --force)")
    _write_new_text(out, json.dumps(result.profile, indent=2) + "\n", force=args.force)
    if report_path is not None:
        _write_new_text(report_path, json.dumps(result.report, indent=2) + "\n", force=args.force)
    print(json.dumps({
        "ok": True,
        "profile_id": result.profile["profile_id"],
        "status": result.profile["status"],
        "out": str(out),
        "report": str(report_path) if report_path is not None else None,
        "rom_size_bytes": result.report["rom"]["size_bytes"],
        "game_code": result.report["rom"]["game_code"],
        "free_space_runs": result.report["free_space"]["runs"],
        "pcs_candidates": result.report["pcs_candidates"]["candidates"],
        "referenced_lz77_streams": result.report["lz77"]["referenced_valid_streams"],
        "xse_loadpointer_candidates": result.report["pointers"]["xse_loadpointer_candidates"],
    }))
    return 0


def _cmd_bot(args: argparse.Namespace) -> int:
    if args.action == "live":
        from glyphwerk.bot import live as bot_live

        if not args.dump:
            raise ValueError("bot live needs --dump")
        dump = bot_live.MemoryDump.load(args.dump)
        loaded = bot_live.read_live_map(dump, behavior_offset=args.behavior_offset,
                                        player_pointer=args.player_pointer)
        print(bot_live.format_map(loaded))
        if args.json:
            _out(args.json).write_text(
                json.dumps(loaded.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return 0
    if args.action == "world":
        from glyphwerk.bot import world as bot_world

        if not args.project:
            raise ValueError("bot world needs --project")
        flag_ids = {}
        if args.flag_ids:
            flag_ids = {str(k): int(v) for k, v in json.loads(
                Path(args.flag_ids).read_text(encoding="utf-8")).items()}
        loaded = bot_world.load_project(args.project, flag_ids=flag_ids)
        payload: dict = {
            "ok": True,
            "maps": len(loaded.maps),
            "npcs": len(loaded.npc_flags),
            "warps": len(loaded.warps),
            "connections": sum(len(rows) for rows in loaded.connections.values()),
            "flag_ids": len(loaded.flag_ids),
            "issues": loaded.issues,
        }
        if args.out:
            _out(args.out).write_text(
                json.dumps(loaded.to_dict(), ensure_ascii=False, indent=1) + "\n",
                encoding="utf-8",
            )
            payload["out"] = args.out
        if args.route_from and args.route_to:
            def point(text: str) -> tuple[int, int, int, int]:
                values = [int(v) for v in text.split(",")]
                if len(values) != 4:
                    raise ValueError("route points need bank,map,x,y")
                return values[0], values[1], values[2], values[3]

            graph = loaded.to_graph()
            path = graph.find_path(point(args.route_from), point(args.route_to))
            payload["route"] = None if path is None else [
                {"kind": step.kind, "direction": step.direction, "dest": list(step.dest)}
                for step in path
            ]
        print(json.dumps(payload))
        return 0

    if args.action == "coverage":
        from glyphwerk.bot import trace as bot_trace

        if not args.catalog or not args.trace:
            raise ValueError("bot coverage needs --catalog and at least one --trace")
        report = bot_trace.measure_coverage(
            bot_trace.parse_traces(args.trace),
            bot_trace._load_catalog(args.catalog),
        )
        payload = report.as_dict()
        if args.json:
            _out(args.json).write_text(
                json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                encoding="utf-8",
            )
        print(json.dumps({
            "ok": True,
            "traces": report.traces,
            "strings_seen": report.strings_seen,
            "entries_total": report.entries_total,
            "entries_covered": len(report.covered),
            "percent": round(report.percent, 2),
            "by_category": report.by_category,
            "report": args.json,
        }))
        return 0
    if not args.profile or not args.out:
        raise ValueError("bot header needs --profile and --out")
    profile = load_profile(args.profile)
    bot_harness.write_header(
        args.out,
        profile,
        out_dir=args.out_dir,
        frames=args.frames,
        seconds=args.seconds,
        start=args.start,
    )
    print(json.dumps({
        "ok": True,
        "out": args.out,
        "profile_id": profile.profile_id,
        "wram_keys": sorted(bot_harness.wram_values(profile)),
    }))
    return 0


def _read_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _cmd_operations(args: argparse.Namespace) -> int:
    base = Path(args.base).read_bytes()
    spec = _read_json(args.operations)
    if "lines" in spec:
        if args.line is None:
            raise ValueError("--line is required for a multi-line operations file")
        spec = spec["lines"][args.line]
    elif args.line is not None:
        raise ValueError("--line requires a multi-line operations file")
    profile = load_profile(args.profile) if args.profile else None
    if profile:
        profile.require_verified_rom(base)
    patched, operations = apply_operations(base, spec, header_end=profile.header_guard_end if profile else 0x200)
    decisions = _read_json(args.review)["references"] if args.review else []
    reviewed = {(offset(row["source"]), offset(row["target"])): row["classification"] for row in decisions}
    if len(reviewed) != len(decisions):
        raise ValueError("Duplicate pointer review decisions")
    hits = interior_references(patched, operations, reviewed,
                               rom_base=profile.rom_base_addr if profile else 0x08000000)
    ok = all(hit.classification in {"data", "entry"} for hit in hits)
    print(json.dumps({"ok": ok, "operations": len(operations), "output_sha256": sha256(patched),
                      "interior_references": [asdict(hit) for hit in hits]}))
    if ok and args.out:
        with _out(args.out).open("xb") as output:
            output.write(patched)
    return 0 if ok else 1


def _cmd_native_print(args: argparse.Namespace) -> int:
    findings = check_native_prints(Path(args.rom).read_bytes(), _read_json(args.plan), _read_json(args.receipt),
                                   load_profile(args.profile), Path(args.evidence_dir),
                                   fonts=FontWidths.load(args.font_widths) if args.font_widths else None)
    print(json.dumps({"ok": not findings, "findings": findings}))
    return int(bool(findings))


def _is_xliff(path: str) -> bool:
    return Path(path).suffix.lower() in {".xlf", ".xliff"}


def _cmd_l10n(args: argparse.Namespace) -> int:
    if args.action == "glossary":
        if args.pin and args.write_pin:
            raise ValueError("use either --pin (verify) or --write-pin (create), not both")
        pin = json.loads(Path(args.pin).read_text(encoding="utf-8")) if args.pin else None
        built = glossary.from_pokeapi_csv(args.pokeapi_csv, source=args.source_lang, target=args.target_lang,
                                          pin=pin)
        if args.write_pin:
            made = glossary.make_pin(built["pokeapi_snapshot"]["files"], ref=args.pokeapi_ref)
            _out(args.write_pin).write_text(json.dumps(made, indent=2) + "\n", encoding="utf-8", newline="\n")
        _out(args.out).write_text(json.dumps(built, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                                  newline="\n")
        print(json.dumps({"ok": True, "terms": len(built["terms"]), "kinds": built["kinds"],
                          "snapshot_sha256": built["pokeapi_snapshot"]["snapshot_sha256"],
                          "pinned": built["pokeapi_snapshot"]["pinned"], "out": args.out}))
        return 0
    catalog = l10n.load_catalog(args.catalog)
    if args.action == "coverage":
        if not args.by_category:
            print(json.dumps({"ok": True, "coverage": l10n.coverage(catalog)}))
            return 0
        expected = None
        if args.expected:
            expected = categories.expected_counts(json.loads(Path(args.expected).read_text(encoding="utf-8")))
        report = categories.coverage_by_category(catalog, categories.load_categories(args.categories),
                                                 game=args.game, expected=expected)
        complete = report["summary"]["complete"] == report["summary"]["categories"]
        if args.format == "markdown":
            print(categories.render_markdown(report), end="")
        else:
            print(json.dumps({"ok": complete, **report}, ensure_ascii=False))
        return int(args.strict and not complete)
    if args.action == "width":
        if not args.profile:
            raise SystemExit("l10n width needs --profile")
        report = l10n.width_audit(
            catalog,
            load_profile(args.profile),
            window=args.window,
            limit_px=args.limit_px,
            exclude_categories=tuple(args.exclude_category or ()),
            fonts=FontWidths.load(args.font_widths) if args.font_widths else None,
            worst=args.worst,
            max_lines=args.max_lines,
        )
        if args.out:
            _out(args.out).write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
            )
        print(json.dumps({
            "ok": report["ok"],
            "profile_id": report["profile_id"],
            "window": report["window"],
            "limit_px": report["limit_px"],
            "targets": report["targets"],
            "overflow_entries": report["overflow_entries"],
            "overflow_lines": report["overflow_lines"],
            "overfull_page_entries": report["overfull_page_entries"],
            "max_px": report["max_px"],
            "unknown_windows": len(report["unknown_windows"]),
            "unencodable": len(report["unencodable"]),
        }, ensure_ascii=False))
        return int(args.strict and not report["ok"])
    if args.action == "fill":
        merged, filled = l10n.fill_from_glossary(catalog, glossary.load_glossary(args.glossary),
                                                 overwrite=args.overwrite)
        _out(args.out).write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                                  newline="\n")
        print(json.dumps({"ok": True, "coverage": l10n.coverage(merged), **filled, "out": args.out},
                         ensure_ascii=False))
        return 0
    if args.action == "build":
        if not args.rom or not args.manifest or not args.out:
            raise SystemExit("l10n build needs --rom, --manifest and --out")
        decisions = _read_json(args.pointer_review)["references"] if args.pointer_review else []
        pointer_review = {(offset(row["source"]), offset(row["target"])): row["classification"] for row in decisions}
        if len(pointer_review) != len(decisions):
            raise ValueError("Duplicate pointer review decisions")
        result = l10n_build.build_rom(
            Path(args.rom).read_bytes(),
            catalog,
            json.loads(Path(args.manifest).read_text(encoding="utf-8")),
            pointer_review=pointer_review,
            strict_relocations=args.strict_relocations,
        )
        report = dict(result.report)
        report["dry_run"] = bool(args.dry_run)
        if args.report:
            _out(args.report).write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
            )
        if not args.dry_run and not result.problems:
            Path(args.out).write_bytes(result.rom)
        print(json.dumps({
            "out": args.out,
            "dry_run": bool(args.dry_run),
            "counts": report["counts"],
            "allocator": report["allocator"],
            "gates": report["gates"],
            "no_space_entries": len(report["no_space_entries"]),
            "interior_references": len(report["interior_references"]),
            "missing_relocations": len(report["missing_relocations"]),
            "problems": len(result.problems),
            "output_sha256": report["output_sha256"],
        }, ensure_ascii=False))
        for problem in result.problems[:20]:
            print("PROBLEM", problem)
        return int(bool(result.problems))
    if args.action == "export":
        writer = l10n.export_xliff if _is_xliff(args.out) else l10n.export_po
        _out(args.out).write_text(writer(catalog), encoding="utf-8", newline="\n")
        print(json.dumps({"ok": True, "entries": len(catalog["entries"]), "out": args.out}))
        return 0
    if args.action == "import":
        reader = l10n.import_xliff if _is_xliff(args.po) else l10n.import_po
        merged, findings = reader(catalog, Path(args.po).read_text(encoding="utf-8"),
                                          keep_fuzzy=args.keep_fuzzy)
        _out(args.out).write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                                  newline="\n")
        errors = [f for f in findings if f.severity == "error"]
        print(json.dumps({"ok": not errors, "coverage": l10n.coverage(merged),
                          "findings": [f.as_dict() for f in findings]}, ensure_ascii=False))
        return int(bool(errors))
    if args.action == "review":
        workshop = review.Workshop(catalog, load_profile(args.profile), args.out,
                                   fonts=FontWidths.load(args.font_widths) if args.font_widths else None,
                                   glossary=glossary.load_glossary(args.glossary) if args.glossary else None,
                                   style=review.StyleRules.load(args.style), reviewer=args.reviewer,
                                   consensus=args.consensus)
        review.serve(workshop, port=args.port, open_browser=args.open)
        return 0
    if args.action == "review-pack":
        if not args.out:
            raise SystemExit("l10n review-pack needs --out")
        skip: set[str] = set()
        catalog_sha = sha256(Path(args.catalog).read_bytes())
        for path in args.skip or ():
            skip |= review.decided_ids(path, catalog_sha256=catalog_sha)
        payload = review.review_cards(
            catalog, catalog_sha, limit=args.limit, skip=skip)
        _out(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                                  encoding="utf-8", newline="\n")
        print(json.dumps({
            "ok": True,
            "out": str(args.out),
            "cards": len(payload["cards"]),
            "translated": payload["translated"],
            "entries": payload["entries"],
            "skipped": payload["skipped"],
            "catalog_sha256": payload["catalog_sha256"],
        }, ensure_ascii=False))
        return 0
    if args.action == "stats":
        previous = json.loads(Path(args.previous).read_text(encoding="utf-8")) if args.previous else None
        result = stats.catalog_stats(catalog, load_profile(args.profile),
                                     fonts=FontWidths.load(args.font_widths) if args.font_widths else None,
                                     glossary=glossary.load_glossary(args.glossary) if args.glossary else None,
                                     previous=previous)
        stats.write_outputs(result, html_path=args.html, badge_path=args.badge, title=args.title)
        if args.out:
            _out(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                                      newline="\n")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    findings = l10n.check_catalog(catalog, load_profile(args.profile),
                                  fonts=FontWidths.load(args.font_widths) if args.font_widths else None,
                                  glossary=glossary.load_glossary(args.glossary) if args.glossary else None)
    if args.style:
        rules = review.StyleRules.load(args.style)
        findings += [f for entry in catalog["entries"]
                     for f in review.style_findings(entry["id"], entry.get("target", ""), rules)]
    errors = [f for f in findings if f.severity == "error"]
    if args.format == "github":
        for f in findings:
            level = "error" if f.severity == "error" else "warning"
            print(f"::{level} file={args.catalog},title=glyphwerk {f.code}::{f.id}: {f.message}")
    else:
        print(json.dumps({"ok": not errors, "coverage": l10n.coverage(catalog), "errors": len(errors),
                          "findings": [f.as_dict() for f in findings]}, ensure_ascii=False))
    return int(bool(errors))


def _cmd_language(args: argparse.Namespace) -> int:
    if args.action == "list":
        rows = []
        for path in sorted(Path(args.dir).glob("*.json")):
            profile = language.load_language_profile(path)
            rows.append({
                "file": path.name,
                "language_tag": profile.language_tag,
                "status": profile.status,
                "bytes_per_glyph": int(profile.encoding.get("bytes_per_glyph", 1)),
            })
        print(json.dumps({"ok": True, "profiles": rows}, ensure_ascii=False))
        return 0

    profile = language.load_language_profile(args.profile)
    if args.action == "check":
        if args.catalog:
            result = language.check_catalog(l10n.load_catalog(args.catalog), profile)
            result.update({"language_tag": profile.language_tag, "status": profile.status,
                           "usable": profile.usable})
        else:
            checks = [{"text": text, **language.check_text(text, profile).as_dict()}
                      for text in (args.text or list(profile.first_probe))]
            result = {"ok": all(check["ok"] for check in checks), "language_tag": profile.language_tag,
                      "status": profile.status, "usable": profile.usable, "checks": checks}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1

    reserved = tuple(int(value, 0) for value in profile.encoding.get("reserved_bytes", []))
    plan = language.plan_single_byte_remap(profile, reserved_bytes=reserved)
    data = plan.as_dict()
    if args.out:
        _out(args.out).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8", newline="\n")
    print(json.dumps(data, ensure_ascii=False))
    return 0 if data["ok"] else 1


def _cmd_ai(args: argparse.Namespace) -> int:
    config = ai.load_config(args.config)
    budget = ai.Budget.from_config(config, Path(args.config).resolve().parent)
    if args.action == "providers":
        rows = ai.provider_status(config, budget)
        print(json.dumps({"ok": any(r["ready"] and not r.get("quota_stop") for r in rows),
                          "roles": config.get("roles", {}), "routing": config.get("routing", {}), "providers": rows},
                         ensure_ascii=False))
        return 0
    try:
        result = ai.suggest(
            l10n.load_catalog(args.catalog), load_profile(args.profile), config, role=args.role,
            glossary=glossary.load_glossary(args.glossary) if args.glossary else None,
            ids=args.ids.split(",") if args.ids else None, limit=args.limit, batch_size=args.batch_size,
            dry_run=args.dry_run, budget=budget,
            fonts=FontWidths.load(args.font_widths) if args.font_widths else None, parallel=args.parallel,
            style=review.StyleRules.load(args.style) if args.style else None,
        )
    except ai.BudgetExceeded as exc:
        print(json.dumps({"ok": False, "stopped": str(exc), "calls": budget.calls}), file=sys.stderr)
        return 3
    if not args.dry_run:
        _out(args.out).write_text(json.dumps(result.catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                                  newline="\n")
    by_provider: dict[str, int] = {}
    for provider in result.provenance.values():
        by_provider[provider] = by_provider.get(provider, 0) + 1
    print(json.dumps({"ok": not result.rejected, "dry_run": args.dry_run, "batches": result.planned_batches,
                      "calls": result.calls, "prompt_chars": result.prompt_chars, "accepted": len(result.accepted),
                      "accepted_by_provider": by_provider, "usage": result.usage,
                      "rejected": result.rejected, "coverage": l10n.coverage(result.catalog)}, ensure_ascii=False))
    return int(bool(result.rejected))


def _cmd_atlas(args: argparse.Namespace) -> int:
    import sqlite3

    from glyphwerk import atlas

    try:
        if args.action == "init":
            atlas.init(args.atlas, project=args.project, name=args.name or args.project,
                       target_language=args.target_language, source_language=args.source_language,
                       base_game=args.base_game, profile=args.profile,
                       player_gender_choice=args.player_gender_choice).close()
            print(f"[atlas] created {args.atlas} (schema {atlas.SCHEMA_VERSION}, project {args.project})")
            return 0
        if args.action == "query":
            conn = atlas.connect(args.atlas, readonly=True)
            result = atlas.stats(conn) if args.stats or not args.sql else atlas.query(conn, args.sql)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "check":
            conn = atlas.connect(args.atlas, readonly=True)
            words = Path(args.gendered_words).read_text(encoding="utf-8").splitlines() if args.gendered_words else ()
            result = atlas.check(conn, atlas.project_id(conn, args.project_ref), words)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if result["player_gender_choice"] and not result["pronoun_lock_checked"]:
                print("[atlas] WARNING: the player picks a gender but no --gendered-words list was given",
                      file=sys.stderr)
            return 1 if result["missing_context"] or result["pronoun_lock"] else 0
        conn = atlas.connect(args.atlas)
        project = atlas.project_id(conn, args.project_ref)
        kind, path = args.kind, Path(args.file)
        if kind == "rom":
            rid = atlas.import_rom(conn, project, path.read_bytes(), label=args.label, role=args.role,
                                   parent=args.parent, source_name=path.name)
            result = {"rom_id": rid, "label": args.label}
        elif kind == "catalog":
            manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8")) if args.manifest else None
            result = atlas.import_catalog(conn, project, args.rom, json.loads(path.read_text(encoding="utf-8")),
                                          manifest, origin=args.origin)
        elif kind == "operations":
            result = atlas.import_operations(conn, project, path.read_bytes(), name=path.name, position=args.position)
        else:
            with path.open(encoding="utf-8") as handle:
                result = atlas.import_jsonl(conn, project, handle, source_name=path.name)
        print(f"[atlas] import {kind} {path.name}: {json.dumps(result, sort_keys=True)}")
        return 0
    except (atlas.AtlasError, OSError, json.JSONDecodeError, sqlite3.Error) as exc:
        print(f"[atlas] ERROR: {exc}", file=sys.stderr)
        return 1


def _cmd_studio(args: argparse.Namespace) -> int:
    import sqlite3

    from glyphwerk import glossary as glossary_mod
    from glyphwerk import review, studio
    from glyphwerk.atlas import AtlasError
    from glyphwerk.studio import server

    try:
        if args.action == "import":
            result = studio.core.import_rom_texts(
                args.atlas, Path(args.rom).read_bytes(), label=args.label, role=args.role, parent=args.parent,
                project=args.project, name=args.name, target_language=args.target_language,
                source_language=args.source_language, profile=args.project_profile, source_name=Path(args.rom).name)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        profile = load_profile(args.profile) if getattr(args, "profile", None) else None
        work = studio.Studio(
            args.atlas, rom=args.rom_label, user=args.user, project=args.project, profile=profile,
            fonts=FontWidths.load(args.font_widths) if getattr(args, "font_widths", None) else None,
            glossary=glossary_mod.load_glossary(args.glossary) if getattr(args, "glossary", None) else None,
            style=review.StyleRules.load(getattr(args, "style", None)),
            default_window=getattr(args, "default_window", None))
        if args.action == "receive":
            print(json.dumps(work.import_exchange(studio.load_package(args.package), name=Path(args.package).name)))
            return 0
        exports = server.Exports(args.exports, getattr(args, "rom", None))
        if args.action == "export":
            print(json.dumps(exports.write(work, args.kind, args.scope), ensure_ascii=False))
            return 0
        server.serve(work, exports, port=args.port, open_browser=args.open)
        return 0
    except (studio.StudioError, AtlasError, OSError, json.JSONDecodeError, sqlite3.Error) as exc:
        print(f"[studio] ERROR: {exc}", file=sys.stderr)
        return 1


def _cmd_gfx(args: argparse.Namespace) -> int:
    if args.action == "font-lint":
        from glyphwerk.gfx.font_lint import lint_2bpp_font_table

        def _parse_int_list(raw: str | None) -> tuple[int, ...]:
            if not raw:
                return ()
            return tuple(int(part.strip(), 0) for part in raw.split(",") if part.strip())

        rom_bytes = Path(args.rom).read_bytes()
        table_offset = int(str(args.table_offset), 0)
        codepoints = _parse_int_list(args.codepoints)
        if not codepoints:
            raise ValueError("gfx font-lint needs at least one codepoint in --codepoints")
        top_rows = _parse_int_list(args.forbidden_top_rows)
        bottom_rows = _parse_int_list(args.forbidden_bottom_rows)
        findings = lint_2bpp_font_table(
            rom_bytes,
            table_offset,
            codepoints=codepoints,
            glyph_stride=args.glyph_stride,
            forbidden_top_rows=top_rows,
            forbidden_bottom_rows=bottom_rows,
        )
        payload = {
            "ok": not findings,
            "table_offset": f"0x{table_offset:X}",
            "checked_codepoints": len(codepoints),
            "findings": [asdict(f) for f in findings],
        }
        if args.report:
            Path(args.report).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
        print(json.dumps(payload, ensure_ascii=False))
        return 0 if not findings else 1

    from glyphwerk.gfx import asset as gfx_asset
    from glyphwerk.gfx.png import IndexedImage, read_png, write_png

    if args.action == "obj-frames":
        import hashlib

        from glyphwerk.gfx.objframes import scan, summarize

        rom = Path(args.rom).read_bytes()
        tables = scan(rom, min_frames=args.min_frames)
        biggest = sorted(tables, key=lambda t: t.bytes, reverse=True)
        data = {
            "schema_version": 1,
            "note": "uncompressed OBJ frame tables (pointer, byte size, index); offsets "
                    "and counts only, no ROM bytes",
            "rom_sha256": hashlib.sha256(rom).hexdigest(),
            "min_frames": args.min_frames,
            **summarize(tables),
            "biggest": [
                {"offset": f"0x{t.offset:X}", "frames": t.frames,
                 "bytes": t.bytes, "tiles_4bpp": t.tiles_4bpp}
                for t in biggest[:args.top]
            ],
        }
        if args.report:
            Path(args.report).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                                         encoding="utf-8")
        print(json.dumps(data))
        return 0

    if args.action == "inventory":
        import hashlib

        from glyphwerk.gfx.inventory import SizeWindow, scan, summarize

        data_bytes = Path(args.rom).read_bytes()
        window = None
        if args.window:
            low, high = (int(v, 0) for v in re.split("[:,]", args.window))
            window = SizeWindow(low, high)
        data = summarize(
            scan(data_bytes),
            window=window,
            min_tiles_for_word=args.min_tiles,
            top=args.top,
        )
        data["rom_sha256"] = hashlib.sha256(data_bytes).hexdigest()
        data["rom_size"] = len(data_bytes)
        if args.out:
            Path(args.out).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                                      encoding="utf-8")
        printed = {k: data[k] for k in ("ok", "referenced_lz77_assets", "pointer_sites",
                                        "size_buckets")}
        if "window" in data:
            printed["window"] = {k: v for k, v in data["window"].items()
                                 if k != "outside_offsets"}
        if args.out:
            printed["out"] = args.out
        print(json.dumps(printed))
        return 0

    if args.action == "stripfont":
        from glyphwerk.gfx.stripfont import Strip, build_font, render

        image = read_png(Path(args.png).read_bytes())
        x, y, width, height = (int(v) for v in args.box.split(","))
        strip = Strip.from_image(image, x, y, width, height, background=args.background)
        rows = tuple(int(v) for v in args.rows.split(":")) if args.rows else None
        positions = ([int(v) for v in args.positions.split(",")]
                     if args.positions else None)
        font = build_font(strip, args.text, rows=rows, positions=positions)
        new_text = args.new_text or args.text
        missing = font.missing(new_text)
        if missing:
            raise ValueError(f"no glyph for {''.join(missing)!r} in {args.text!r}")
        patch = render(font, new_text, width=strip.width, height=strip.height)
        pixels = bytearray(image.pixels)
        for dx, column in enumerate(patch):
            for dy, value in enumerate(column):
                pixels[(y + dy) * image.width + x + dx] = value
        out = IndexedImage(image.width, image.height, bytes(pixels), image.palette)
        Path(args.out).write_bytes(write_png(out))
        print(json.dumps({
            "ok": True, "out": args.out, "text": new_text,
            "glyphs": len(font.glyphs), "top": font.top, "height": font.height,
            "shades": list(font.shades), "space": font.space, "start": font.start,
            "advance_px": font.measure(new_text), "strip_px": strip.width,
            "fits": font.start + font.measure(new_text) <= strip.width,
        }))
        return 0

    if args.action == "stripfont-batch":
        from glyphwerk.gfx import labelbatch

        jobs = labelbatch.load_manifest(args.manifest)
        results = labelbatch.run(jobs, dry_run=args.dry_run)
        data = labelbatch.report(results)
        data["dry_run"] = bool(args.dry_run)
        if args.report:
            _out(args.report).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                                         encoding="utf-8")
        print(json.dumps(data))
        return 0

    if args.action == "stripfont-scan":
        from glyphwerk.gfx.stripfont import guess_background, scan_strips

        image = read_png(Path(args.png).read_bytes())
        background = guess_background(image) if args.auto_background else args.background
        candidates = scan_strips(
            image,
            background=background,
            min_height=args.min_height,
            max_height=args.max_height,
            min_runs=args.min_runs,
            row_gap=args.row_gap,
        )
        data = {
            "ok": True,
            "png": args.png,
            "size": [image.width, image.height],
            "background": background,
            "candidates": [
                {"box": c.box, "width": c.width, "height": c.height,
                 "runs": c.runs, "ink_pixels": c.ink_pixels,
                 "fill": round(c.fill, 4)}
                for c in candidates
            ],
        }
        if args.report:
            _out(args.report).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                                         encoding="utf-8")
        print(json.dumps(data))
        return 0

    if args.action == "label":
        sheet_w, sheet_h = (int(v) for v in args.cell.lower().split("x"))
        sheet = gfx_asset.FontSheet(read_png(Path(args.font_sheet).read_bytes()), sheet_w, sheet_h,
                                    background=args.sheet_background)
        box = tuple(int(v) for v in args.box.split(","))
        if len(box) != 4:
            raise ValueError("--box needs x,y,w,h")
        colours = {int(a): int(b) for a, b in (pair.split(":") for pair in args.map.split(","))} if args.map else None
        image = gfx_asset.render_label(read_png(Path(args.png).read_bytes()), args.text, box, sheet,
                                       FontWidths.load(args.font_widths) if args.font_widths else FontWidths.load(),
                                       align=args.align, colours=colours,
                                       background=None if args.keep_background else args.background)
        Path(args.out).write_bytes(write_png(image))
        print(json.dumps({"ok": True, "out": args.out}))
        return 0
    rom = Path(args.rom).read_bytes()
    manifest, assets = gfx_asset.load_manifest(args.manifest)
    if manifest.get("rom_sha256") and manifest["rom_sha256"] != gfx_asset._sha(rom):
        raise ValueError("ROM does not match the manifest's rom_sha256")
    if args.action == "describe":
        rows = [gfx_asset.describe(rom, a) for a in assets.values()]
        print(json.dumps({"ok": all(r["pointers_ok"] for r in rows), "assets": rows}, ensure_ascii=False))
        return int(not all(r["pointers_ok"] for r in rows))
    if args.name not in assets:
        raise ValueError(f"Unknown asset {args.name!r}")
    item = assets[args.name]
    if args.action == "export":
        Path(args.out).write_bytes(write_png(gfx_asset.export_image(rom, item)))
        print(json.dumps({"ok": True, "asset": item.name, "out": args.out}))
        return 0
    target = int(args.relocate_to, 0) if args.relocate_to else None
    ops = gfx_asset.import_image(rom, item, read_png(Path(args.png).read_bytes()), relocate_to=target)
    if not ops:
        print(json.dumps({"ok": True, "asset": item.name, "ops": 0, "note": "no change"}))
        return 0
    spec = gfx_asset.operations_file(rom, ops)
    _out(args.out).write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"ok": True, "asset": item.name, "ops": len(ops), "out": args.out,
                      "output_sha256": spec["output_sha256"]}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="glyphwerk", description=f"Glyphwerk GBA Toolkit v{__version__}")
    p.add_argument("--version", action="version", version=f"glyphwerk {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    pe = sub.add_parser("encode", help="Encode source notation into Gen-3 PCS hex bytes")
    pe.add_argument("text")
    pe.add_argument("--terminate", action="store_true")
    pe.set_defaults(func=_cmd_encode)

    pd = sub.add_parser("decode", help="Decode Gen-3 PCS hex bytes to source notation")
    pd.add_argument("hex")
    pd.set_defaults(func=_cmd_decode)

    pw = sub.add_parser("width", help="Measure line pixel widths and check overflow")
    pw.add_argument("text")
    pw.add_argument("--max-px", type=int, default=208)
    pw.add_argument("--max-lines", type=int, default=None)
    pw.set_defaults(func=_cmd_width)

    px = sub.add_parser("dex-wrap", help="Rewrap text into balanced N lines <= max-px")
    px.add_argument("text")
    px.add_argument("--max-px", type=int, default=230)
    px.add_argument("--max-lines", type=int, default=3)
    px.set_defaults(func=_cmd_dex_wrap)

    pdo = sub.add_parser("dex-official", help="Fill Pokédex texts with official PokeAPI texts that fit the window")
    pdo.add_argument("--catalog", required=True, help="catalog JSON with the Pokédex texts as source")
    pdo.add_argument("--pokeapi-csv", help="folder with the PokeAPI CSV export (offline, the default way)")
    pdo.add_argument("--pin", help="pin JSON {files: {name: sha256}}; refuse a different CSV snapshot")
    pdo.add_argument("--online", action="store_true", help="read the PokeAPI REST API instead (cached per species)")
    pdo.add_argument("--cache", help="--online: cache folder (default .glyphwerk-pokeapi-cache)")
    pdo.add_argument("--source-lang", default="en", help="PokeAPI language of the catalog source (default en)")
    pdo.add_argument("--target-lang", default="de", help="PokeAPI language of the target (default de)")
    pdo.add_argument("--never-source", help="comma-separated versions never used (default for de: gold,silver,crystal)")
    pdo.add_argument("--profile", help="game profile; the window comes from it")
    pdo.add_argument("--window", default="pokedex_entry", help="profile window (default pokedex_entry)")
    pdo.add_argument("--max-px", type=int, help="window width in pixels instead of a profile")
    pdo.add_argument("--max-lines", type=int, help="window line count instead of a profile")
    pdo.add_argument("--font-widths", help="glyph advances of the game font (default: FireRed font)")
    pdo.add_argument("--overwrite", action="store_true", help="also replace targets that are already set")
    pdo.add_argument("--out", help="catalog JSON to write (game text: keep it private)")
    pdo.add_argument("--report", help="report Markdown to write; a .json with the same name is written too")
    pdo.add_argument("--check", action="store_true", help="gate: check a filled catalog, exit 1 on findings")
    pdo.set_defaults(func=_cmd_dex_official)

    pg = sub.add_parser("gate", help="Run binary safety gates comparing base and patched ROM")
    pg.add_argument("--base", required=True)
    pg.add_argument("--patched", required=True)
    pg.add_argument("--profile", default=None)
    pg.add_argument("--strcpy-addr", type=lambda s: int(s, 0), default=None)
    pg.set_defaults(func=_cmd_gate)

    pb = sub.add_parser("bps", help="Create or apply a BPS patch (pure Python, optional Flips)")
    pb.add_argument("action", choices=["create", "apply"])
    pb.add_argument("base")
    pb.add_argument("second", help="patched ROM (create) or .bps patch (apply)")
    pb.add_argument("out")
    pb.add_argument("--flips-bin", default=None)
    pb.set_defaults(func=_cmd_bps)

    prel = sub.add_parser("release", help="Package a translation as a BPS patch and a patcher index")
    prel.add_argument("action", choices=["create", "verify", "info"])
    prel.add_argument("--base", help="create/verify: base ROM the player owns")
    prel.add_argument("--patched", help="create: translated ROM to diff against the base")
    prel.add_argument("--out-dir", help="create: directory for the patch and index.json")
    prel.add_argument("--id", help="create/verify: stable release id, e.g. radicalred_v41_de")
    prel.add_argument("--name", help="create: display name for the web patcher")
    prel.add_argument("--version", default="1.0.0", help="release version (default: 1.0.0)")
    prel.add_argument("--language", default="de", help="target language code (default: de)")
    prel.add_argument("--base-label", help="create: what base file the player must own")
    prel.add_argument("--project", help="create: project slug, e.g. radicalred-de or unbound-de")
    prel.add_argument("--release-json", help="create: also write a flat release.json fragment")
    prel.add_argument("--release-url", help="create: optional release page URL for the fragment")
    prel.add_argument("--notes", help="create: short release notes")
    prel.add_argument("--released", help="create: optional release date, YYYY-MM-DD")
    prel.add_argument("--patch", help="verify/info: .bps file")
    prel.add_argument("--index", help="verify: index.json to read the expected hash from")
    prel.add_argument("--expect-sha256", help="verify: expected SHA-256 of the patched ROM")
    prel.set_defaults(func=_cmd_release)

    ps = sub.add_parser("secret-scan", help="Scan directory for ROMs, secrets, and private paths")
    ps.add_argument("path", default=".", nargs="?")
    ps.add_argument("--ban", action="append", default=[])
    ps.set_defaults(func=_cmd_secret_scan)

    pext = sub.add_parser("extract", help="Extract pointer-referenced PCS text into a private catalog")
    pext.add_argument("rom")
    pext.add_argument("--out", help="catalog JSON to write (keep it out of public repositories)")
    pext.add_argument("--manifest", help="pointer-site manifest JSON to write alongside the catalog")
    pext.add_argument("--language", default="de", help="catalog target language")
    pext.add_argument("--source-language", default="en", help="catalog source language")
    pext.add_argument("--min-letters", type=int, default=3, help="require this many letters (default: 3)")
    pext.add_argument("--min-core-share", type=float, default=70.0,
                      help="minimum percent of core text bytes (default: 70)")
    pext.add_argument("--max-bytes", type=int, default=512,
                      help="maximum bytes per string including terminator (default: 512)")
    pext.add_argument("--min-offset", type=lambda s: int(s, 0), default=0,
                      help="only pointer targets at or above this ROM offset")
    pext.add_argument("--max-offset", type=lambda s: int(s, 0), default=None,
                      help="only pointer targets below this ROM offset")
    pext.add_argument("--pointer-kinds", help="comma-separated subset of: " + ", ".join(extract.POINTER_KINDS))
    pext.add_argument("--allow-inner", action="store_true",
                      help="also keep targets that start inside another string (review them manually)")
    pext.add_argument("--budget", choices=["source", "slot"], default="source",
                      help="source: original bytes only; slot: also zero padding up to the next string")
    pext.add_argument("--slot-cap", type=int, default=255,
                      help="slot budget: maximum bytes to claim (default: 255)")
    pext.add_argument("--no-dedupe", action="store_true", help="keep one entry per pointer target")
    pext.set_defaults(func=_cmd_extract)
    poa = sub.add_parser("onboard", help="Draft a planning profile and count-only discovery report from a ROM")
    poa.add_argument("--rom", required=True, help="ROM to scan locally; it is never copied or written into the outputs")
    poa.add_argument("--out", required=True, help="planning profile JSON to write")
    poa.add_argument("--report", help="optional discovery report JSON with counts only")
    poa.add_argument("--profile-id", help="profile identifier (default: <rom-stem>_draft)")
    poa.add_argument("--title", help="human-readable profile title")
    poa.add_argument("--min-run-bytes", type=int, default=64, help="minimum free 0xFF run to count (default: 64)")
    poa.add_argument("--force", action="store_true", help="overwrite existing output files")
    poa.set_defaults(func=_cmd_onboard)
    pbot = sub.add_parser("bot", help="Generate the mGBA harness header or measure text coverage")
    pbot.add_argument("action", choices=["header", "coverage", "world", "live"])
    pbot.add_argument("--profile", help="game profile JSON (bot header)")
    pbot.add_argument("--out", help="Lua header file to write (bot header)")
    pbot.add_argument("--out-dir", default="bot-out/", help="BOT_OUT directory, with a trailing slash")
    pbot.add_argument("--frames", type=int, default=18000, help="frame limit for the harness")
    pbot.add_argument("--seconds", type=int, default=300, help="wall-clock limit for the harness")
    pbot.add_argument("--start", help="optional savestate path for BOT_START")
    pbot.add_argument("--catalog", help="localization catalog JSON (bot coverage)")
    pbot.add_argument("--trace", action="append", help="TSV trace to read; repeatable (bot coverage)")
    pbot.add_argument("--json", help="write the full coverage report here (bot coverage)")
    pbot.add_argument("--project", help="Porymap project directory (bot world)")
    pbot.add_argument("--flag-ids", help="JSON mapping FLAG_NAME to numeric id (bot world)")
    pbot.add_argument("--route-from", help="bot world: bank,map,x,y")
    pbot.add_argument("--route-to", help="bot world: bank,map,x,y")
    pbot.add_argument("--dump", help="memory dump prefix (bot live): <prefix>_ROM/_EWRAM/_IWRAM.bin")
    pbot.add_argument("--behavior-offset", type=lambda s: int(s, 0),
                      default=0x14, help="tileset offset of the behaviour table (default: 0x14 CFRU)")
    pbot.add_argument("--player-pointer", type=lambda s: None if s.lower() == "none" else int(s, 0),
                      default=0x03005008,
                      help="IWRAM slot with the SaveBlock1 pointer (default: 0x03005008 FireRed/CFRU; 'none' to skip)")
    pbot.set_defaults(func=_cmd_bot)

    po = sub.add_parser("operations", help="Check a SHA-pinned in-place operation file and its interior references")
    po.add_argument("--base", required=True)
    po.add_argument("--operations", required=True)
    po.add_argument("--line")
    po.add_argument("--profile")
    po.add_argument("--review", help="JSON decisions binding exact pointer source, target and classification")
    po.add_argument("--out", help="Create a new ROM only after passing the guard and reference checks")
    po.set_defaults(func=_cmd_operations)

    pn = sub.add_parser("native-print", help="Check a native printer trace, pixel limits and screenshot receipts")
    pn.add_argument("--rom", required=True)
    pn.add_argument("--profile", required=True)
    pn.add_argument("--plan", required=True)
    pn.add_argument("--receipt", required=True)
    pn.add_argument("--evidence-dir", required=True)
    pn.add_argument("--font-widths", help="Glyph advances for the selected game's font")
    pn.set_defaults(func=_cmd_native_print)

    pl = sub.add_parser("l10n", help="Exchange translations as gettext PO and check them against the game")
    pl.add_argument("action", choices=["export", "import", "check", "glossary", "fill", "stats", "review",
                                       "review-pack", "coverage", "width", "build"])
    pl.add_argument("--catalog", help="Translation catalog JSON (see docs/LOCALIZATION_PIPELINE.md)")
    pl.add_argument("--glossary", help="check/fill: term base JSON; translations must use its target terms")
    pl.add_argument("--pokeapi-csv", help="glossary: folder with the PokeAPI CSV export (data/v2/csv)")
    pl.add_argument("--source-lang", default="en", help="glossary: PokeAPI language identifier of the source")
    pl.add_argument("--target-lang", default="de", help="glossary: PokeAPI language identifier of the target")
    pl.add_argument("--pin", help="glossary: pin JSON; refuse CSV files whose SHA-256 differs")
    pl.add_argument("--write-pin", help="glossary: write a pin JSON for the CSV files read now")
    pl.add_argument("--pokeapi-ref", help="glossary: label stored in a new pin, e.g. the PokeAPI commit")
    pl.add_argument("--rom", help="build: base ROM to patch")
    pl.add_argument("--manifest", help="build: pointer-site manifest from glyphwerk extract")
    pl.add_argument("--report", help="build: build report JSON to write")
    pl.add_argument("--dry-run", action="store_true", help="build: analyse and verify, write no ROM")
    pl.add_argument("--pointer-review", help="build: JSON with reviewed interior references "
                                             "(same format as operations --review); only 'data' passes")
    pl.add_argument("--strict-relocations", action="store_true",
                    help="build: fail when a skipped reader site (header, table base) keeps the source text")
    pl.add_argument("--out", help="export: .po or .xlf/.xliff (XLIFF 2.0) to write; import: merged catalog JSON; "
                                   "stats: stats JSON; width: audit report JSON; build: patched ROM")
    pl.add_argument("--po", "--in", dest="po", help="import: translated .po or .xlf/.xliff file")
    pl.add_argument("--keep-fuzzy", action="store_true", help="import: also take fuzzy translations")
    pl.add_argument("--overwrite", action="store_true", help="fill: also replace existing targets")
    pl.add_argument("--profile", help="check: game profile JSON")
    pl.add_argument("--font-widths", help="check: glyph advances for the selected game's font")
    pl.add_argument("--format", choices=["json", "github", "markdown"], default="json",
                    help="check: json or github; coverage: json or markdown")
    pl.add_argument("--by-category", action="store_true",
                    help="coverage: status per text category (missing, incomplete, complete)")
    pl.add_argument("--categories", help="coverage: category list JSON (default: the bundled Gen-3 list)")
    pl.add_argument("--game", help="coverage: only categories of this engine family (frlg, rse, expanded)")
    pl.add_argument("--expected", help="coverage: expected counts {category: n} or a reference catalog JSON")
    pl.add_argument("--strict", action="store_true",
                    help="coverage: exit 1 unless every category is complete; width: exit 1 on findings")
    pl.add_argument("--window", help="width: default window for entries without a window field")
    pl.add_argument("--limit-px", type=int, help="width: override the usable line width for every entry")
    pl.add_argument("--max-lines", type=int,
                    help="width: override the window's line limit for every entry")
    pl.add_argument("--exclude-category", action="append", metavar="NAME",
                    help="width: skip entries of this category (repeatable)")
    pl.add_argument("--worst", type=int, default=25, help="width: how many of the widest entries to list")
    pl.add_argument("--html", help="stats: write a static HTML progress report")
    pl.add_argument("--badge", help="stats: write a shields.io endpoint JSON (translated percent)")
    pl.add_argument("--previous", help="stats: earlier stats JSON; the report shows the change since then")
    pl.add_argument("--title", default="Translation progress", help="stats: report title")
    pl.add_argument("--style", help="check/review: team style rules JSON (sentence length, avoid, prefer)")
    pl.add_argument("--reviewer", default="reviewer", help="review: your name, recorded in reviewed_by")
    pl.add_argument("--consensus", type=int, default=1, help="review: approvals needed before review: ai is cleared")
    pl.add_argument("--limit", type=int,
                    help="review-pack: ship only the first N cards of the shuffled queue")
    pl.add_argument("--skip", type=Path, action="append", metavar="JSON",
                    help="review-pack: export/list of ids already decided (repeatable)")
    pl.add_argument("--port", type=int, default=8765, help="review: local port (binds 127.0.0.1 only)")
    pl.add_argument("--open", action="store_true", help="review: open the browser")
    pl.set_defaults(func=_cmd_l10n)

    pg = sub.add_parser("gfx", help="Graphics: manifest, indexed PNG round trip, labels in the game font")
    pg.add_argument("action", choices=["describe", "export", "import", "label", "stripfont",
                                       "stripfont-batch", "stripfont-scan", "font-lint",
                                       "obj-frames", "inventory"])
    pg.add_argument("--rom", help="describe/export/import/font-lint/obj-frames/inventory: the ROM the manifest or report is made for")
    pg.add_argument("--manifest", help="describe/export/import: asset manifest JSON")
    pg.add_argument("--name", help="export/import: asset name")
    pg.add_argument("--png", help="import: edited indexed PNG; label: image to write into")
    pg.add_argument("--out", help="export/label: PNG to write; import: operations JSON to write")
    pg.add_argument("--relocate-to", help="import: free FF offset for a grown LZ77 block (pointers are rewritten)")
    pg.add_argument("--font-sheet", help="label: indexed PNG with glyphs in PCS order, 16 cells per row")
    pg.add_argument("--cell", default="16x16", help="label: glyph cell size WxH (default 16x16)")
    pg.add_argument("--sheet-background", type=int, default=0, help="label: transparent index on the sheet")
    pg.add_argument("--font-widths", help="label: glyph advances (default FireRed widths)")
    pg.add_argument("--text", help="label: plain text to set")
    pg.add_argument("--box", help="label: x,y,w,h in pixels")
    pg.add_argument("--align", choices=["left", "center", "right"], default="left")
    pg.add_argument("--map", help="label: sheet index to image index, e.g. 1:3,2:4 (text, shadow)")
    pg.add_argument("--background", type=int, default=0,
                    help="label/scan: palette index treated as empty (default 0)")
    pg.add_argument("--keep-background", action="store_true", help="label: draw over the existing pixels")
    pg.add_argument("--new-text", help="stripfont: replacement text (default: the known text)")
    pg.add_argument("--rows", help="stripfont: ink band y0:y1 when the strip has a frame")
    pg.add_argument("--positions", help="stripfont: comma-separated left edge of every glyph")
    pg.add_argument("--report", help="stripfont-batch/-scan: JSON report to write")
    pg.add_argument("--dry-run", action="store_true",
                    help="stripfont-batch: validate and report without writing PNGs")
    pg.add_argument("--min-height", type=int, default=5,
                    help="stripfont-scan: shortest ink band to report (default 5 rows)")
    pg.add_argument("--max-height", type=int,
                    help="stripfont-scan: longest ink band to report (default: image height)")
    pg.add_argument("--min-runs", type=int, default=1,
                    help="stripfont-scan: minimum separated ink runs per band (default 1)")
    pg.add_argument("--row-gap", type=int, default=1,
                    help="stripfont-scan: blank rows still counted inside one band (default 1)")
    pg.add_argument("--auto-background", action="store_true",
                    help="stripfont-scan: use the most common palette index as background")
    pg.add_argument("--table-offset", help="font-lint: ROM offset of the 2bpp font table (hex or dec)")
    pg.add_argument("--codepoints", help="font-lint: comma-separated codepoints to inspect (hex or dec)")
    pg.add_argument("--glyph-stride", type=int, default=64,
                    help="font-lint: bytes per 16x16 glyph entry (default: 64)")
    pg.add_argument("--forbidden-top-rows", default="0",
                    help="font-lint: comma-separated top rows that must stay empty (default: 0)")
    pg.add_argument("--forbidden-bottom-rows", default="",
                    help="font-lint: comma-separated bottom rows that must stay empty (default: none)")
    pg.add_argument("--min-frames", type=int, default=3,
                    help="obj-frames: entries a run needs to count as a table (default 3)")
    pg.add_argument("--window", help="inventory: MIN:MAX unpacked size a renderer looked at (default: all)")
    pg.add_argument("--min-tiles", type=int, default=3,
                    help="inventory: tiles a missed stream needs to hold a word (default: 3)")
    pg.add_argument("--top", type=int, default=10,
                    help="obj-frames: biggest tables to list; inventory: busiest streams to list (default 10)")
    pg.set_defaults(func=_cmd_gfx)

    plang = sub.add_parser("language", help="Check target alphabets and plan one-byte remaps")
    plang.add_argument("action", choices=["list", "check", "plan"])
    plang.add_argument("--profile", help="language profile JSON under profiles/languages/")
    plang.add_argument("--dir", default="profiles/languages", help="list: directory of language profiles")
    plang.add_argument("--catalog", help="check: check every translated target in a catalog")
    plang.add_argument("--text", action="append", help="check: text to check (repeatable; default: first_probe)")
    plang.add_argument("--out", help="plan: write the plan JSON")
    plang.set_defaults(func=_cmd_language)

    pa = sub.add_parser("ai", help="AI drafts with your own API key or a local model, checked against the game")
    pa.add_argument("action", choices=["providers", "suggest"])
    pa.add_argument("--config", required=True, help="AI config JSON: providers, roles, budget (docs/AI_PROVIDERS.md)")
    pa.add_argument("--catalog", help="suggest: translation catalog JSON")
    pa.add_argument("--profile", help="suggest: game profile JSON")
    pa.add_argument("--out", help="suggest: catalog JSON to write")
    pa.add_argument("--role", default="translate", help="suggest: role from the config (default: translate)")
    pa.add_argument("--glossary", help="suggest: term base; required terms go into the prompt and the check")
    pa.add_argument("--ids", help="suggest: comma-separated entry ids (default: all untranslated)")
    pa.add_argument("--limit", type=int, help="suggest: at most this many entries")
    pa.add_argument("--batch-size", type=int, default=20, help="suggest: entries per call")
    pa.add_argument("--dry-run", action="store_true", help="suggest: plan only, estimate prompt size, no calls")
    pa.add_argument("--font-widths", help="suggest: glyph advances for the selected game's font")
    pa.add_argument("--parallel", type=int, default=1,
                    help="suggest: batches in flight at once, spread over the role's providers and their instances")
    pa.add_argument("--style", help="suggest: team style rules JSON; in the prompt, and one redraft on style hints")
    pa.set_defaults(func=_cmd_ai)

    pat = sub.add_parser("atlas", help="One SQLite database per project: init, import, query (docs/ATLAS.md)")
    pat_sub = pat.add_subparsers(dest="action", required=True)
    pai = pat_sub.add_parser("init", help="Create a new atlas file with one project")
    pai.add_argument("atlas", help="atlas file to create (never overwritten)")
    pai.add_argument("--project", required=True, help="project slug, e.g. my-hack-de")
    pai.add_argument("--name", help="display name (default: the slug)")
    pai.add_argument("--target-language", required=True, help="target language code, e.g. de")
    pai.add_argument("--source-language", default="en", help="source language code (default en)")
    pai.add_argument("--base-game", help="game code of the base ROM, e.g. BPRE")
    pai.add_argument("--profile", help="game profile id or path")
    paim = pat_sub.add_parser("import", help="Import a ROM (hash only), catalog, operation file or JSON lines")
    paim.add_argument("atlas")
    paim.add_argument("kind", choices=["rom", "catalog", "operations", "jsonl"])
    paim.add_argument("file", help="ROM, catalog JSON, operation file JSON or JSONL file")
    paim.add_argument("--project", dest="project_ref", help="project slug (default: the only project)")
    paim.add_argument("--label", help="rom: label such as 'EN 1.0'")
    paim.add_argument("--role", choices=["base", "build", "candidate", "release"], default="base",
                      help="rom: role (default base)")
    paim.add_argument("--parent", help="rom: label or hash of the ROM this one was built from")
    paim.add_argument("--rom", help="catalog: label or hash of the ROM the catalog was extracted from")
    paim.add_argument("--manifest", help="catalog: extract manifest with offsets and pointer sites")
    paim.add_argument("--origin", default="catalog", help="catalog: origin written to each text (default catalog)")
    paim.add_argument("--position", type=int, help="operations: position in the build chain")
    paq = pat_sub.add_parser("query", help="Read-only: statistics or one SQL statement as JSON")
    paq.add_argument("atlas")
    paq.add_argument("sql", nargs="?", help="SQL to run on a read-only connection")
    paq.add_argument("--stats", action="store_true", help="counts, text status per ROM, coverage, last evidence")
    pac = pat_sub.add_parser("check", help="Read-only: required context and pronoun lock (rules 7 and 8); exit 1 on findings")
    pac.add_argument("atlas")
    pac.add_argument("--project", dest="project_ref", help="project slug (default: the only project)")
    pac.add_argument("--gendered-words", help="file with one gendered word per line for the pronoun lock")
    pai.add_argument("--player-gender-choice", action="store_true",
                     help="the player picks a gender: lines that address the player get the pronoun lock")
    pat.set_defaults(func=_cmd_atlas)

    pst = sub.add_parser("studio", help="Local workshop on one atlas: import, open in the browser, export (docs/STUDIO.md)")
    pst_sub = pst.add_subparsers(dest="action", required=True)
    psi = pst_sub.add_parser("import", help="Create the atlas if needed, register a ROM by hash, extract and import "
                                            "its texts")
    psi.add_argument("atlas")
    psi.add_argument("rom", help="ROM file; only read, never copied or stored")
    psi.add_argument("--label", required=True, help="ROM label such as 'EN 1.0'")
    psi.add_argument("--role", choices=["base", "build", "candidate", "release"], default="base")
    psi.add_argument("--parent", help="label or hash of the ROM this one was built from")
    psi.add_argument("--project", help="project slug (required for a new atlas)")
    psi.add_argument("--name", help="display name of a new project")
    psi.add_argument("--target-language", help="target language of a new project, e.g. de")
    psi.add_argument("--source-language", default="en")
    psi.add_argument("--profile", dest="project_profile", help="game profile id or path stored with a new project")
    pso = pst_sub.add_parser("open", help="Serve the studio on 127.0.0.1 for one ROM of the atlas")
    pso.add_argument("atlas")
    pso.add_argument("--rom-label", required=True, help="label or hash of the ROM whose texts you edit")
    pso.add_argument("--user", required=True, help="your handle; written to every edit (never an e-mail address)")
    pso.add_argument("--project", help="project slug (default: the only project)")
    pso.add_argument("--profile", help="game profile JSON for window, width and line checks")
    pso.add_argument("--default-window", help="profile window for texts that do not name one")
    pso.add_argument("--glossary", help="glossary JSON")
    pso.add_argument("--style", help="team style rules JSON")
    pso.add_argument("--font-widths", help="font width table JSON")
    pso.add_argument("--rom", help="the ROM file of --rom-label; needed for 'Export ops'")
    pso.add_argument("--exports", default="studio_exports", help="folder for exports (default studio_exports)")
    pso.add_argument("--port", type=int, default=8766)
    pso.add_argument("--open", action="store_true", help="open the browser")
    pse = pst_sub.add_parser("export", help="Write an exchange package, a catalog, an operation file or style pairs")
    pse.add_argument("atlas")
    pse.add_argument("kind", choices=["exchange", "catalog", "ops", "style-pairs"])
    pse.add_argument("--rom-label", required=True)
    pse.add_argument("--user", required=True)
    pse.add_argument("--project")
    pse.add_argument("--scope", choices=["edited", "shared", "translated"], default="edited",
                     help="catalog/ops: which texts (default edited)")
    pse.add_argument("--rom", help="ops: the ROM file of --rom-label")
    pse.add_argument("--exports", default="studio_exports")
    psr = pst_sub.add_parser("receive", help="Put the rows of an exchange package into the owner's inbox")
    psr.add_argument("atlas")
    psr.add_argument("package")
    psr.add_argument("--rom-label", required=True)
    psr.add_argument("--user", required=True)
    psr.add_argument("--project")
    pst.set_defaults(func=_cmd_studio)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "l10n":
        needed = {"export": ["catalog", "out"], "import": ["catalog", "out", "po"], "check": ["catalog", "profile"],
                  "stats": ["catalog", "profile"], "fill": ["catalog", "glossary", "out"],
                  "review": ["catalog", "profile", "out"],
                  "review-pack": ["catalog", "out"], "glossary": ["pokeapi_csv", "out"],
                  "coverage": ["catalog"], "width": ["catalog", "profile"],
                  "build": ["catalog", "rom", "manifest", "out"]}[args.action]
        if missing := [name for name in needed if not getattr(args, name)]:
            parser.error(f"l10n {args.action} needs --{' --'.join(missing).replace('_', '-')}")
    if args.cmd == "atlas" and args.action == "import":
        needed = {"rom": ["label"], "catalog": ["rom"]}.get(args.kind, [])
        if missing := [name for name in needed if not getattr(args, name)]:
            parser.error(f"atlas import {args.kind} needs --{' --'.join(missing)}")
    if args.cmd == "extract":
        needed = ["rom", "out"]
        if missing := [name for name in needed if not getattr(args, name)]:
            parser.error(f"extract needs --{' --'.join(missing)}")
    if args.cmd == "ai" and args.action == "suggest":
        needed = ["catalog", "profile"] + ([] if args.dry_run else ["out"])
        if missing := [name for name in needed if not getattr(args, name)]:
            parser.error(f"ai suggest needs --{' --'.join(missing)}")
    if args.cmd == "language" and args.action != "list" and not args.profile:
        parser.error(f"language {args.action} needs --profile")
    if args.cmd == "gfx":
        needed = {"describe": ["rom", "manifest"], "export": ["rom", "manifest", "name", "out"],
                  "import": ["rom", "manifest", "name", "png", "out"],
                  "label": ["png", "font_sheet", "text", "box", "out"],
                  "stripfont": ["png", "text", "box", "out"],
                  "stripfont-batch": ["manifest"],
                  "stripfont-scan": ["png"],
                  "font-lint": ["rom", "table_offset", "codepoints"],
                  "obj-frames": ["rom"],
                  "inventory": ["rom"]}[args.action]
        if missing := [name for name in needed if not getattr(args, name)]:
            parser.error(f"gfx {args.action} needs --{' --'.join(missing).replace('_', '-')}")
    if args.cmd == "release":
        needed = {"create": ["base", "patched", "out_dir", "id", "name"],
                  "verify": ["base", "patch"], "info": ["patch"]}[args.action]
        if missing := [name for name in needed if not getattr(args, name)]:
            parser.error(f"release {args.action} needs --{' --'.join(missing).replace('_', '-')}")
    if args.cmd in {"operations", "native-print", "l10n", "ai", "gfx", "extract", "onboard", "bot",
                    "language", "release"}:
        try:
            return int(args.func(args))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
