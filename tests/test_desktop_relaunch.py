"""The desktop app restarts itself without Electron's app.relaunch() on Linux
(0.20.2): Chromium starts that copy with "no new privileges", and such a
process can never run pkexec, so every in-app update on Linux failed at once
("no permission given") without asking for the password."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

DESKTOP = Path(__file__).resolve().parents[1] / "desktop"


def test_every_restart_goes_through_relaunch_self() -> None:
    main = (DESKTOP / "main.js").read_text(encoding="utf-8")
    helper = main[main.index("function relaunchSelf("):]
    helper = helper[: helper.index("\n}\n")]
    assert main.count("app.relaunch(") == 1 and "app.relaunch(" in helper
    assert "relaunchCommand(" in helper and "process.platform === \"linux\"" in helper
    assert main.count("relaunchSelf(") >= 5  # (X11 switch, newer copy, update, failure)


@pytest.mark.skipif(not shutil.which("node") or os.name == "nt", reason="needs node and /bin/sh")
def test_the_new_copy_starts_once_the_old_one_quit(tmp_path: Path) -> None:
    mark = tmp_path / "started"
    # (The "old copy": orphaned, so it is reaped as soon as it ends, as the
    # desktop reaps Airgap; a child of ours would linger as a zombie.)
    old_pid = int(subprocess.run(["/bin/sh", "-c", "sleep 0.6 >/dev/null 2>&1 & echo $!"],
                                 capture_output=True, text=True, check=True).stdout)
    script = (
        "const u = require(process.argv[1]);"
        "const r = u.relaunchCommand(Number(process.argv[2]), '/usr/bin/touch', [process.argv[3]]);"
        "console.log(JSON.stringify(r));"
    )
    out = subprocess.run(
        ["node", "-e", script, str(DESKTOP / "updater.js"), str(old_pid), str(mark)],
        capture_output=True, text=True, check=True,
    ).stdout
    command = json.loads(out)
    child = subprocess.Popen([command["cmd"], *command["args"]])
    time.sleep(0.3)
    assert not mark.exists()  # (the old copy still runs)
    child.wait(timeout=10)
    assert mark.exists()
