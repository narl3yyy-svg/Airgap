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
