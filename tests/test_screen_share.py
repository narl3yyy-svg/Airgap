"""Screen sharing (0.20.4): smooth first, up to 120 frames a second, with
what is sent following the connection (call_tuning.js screenPlan)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import airgap.core  # noqa: F401  (import order)

STATIC = Path(__file__).resolve().parents[1] / "airgap" / "web" / "static"


def _plans(tmp_path: Path, cases: list[list[object]]) -> list[dict[str, object]]:
    module = tmp_path / "call_tuning.mjs"
    module.write_text((STATIC / "call_tuning.js").read_text(encoding="utf-8"), encoding="utf-8")
    script = (
        f"const t = await import({json.dumps(module.as_uri())});"
        f"const cases = {json.dumps(cases)};"
        "console.log(JSON.stringify({plans: cases.map(([p, a, v]) => t.screenPlan(p, a, v)),"
        " capture: t.screenCaptureConstraints(), screen: t.SCREEN}));"
    )
    out = subprocess.run(["node", "--input-type=module", "-e", script],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)  # type: ignore[no-any-return]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_screen_follows_the_connection(tmp_path: Path) -> None:
    got = _plans(tmp_path, [
        ["lan", 0, None],            # same Wi-Fi, nothing measured yet
        ["lan", 50_000_000, None],   # a fast Wi-Fi: as smooth as it goes
        ["lan", 6_000_000, None],    # a busy Wi-Fi: fewer frames, each as clean
        ["internet", 50_000_000, None],
        ["internet", 1_000_000, None],  # too slow for motion: sharp text instead
        ["serial", 0, {"bitrate": 360_000, "fps": 15}],
    ])
    lan, fast, busy, internet, slow, serial = got["plans"]
    screen = got["screen"]
    assert got["capture"]["frameRate"] == {"ideal": 120, "max": 120}
    assert lan["maxFramerate"] == fast["maxFramerate"] == 120 and fast["smooth"]
    assert fast["maxBitrate"] == screen["ceilings"]["lan"]
    assert fast["degradation"] == "maintain-framerate" and fast["contentHint"] == "motion"
    assert 30 <= busy["maxFramerate"] < 60  # (6 Mbit/s: ~50 frames of 110 kbit)
    assert internet["maxBitrate"] == screen["ceilings"]["internet"] < fast["maxBitrate"]
    assert internet["maxFramerate"] == 72  # (8 Mbit/s ceiling / 110 kbit)
    assert not slow["smooth"] and slow["contentHint"] == "detail"
    assert slow["maxFramerate"] == 15 and slow["degradation"] == "maintain-resolution"
    assert not serial["smooth"] and serial["maxBitrate"] == 360_000


def test_the_page_retunes_while_sharing() -> None:
    js = (STATIC / "calls.js").read_text(encoding="utf-8")
    assert "tuning.screenCaptureConstraints()" in js
    assert "setInterval(retuneScreen, 2000)" in js and "clearInterval(call.screenTimer)" in js
    assert "frameRate: { ideal: 12, max: 15 }" not in js  # (the old 15 fps cap)


def test_the_node_says_which_path_the_call_takes() -> None:
    from types import SimpleNamespace

    from airgap.core.messaging.backend import MessagingBackend

    def plan(link: object, over_internet: bool) -> dict[str, object]:
        node = SimpleNamespace(data_link=lambda h: link, radio_rate=lambda: 5760.0,
                               _link_over_internet=lambda lk: over_internet)
        return MessagingBackend.call_link_plan(node, "ab" * 16)  # type: ignore[arg-type]

    tcp = SimpleNamespace(transport="tcp")
    assert plan(tcp, False) == {"narrow": False, "path": "lan"}
    assert plan(tcp, True) == {"narrow": False, "path": "internet"}
    serial = plan(SimpleNamespace(transport="serial"), False)
    assert serial["narrow"] is True and serial["path"] == "serial"
    assert plan(None, False) == {"narrow": False, "path": "internet"}
