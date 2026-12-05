"""'Save all' on an album: one archive, one download (0.20.0)."""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import airgap.web.server  # noqa: F401  (the app's import order: routes import web)
from airgap.core.messaging.models import FileTransfer, TransferState
from airgap.routes.api import register_api_routes
from airgap.utils import bundle, lode

STATIC = Path(__file__).resolve().parents[1] / "airgap" / "web" / "static" / "js"


def _node(tmp_path: Path, files: dict[str, tuple[str, bytes, TransferState]]) -> Any:
    node = MagicMock()
    transfers, paths = {}, {}
    for tid, (name, data, state) in files.items():
        path = tmp_path / f"{tid}.bin"
        path.write_bytes(data)
        transfers[tid] = FileTransfer(
            id=tid, sender_hash="a" * 32, recipient_hash="b" * 32, filename=name, path=path,
            size=len(data), sha256="", transport="tcp", state=state,
        )
        paths[tid] = path
    node.backend._transfers = transfers
    node.backend.transfer_file_path = lambda t: paths.get(t)
    return node


async def _get(node: Any, query: str) -> tuple[int, dict[str, str], bytes]:
    app = web.Application()
    register_api_routes(app, node)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/api/transfers/bundle?{query}")
        return resp.status, dict(resp.headers), await resp.read()


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "work"
    monkeypatch.setattr("airgap.utils.files.folder_zip_temp_dir", lambda: work)
    return work


async def test_six_photos_come_as_one_zip_without_lode(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lode, "find_lode", lambda: None)
    photos = {f"{i:016x}": (f"IMG_{i}.jpg", os.urandom(3000 + i), TransferState.COMPLETE)
              for i in range(1, 7)}
    photos["0000000000000007"] = ("IMG_1.jpg", b"same name", TransferState.COMPLETE)
    node = _node(tmp_path, photos)
    status, headers, body = await _get(node, f"ids={','.join(photos)}&name=Trip%2F2026")
    assert status == 200
    assert "Trip_2026.zip" in headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        names = sorted(zf.namelist())
        assert len(names) == 7 and all(n.startswith("Trip_2026/") for n in names)
        assert "Trip_2026/IMG_1 (2).jpg" in names  # (two with one name: both kept)
        assert all(i.compress_type == zipfile.ZIP_STORED for i in zf.infolist())
        for _name, data, _state in photos.values():
            assert any(zf.read(n) == data for n in names)
    assert list(work.iterdir()) == []  # (nothing left behind)


async def test_a_lode_archive_where_lode_is_installed(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packed: list[list[str]] = []

    async def fake_create(cmd: str, folder: Path, work_dir: Path) -> Path:
        packed.append(sorted(p.name for p in folder.iterdir()))
        out = work_dir / "x.lode"
        out.write_bytes(b"LODE" + b"".join(p.read_bytes() for p in sorted(folder.iterdir())))
        return out

    monkeypatch.setattr(lode, "find_lode", lambda: "/usr/bin/lode")
    monkeypatch.setattr(lode, "create_archive", fake_create)
    node = _node(tmp_path, {"00000000000000aa": ("a.jpg", b"A", TransferState.COMPLETE),
                            "00000000000000bb": ("b.mp4", b"B", TransferState.COMPLETE)})
    status, headers, body = await _get(node, "ids=00000000000000aa,00000000000000bb&name=Album")
    assert status == 200 and "Album.lode" in headers["Content-Disposition"]
    assert packed == [["a.jpg", "b.mp4"]] and body == b"LODEAB"
    assert not (work / "x.lode").exists()


async def test_unknown_or_unfinished_files_are_refused(tmp_path: Path, work: Path) -> None:
    node = _node(tmp_path, {"00000000000000aa": ("a.jpg", b"A", TransferState.COMPLETE),
                            "00000000000000bb": ("b.jpg", b"B", TransferState.TRANSFERRING)})
    assert (await _get(node, "ids=00000000000000aa,00000000000000bb"))[0] == 404
    assert (await _get(node, "ids=00000000000000aa,00000000000000cc"))[0] == 404
    assert (await _get(node, "ids=../../etc"))[0] == 400
    assert (await _get(node, "ids="))[0] == 400
    many = ",".join(f"{i:016x}" for i in range(bundle.MAX_FILES + 1))
    assert (await _get(node, f"ids={many}"))[0] == 400


def test_names_are_made_safe() -> None:
    assert bundle.safe_name("../x/y:z?.jpg") == "_x_y_z_.jpg"
    assert bundle.safe_name("...", "file") == "file"


def test_save_all_asks_once_on_the_desktop() -> None:
    """One archive download instead of one download (and one Save window)
    per file; Android keeps its one folder window."""
    js = (STATIC / "chat.js").read_text(encoding="utf-8")
    body = js[js.index("export async function saveAllTransfers"):]
    body = body[: body.index("\n}\n")]
    assert "/api/transfers/bundle?" in body and "saveTransferFiles" in body
    assert "for (const it of items)" not in body
