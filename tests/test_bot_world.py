"""Tests for the Porymap world loader (synthetic project, no game data)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from glyphwerk.bot.router import LiveFlags
from glyphwerk.bot.world import World, load_flag_ids, load_project


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")


def _blocks(width: int, height: int, blocked: set[tuple[int, int]]) -> bytes:
    out = bytearray()
    for y in range(height):
        for x in range(width):
            out += ((1 << 10) if (x, y) in blocked else 0).to_bytes(2, "little")
    return bytes(out)


def make_project(root: Path, *, flags_header: bool = False) -> Path:
    _write(root / "data/maps/map_groups.json", json.dumps({
        "group_order": ["gMapGroup_Test"],
        "gMapGroup_Test": ["RoomA", "RoomB", "Town"],
    }))
    _write(root / "data/layouts/layouts.json", json.dumps({"layouts": [
        {"id": "LAYOUT_ROOM_A", "width": 4, "height": 3,
         "blockdata_filepath": "data/layouts/RoomA/map.bin"},
        {"id": "LAYOUT_ROOM_B", "width": 3, "height": 3,
         "blockdata_filepath": "data/layouts/RoomB/map.bin"},
        {"id": "LAYOUT_TOWN", "width": 4, "height": 4,
         "blockdata_filepath": "data/layouts/Town/map.bin"},
    ]}))
    _write(root / "data/layouts/RoomA/map.bin", _blocks(4, 3, {(1, 1)}))
    _write(root / "data/layouts/RoomB/map.bin", _blocks(3, 3, {(2, 2)}))
    _write(root / "data/layouts/Town/map.bin", _blocks(4, 4, set()))

    _write(root / "data/maps/RoomA/map.json", json.dumps({
        "id": "MAP_ROOM_A", "name": "RoomA", "layout": "LAYOUT_ROOM_A",
        "object_events": [
            {"x": 1, "y": 1, "flag": "0", "script": "RoomA_EventScript_Block"},
            {"x": 0, "y": 2, "flag": "0", "script": "RoomA_EventScript_Talk"},
        ],
        "warp_events": [
            {"x": 3, "y": 0, "dest_map": "MAP_ROOM_B", "dest_warp_id": "0"},
        ],
        "connections": [],
    }))
    _write(root / "data/maps/RoomB/map.json", json.dumps({
        "id": "MAP_ROOM_B", "name": "RoomB", "layout": "LAYOUT_ROOM_B",
        "object_events": [
            {"x": 2, "y": 1, "flag": "FLAG_HIDE_ROOM_B_GUARD"},
        ],
        "warp_events": [
            {"x": 0, "y": 0, "dest_map": "MAP_ROOM_A", "dest_warp_id": "0"},
        ],
        "connections": [],
    }))
    _write(root / "data/maps/Town/map.json", json.dumps({
        "id": "MAP_TOWN", "name": "Town", "layout": "LAYOUT_TOWN",
        "object_events": [],
        "warp_events": [],
        "connections": [{"map": "MAP_ROOM_A", "offset": 1, "direction": "down"}],
    }))
    if flags_header:
        _write(root / "include/constants/flags.h",
               "#define FLAG_HIDE_ROOM_B_GUARD 0x12F\n")
    return root


def test_loader_builds_collision_grids_warps_and_flags(tmp_path) -> None:
    world = load_project(make_project(tmp_path))
    assert world.maps[(0, 0)] == ["....", ".#..", "...."]
    assert world.names[(0, 1)] == "RoomB"
    assert world.warps[(0, 0, 3, 0)] == (0, 1, 0, 0)
    assert world.warps[(0, 1, 0, 0)] == (0, 0, 3, 0)
    assert world.npc_flags[(0, 0, 1, 1)] == [0]
    assert world.npc_flags[(0, 1, 2, 1)] == ["FLAG_HIDE_ROOM_B_GUARD"]
    assert world.flag_ids == {}
    assert world.issues == []


def test_router_can_walk_through_a_warp_and_around_an_npc(tmp_path) -> None:
    world = load_project(make_project(tmp_path))
    graph = world.to_graph()
    path = graph.find_path((0, 0, 0, 0), (0, 1, 1, 0))
    assert path is not None
    kinds = [step.kind for step in path]
    assert "warp" in kinds
    # The permanently blocking NPC at (1,1) must not appear in the route.
    assert all(step.dest[2:] != (1, 1) for step in path)


def test_named_flag_blocks_until_it_is_live_and_known(tmp_path) -> None:
    world = load_project(make_project(tmp_path, flags_header=True))
    assert world.flag_ids["FLAG_HIDE_ROOM_B_GUARD"] == 0x12F
    assert world.to_graph().is_npc_blocking(0, 1, 2, 1) is True

    live = LiveFlags(base_hex="00" * 37 + "80", flag_ids=world.flag_ids)
    graph = world.to_graph(live)
    assert graph.is_npc_blocking(0, 1, 2, 1) is False

    # Unknown names stay blocking even when a live bitset is supplied.
    unresolved = World.from_dict(world.to_dict())
    unresolved.flag_ids.clear()
    without_ids = LiveFlags(base_hex="00" * 37 + "80")
    assert unresolved.to_graph(without_ids).is_npc_blocking(0, 1, 2, 1) is True


def test_connections_use_the_porymap_offset_sign(tmp_path) -> None:
    world = load_project(make_project(tmp_path))
    graph = world.to_graph()
    path = graph.find_path((0, 2, 0, 3), (0, 0, 1, 0))
    assert path is not None
    assert path[-1].kind == "connection"
    assert path[-1].dest == (0, 0, 1, 0)


def test_world_json_round_trip(tmp_path) -> None:
    world = load_project(make_project(tmp_path, flags_header=True))
    again = World.from_dict(world.to_dict())
    assert again.maps == world.maps
    assert again.warps == world.warps
    assert again.npc_flags == world.npc_flags
    assert again.connections == world.connections
    assert again.flag_ids == world.flag_ids


def test_unknown_destinations_are_reported_not_guessed(tmp_path) -> None:
    root = make_project(tmp_path)
    path = root / "data/maps/RoomA/map.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["warp_events"][0]["dest_map"] = "MAP_NOWHERE"
    path.write_text(json.dumps(data), encoding="utf-8")
    world = load_project(root)
    assert not any(key[:2] == (0, 0) for key in world.warps)
    assert any("MAP_NOWHERE" in issue for issue in world.issues)


def test_flag_header_parser(tmp_path) -> None:
    path = tmp_path / "flags.h"
    path.write_text("#define FLAG_A 0x10\n#define FLAG_B 20\n// #define FLAG_C 30\n#define NOT_A_FLAG 1\n",
                    encoding="utf-8")
    assert load_flag_ids(path) == {"FLAG_A": 0x10, "FLAG_B": 20}


def test_blockdata_size_is_checked(tmp_path) -> None:
    root = make_project(tmp_path)
    (root / "data/layouts/RoomB/map.bin").write_bytes(b"\x00\x00")
    with pytest.raises(ValueError, match="block data"):
        load_project(root)


def test_world_cli_exports_and_routes(tmp_path, capsys) -> None:
    from glyphwerk.cli import main

    root = make_project(tmp_path / "project")
    out = tmp_path / "world.json"
    assert main(["bot", "world", "--project", str(root), "--out", str(out),
                 "--route-from", "0,2,0,3", "--route-to", "0,0,1,0"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] and payload["maps"] == 3
    assert payload["route"] and payload["route"][-1]["kind"] == "connection"
    assert World.load(out).maps[(0, 0)] == ["....", ".#..", "...."]


def test_alias_handles_underscores_and_digit_suffixes() -> None:
    from glyphwerk.bot.world import _alias

    aliases = _alias("PetalburgCity_PokemonCenter_1F")
    assert "MAP_PETALBURG_CITY_POKEMON_CENTER_1F" in aliases
    assert "MAP_PETALBURG_CITY__POKEMON_CENTER_1_F" not in aliases


def test_null_connections_are_not_an_error(tmp_path) -> None:
    root = make_project(tmp_path)
    path = root / "data/maps/RoomA/map.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["connections"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    world = load_project(root)
    assert (0, 0) in world.maps


def test_placeholder_layout_is_reported_not_fatal(tmp_path) -> None:
    root = make_project(tmp_path)
    path = root / "data/layouts/layouts.json"
    layouts = json.loads(path.read_text(encoding="utf-8"))
    layouts["layouts"].append({})
    path.write_text(json.dumps(layouts), encoding="utf-8")

    map_path = root / "data/maps/RoomA/map.json"
    data = json.loads(map_path.read_text(encoding="utf-8"))
    data["layout"] = "LAYOUT_MISSING"
    map_path.write_text(json.dumps(data), encoding="utf-8")

    world = load_project(root)
    assert world.maps[(0, 0)] == []
    assert any("unknown layout" in issue for issue in world.issues)
