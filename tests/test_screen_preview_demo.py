"""The screen preview demo must keep showing a real decoded screen, not a mock."""
from __future__ import annotations

import runpy
from pathlib import Path

from glyphwerk.gfx.png import read_png

DEMO = (Path(__file__).resolve().parents[1]
        / "examples" / "screen_preview_demo" / "run_demo.py")


def _demo() -> dict:
    return runpy.run_path(str(DEMO), run_name="screen_preview_demo")


def test_demo_writes_a_decoded_screen(tmp_path, capsys):
    demo = _demo()
    assert demo["main"](["--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "DEMO GREEN" in out
    assert "refused as expected" in out

    image = read_png((tmp_path / "demo.png").read_bytes())
    assert (image.width, image.height) == (256, 256)
    # The job's background, core ink and drop shadow survive the PNG round trip.
    assert set(image.pixels) == {demo["BACKGROUND"], demo["CORE"], demo["SHADOW"]}
    core_x = image.pixels.index(demo["CORE"])
    assert image.at(core_x % 256, core_x // 256) == demo["CORE"]
    assert image.at(255, 255) == demo["BACKGROUND"]

    view = (tmp_path / "preview.txt").read_text(encoding="utf-8")
    assert "#" in view and "." in view and "---" in view


def test_the_drawn_screen_is_the_decoded_screen():
    demo = _demo()
    assert demo["draw"](bytearray([1] * (256 * 256)), 8, "AB") > demo["START"]
