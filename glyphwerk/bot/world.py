"""Load a Porymap project into the bot's world graph.

The router (:mod:`glyphwerk.bot.router`) needs three things that a ROM alone
does not hand over in a readable form: collision grids, object events with
their visibility flags, and warp targets. Porymap already exports exactly
that, so this module reads a project directory instead of inventing a second
ROM parser.

Nothing here is game-specific: the loader understands the standard Porymap
layout (``layouts.json``, ``map_groups.json``, ``maps/<Name>/map.json`` and
little-endian block data). A project opened from a ROM hack works the same way
as one from a decompilation.

Two details are deliberately conservative:

* An NPC whose visibility flag has no known numeric id blocks its tile. The
  graph never assumes an NPC is gone.
* A warp or connection whose destination cannot be resolved is dropped and
  reported, not guessed.

``flag_ids`` can be supplied as a JSON object (``{"FLAG_X": 291}``) or parsed
from a decomp's ``include/constants/flags.h``.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from glyphwerk.bot.router import LiveFlags, ScriptWarp, WorldGraph

_FLAG_DEFINE = re.compile(r"^\s*#define\s+(FLAG_[A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|\d+)\s*$")
_DIRECTIONS = {"up": "U", "down": "D", "left": "L", "right": "R"}


def _alias(name: str) -> set[str]:
    """Return spellings a Porymap file may use for one map name."""
    plain = name.removeprefix("MAP_")
    snake = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", plain).upper()
    camel = "".join(part.capitalize() for part in plain.split("_"))
    return {name, plain, f"MAP_{snake}", snake, camel}


def load_flag_ids(path: str | Path) -> dict[str, int]:
    """Parse ``#define FLAG_NAME 0x123`` from a constants header."""
    ids: dict[str, int] = {}
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        match = _FLAG_DEFINE.match(line)
        if match:
            ids[match.group(1)] = int(match.group(2), 0)
    return ids


@dataclass
class World:
    """A validated, routable world; ``to_graph`` binds live flag bits."""

    maps: dict[tuple[int, int], list[str]] = field(default_factory=dict)
    names: dict[tuple[int, int], str] = field(default_factory=dict)
    npc_flags: dict[tuple[int, int, int, int], list[int | str]] = field(default_factory=dict)
    warps: dict[tuple[int, int, int, int], tuple[int, int, int, int]] = field(default_factory=dict)
    connections: dict[tuple[int, int], list[tuple[str, int, int, int]]] = field(default_factory=dict)
    script_warps: list[ScriptWarp] = field(default_factory=list)
    flag_ids: dict[str, int] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)

    def to_graph(self, flags: LiveFlags | None = None) -> WorldGraph:
        if flags is not None and self.flag_ids:
            flags = LiveFlags(
                flags.base.hex(),
                flags.ext.hex(),
                ext_flag_start=flags.ext_flag_start,
                overrides=flags.overrides,
                flag_ids=self.flag_ids,
            )
        return WorldGraph(
            self.maps,
            npc_flags=self.npc_flags,
            warps=self.warps,
            connections=self.connections,
            script_warps=self.script_warps,
            flags=flags,
        )

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "maps": [
                {"bank": bank, "map_id": map_id, "name": self.names[(bank, map_id)],
                 "rows": rows}
                for (bank, map_id), rows in sorted(self.maps.items())
            ],
            "npc_flags": [
                {"bank": b, "map_id": m, "x": x, "y": y, "flags": flags}
                for (b, m, x, y), flags in sorted(self.npc_flags.items())
            ],
            "warps": [
                {"bank": b, "map_id": m, "x": x, "y": y, "dest": list(dest)}
                for (b, m, x, y), dest in sorted(self.warps.items())
            ],
            "connections": [
                {"bank": b, "map_id": m, "direction": direction, "offset": offset,
                 "dest_bank": db, "dest_map": dm}
                for (b, m), rows in sorted(self.connections.items())
                for direction, offset, db, dm in rows
            ],
            "script_warps": [
                {
                    "bank": sw.bank, "map_id": sw.map_id, "x": sw.x, "y": sw.y,
                    "dest": [sw.dest_bank, sw.dest_map, sw.dest_x, sw.dest_y],
                    "proven": sw.proven, "open_opcode_path": sw.open_opcode_path,
                }
                for sw in self.script_warps
            ],
            "flag_ids": dict(sorted(self.flag_ids.items())),
            "issues": list(self.issues),
        }

    @classmethod
    def from_dict(cls, data: dict) -> World:
        world = cls(flag_ids={str(k): int(v) for k, v in data.get("flag_ids", {}).items()})
        for row in data.get("maps", []):
            key = (int(row["bank"]), int(row["map_id"]))
            world.maps[key] = list(row["rows"])
            world.names[key] = str(row["name"])
        for row in data.get("npc_flags", []):
            world.npc_flags[(int(row["bank"]), int(row["map_id"]), int(row["x"]),
                             int(row["y"]))] = list(row["flags"])
        for row in data.get("warps", []):
            dest = tuple(int(v) for v in row["dest"])
            world.warps[(int(row["bank"]), int(row["map_id"]), int(row["x"]),
                         int(row["y"]))] = dest  # type: ignore[assignment]
        for row in data.get("connections", []):
            key = (int(row["bank"]), int(row["map_id"]))
            world.connections.setdefault(key, []).append(
                (str(row["direction"]), int(row["offset"]), int(row["dest_bank"]),
                 int(row["dest_map"]))
            )
        for row in data.get("script_warps", []):
            dest = [int(v) for v in row["dest"]]
            world.script_warps.append(
                ScriptWarp(
                    int(row["bank"]), int(row["map_id"]), int(row["x"]), int(row["y"]),
                    dest[0], dest[1], dest[2], dest[3],
                    proven=bool(row.get("proven", True)),
                    open_opcode_path=bool(row.get("open_opcode_path", False)),
                )
            )
        world.issues = [str(v) for v in data.get("issues", [])]
        return world

    @classmethod
    def load(cls, path: str | Path) -> World:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def _layout_rows(project: Path, layout: dict) -> list[str]:
    width, height = int(layout["width"]), int(layout["height"])
    if width < 1 or height < 1:
        raise ValueError(f"layout {layout.get('id')} has size {width}x{height}")
    relative = layout.get("blockdata_filepath")
    if not relative:
        raise ValueError(f"layout {layout.get('id')} has no blockdata_filepath")
    raw = (project / relative).read_bytes()
    if len(raw) != width * height * 2:
        raise ValueError(
            f"layout {layout.get('id')}: block data is {len(raw)} bytes, "
            f"expected {width * height * 2}"
        )
    rows: list[str] = []
    for y in range(height):
        line = []
        for x in range(width):
            block = raw[(y * width + x) * 2] | raw[(y * width + x) * 2 + 1] << 8
            line.append("." if (block >> 10) & 0x3 == 0 else "#")
        rows.append("".join(line))
    return rows


def _int(value: object, where: str) -> int:
    if isinstance(value, int):
        return value
    text = str(value).strip()
    try:
        return int(text, 0)
    except ValueError as exc:
        raise ValueError(f"{where}: expected an integer, got {value!r}") from exc


def load_project(project: str | Path, *, flag_ids: dict[str, int] | None = None) -> World:
    """Read a Porymap project and return a validated :class:`World`."""
    root = Path(project)
    groups = json.loads((root / "data" / "maps" / "map_groups.json").read_text(encoding="utf-8"))
    layouts = json.loads((root / "data" / "layouts" / "layouts.json").read_text(encoding="utf-8"))
    # Porymap writes placeholder objects for unused layouts; they carry no id
    # and no block data, so they are skipped here and reported when a map
    # actually points at one.
    layout_by_id = {
        str(layout["id"]): layout
        for layout in layouts.get("layouts", [])
        if layout.get("id")
    }

    order = groups.get("group_order") or [key for key in groups if key not in {"group_order", "layouts_table_label"}]
    world = World(flag_ids=dict(flag_ids or {}))
    if not world.flag_ids:
        header = root / "include" / "constants" / "flags.h"
        if header.exists():
            world.flag_ids = load_flag_ids(header)

    alias_to_key: dict[str, tuple[int, int]] = {}
    pending: list[tuple[int, int, Path]] = []
    for bank, group_name in enumerate(order):
        for map_id, map_name in enumerate(groups.get(group_name, [])):
            key = (bank, map_id)
            path = root / "data" / "maps" / str(map_name) / "map.json"
            if not path.exists():
                path = root / "maps" / str(map_name) / "map.json"
            if not path.exists():
                world.issues.append(f"{map_name}: map.json not found")
                continue
            world.maps[key] = []
            world.names[key] = str(map_name)
            for alias in _alias(str(map_name)):
                alias_to_key.setdefault(alias, key)
            pending.append((bank, map_id, path))

    warp_events: dict[tuple[int, int], list[dict]] = {}
    for bank, map_id, path in pending:
        data = json.loads(path.read_text(encoding="utf-8"))
        layout_id = data.get("layout")
        layout = layout_by_id.get(layout_id)
        if layout is None:
            world.issues.append(f"{path.parent.name}: unknown layout {layout_id!r}")
            world.maps[(bank, map_id)] = []
        else:
            world.maps[(bank, map_id)] = _layout_rows(root, layout)
        warp_events[(bank, map_id)] = list(data.get("warp_events") or [])

    def resolve_map(value: object, where: str) -> tuple[int, int] | None:
        text = str(value)
        key = alias_to_key.get(text) or alias_to_key.get(text.removeprefix("MAP_"))
        if key is None:
            world.issues.append(f"{where}: unknown map {text!r}")
        return key

    for bank, map_id, path in pending:
        data = json.loads(path.read_text(encoding="utf-8"))
        where = path.parent.name
        for event in data.get("object_events") or []:
            try:
                x, y = int(event["x"]), int(event["y"])
            except (KeyError, TypeError, ValueError):
                world.issues.append(f"{where}: object event without x/y skipped")
                continue
            raw_flag = event.get("flag", 0)
            flag: int | str
            if isinstance(raw_flag, int) or str(raw_flag).isdigit():
                flag = int(raw_flag)
            else:
                flag = str(raw_flag)
            if flag == 0 or flag == "0":
                flag = 0
            world.npc_flags.setdefault((bank, map_id, x, y), []).append(flag)

        for event in warp_events[(bank, map_id)]:
            try:
                x, y = int(event["x"]), int(event["y"])
            except (KeyError, TypeError, ValueError):
                world.issues.append(f"{where}: warp event without x/y skipped")
                continue
            dest_key = resolve_map(event.get("dest_map"), where)
            if dest_key is None:
                continue
            dest_list = warp_events.get(dest_key, [])
            index = _int(event.get("dest_warp_id", 0), f"{where} warp")
            if not 0 <= index < len(dest_list):
                world.issues.append(
                    f"{where}: warp {index} does not exist on {world.names[dest_key]}"
                )
                continue
            target = dest_list[index]
            world.warps[(bank, map_id, x, y)] = (
                dest_key[0], dest_key[1], int(target["x"]), int(target["y"])
            )

        for connection in data.get("connections") or []:
            direction = _DIRECTIONS.get(str(connection.get("direction")).lower())
            if direction is None:
                world.issues.append(f"{where}: unknown connection direction")
                continue
            dest_key = resolve_map(connection.get("map"), where)
            if dest_key is None:
                continue
            # Porymap offsets are in tiles; WorldGraph expects the negated form.
            offset = -int(connection.get("offset", 0))
            world.connections.setdefault((bank, map_id), []).append(
                (direction, offset, dest_key[0], dest_key[1])
            )

    return world
