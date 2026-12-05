"""The web UI is native ES modules (static/js): every import resolves, and
only plain module names are served."""

from __future__ import annotations

import re

import airgap.web.server  # noqa: F401  (import order: routes import web)
from airgap.web.server import MODULE_NAME, STATIC_DIR

JS = STATIC_DIR / "js"


def test_every_import_points_to_a_module_that_exists() -> None:
    names = {p.name for p in JS.glob("*.js")}
    assert "main.js" in names
    for path in JS.glob("*.js"):
        for target in re.findall(r'^import [^;]+ from "\./([^"]+)";', path.read_text(), re.M):
            assert target in names, f"{path.name} imports {target}"
            assert MODULE_NAME.fullmatch(target), target


def test_the_page_loads_the_modules() -> None:
    html = (STATIC_DIR / "index.html").read_text()
    assert '<script type="module" src="/static/js/main.js"></script>' in html
    assert "/static/app.js" not in html


def test_only_plain_module_names_are_served() -> None:
    for bad in ("../server.py", "..%2fserver.py", "main.js/x", "Main.js", ".hidden.js", "a.py", ""):
        assert not MODULE_NAME.fullmatch(bad), bad
    assert MODULE_NAME.fullmatch("main.js")


def test_the_chat_is_patched_not_rebuilt() -> None:
    """(0.20.0) Rebuilding the chat with innerHTML reloaded every picture on
    every progress step: sending photos made the chat flicker."""
    chat = (JS / "chat.js").read_text()
    body = chat[chat.index("export function renderMessages"):]
    body = body[: body.index("\n}\n")]
    assert "morphHtml(el," in body and "el.innerHTML" not in body


def test_status_refreshes_leave_the_open_settings_form_alone() -> None:
    """(0.20.0) The status refresh refilled Settings every few seconds: a
    checkbox you had just unticked came back before you pressed Save."""
    render = (JS / "render.js").read_text()
    status = render[render.index("if (state.settings && Object.keys(state.settings).length)"):]
    status = status[: status.index("\n  }\n")]
    assert "fillSettingsForm" not in status
    ui = (JS / "ui.js").read_text()
    opener = ui[ui.index("export function openSettings"):]
    assert "fillSettingsForm(s)" in opener[: opener.index("\n}\n")]
