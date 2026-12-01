"""Folder zip and active transfer listing tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from airgap.core.messaging.backend import MessagingBackend, NodeConfig
from airgap.core.messaging.models import FileTransfer, TransferState
from airgap.utils.files import FolderZipError, zip_path_to_temp


@pytest.fixture
def backend() -> MessagingBackend:
    b = MessagingBackend(NodeConfig(name="test-node"))
    b._init_transfer()
    return b


def test_zip_path_to_temp_directory(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("hello")
    sub = folder / "sub"
    sub.mkdir()
    (sub / "b.txt").write_text("world")
    zip_path = zip_path_to_temp(folder)
    try:
        assert zip_path.is_file()
        assert zip_path.stat().st_size > 0
    finally:
        zip_path.unlink(missing_ok=True)


def test_zip_needs_room_on_the_disk_not_a_size_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil as _shutil
    import zipfile as _zipfile

    folder = tmp_path / "big"
    folder.mkdir()
    (folder / "a.txt").write_text("x")
    monkeypatch.setattr("airgap.utils.files.MAX_FOLDER_ZIP_BYTES", 0)  # ("big": still zips)
    out = zip_path_to_temp(folder, temp_dir=tmp_path / "t")
    assert _zipfile.ZipFile(out).namelist() == ["big/a.txt"]
    out.unlink()
    usage = _shutil.disk_usage(tmp_path)
    monkeypatch.setattr(
        "airgap.utils.files.shutil.disk_usage", lambda _p: usage._replace(free=10)
    )
    with pytest.raises(FolderZipError, match="free space"):
        zip_path_to_temp(folder, temp_dir=tmp_path / "t")


def test_list_transfers_active_only(backend: MessagingBackend) -> None:
    backend._transfers["done"] = FileTransfer(
        id="done",
        sender_hash="a" * 32,
        recipient_hash="b" * 32,
        filename="x.bin",
        path=Path("/tmp/x.bin"),
        size=10,
        sha256="",
        transport="tcp",
        state=TransferState.COMPLETE,
    )
    backend._transfers["active"] = FileTransfer(
        id="active",
        sender_hash="a" * 32,
        recipient_hash="b" * 32,
        filename="y.bin",
        path=Path("/tmp/y.bin"),
        size=10,
        sha256="",
        transport="tcp",
        state=TransferState.TRANSFERRING,
    )
    assert len(backend.list_transfers(active_only=True)) == 1
    assert len(backend.list_transfers(active_only=False)) == 2

def test_purge_dir_removes_files_only(tmp_path: Path) -> None:
    from airgap.utils.files import purge_dir

    (tmp_path / "a.bin").write_bytes(b"x")
    (tmp_path / "b.txt").write_text("y")
    (tmp_path / "keep").mkdir()
    assert purge_dir(tmp_path) == 2
    assert [p.name for p in tmp_path.iterdir()] == ["keep"]
    assert purge_dir(tmp_path / "missing") == 0
