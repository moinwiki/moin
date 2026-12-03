# Copyright: 2026 MoinMoin project
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - tests for moin.cli.maint.backend.
"""

from __future__ import annotations

import os
import shutil

from io import BytesIO
from pathlib import Path

import pytest

from moin.cli._tests import run, assert_p_succcess
from moin.cli.maint.backend import BackendCreateError, create_backend_dirs
from moin.constants.keys import NAME, CONTENTTYPE
from moin.storage.backends.stores import Backend
from moin.storage.stores import memory


def fs_backend(base: Path, name: str, read_only: bool = False) -> Backend:
    backend = Backend.from_uri(f"fs:{base}/{name}/%(kind)s")
    backend._read_only = read_only
    return backend


def memory_backend() -> Backend:
    return Backend(memory.BytesStore(), memory.FileStore())


def test_creates_missing_dirs_and_is_repeatable(tmp_path):
    mapping = {"new": fs_backend(tmp_path, "new")}

    result = create_backend_dirs(mapping, ["new"])
    assert [status for _, status in result["new"]] == ["created", "created"]
    assert (tmp_path / "new" / "meta").is_dir()
    assert (tmp_path / "new" / "data").is_dir()

    result = create_backend_dirs(mapping, ["new"])
    assert [status for _, status in result["new"]] == ["exists", "exists"]


def test_preserves_existing_revisions(tmp_path):
    backend = fs_backend(tmp_path, "existing")
    backend.create()
    backend.open()
    revid = backend.store({NAME: ["Foo"], CONTENTTYPE: "text/plain;charset=utf-8"}, BytesIO(b"foo"))
    backend.close()

    create_backend_dirs({"existing": backend}, ["existing"])

    backend.open()
    meta, data = backend.retrieve(revid)
    assert meta[NAME] == ["Foo"]
    assert data.read() == b"foo"
    data.close()
    # the backend is still writable
    backend.store({NAME: ["Bar"], CONTENTTYPE: "text/plain;charset=utf-8"}, BytesIO(b"bar"))
    assert len(list(backend)) == 2
    backend.close()


def test_skips_read_only_backend(tmp_path):
    mapping = {"ro": fs_backend(tmp_path, "ro", read_only=True)}
    result = create_backend_dirs(mapping, ["ro"])
    assert result["ro"] == [("", "skipped (read-only)")]
    assert not (tmp_path / "ro").exists()


def test_refuses_non_filesystem_backend_and_creates_nothing(tmp_path):
    mem = memory_backend()
    mem.create()
    mem.open()
    revid = mem.store({NAME: ["Foo"], CONTENTTYPE: "text/plain;charset=utf-8"}, BytesIO(b"foo"))
    mapping = {"new": fs_backend(tmp_path, "new"), "mem": mem}

    with pytest.raises(BackendCreateError):
        create_backend_dirs(mapping, ["new", "mem"])

    assert not (tmp_path / "new").exists()
    # the memory store was not reset
    assert list(mem) == [revid]


def test_refuses_unknown_backend(tmp_path):
    mapping = {"new": fs_backend(tmp_path, "new")}
    with pytest.raises(BackendCreateError):
        create_backend_dirs(mapping, ["new", "nonexistent"])
    assert not (tmp_path / "new").exists()


def test_refuses_empty_selection(tmp_path):
    mapping = {"new": fs_backend(tmp_path, "new")}
    with pytest.raises(BackendCreateError):
        create_backend_dirs(mapping, [])
    assert not (tmp_path / "new").exists()


def test_all_backends_with_mixed_mapping(tmp_path):
    mem = memory_backend()
    mem.create()
    mem.open()
    revid = mem.store({NAME: ["Foo"], CONTENTTYPE: "text/plain;charset=utf-8"}, BytesIO(b"foo"))
    mapping = {"new": fs_backend(tmp_path, "new"), "ro": fs_backend(tmp_path, "ro", read_only=True), "mem": mem}

    result = create_backend_dirs(mapping)

    assert [status for _, status in result["new"]] == ["created", "created"]
    assert result["ro"] == [("", "skipped (read-only)")]
    assert result["mem"] == [("", "skipped (not a filesystem backend)")]
    assert (tmp_path / "new" / "meta").is_dir()
    assert not (tmp_path / "ro").exists()
    assert list(mem) == [revid]


def test_backend_create_cli(artifacts_dir2, index_create2):
    assert_p_succcess(index_create2)
    welcome = run(["moin", "welcome"])
    assert_p_succcess(welcome)
    default_meta = Path("wiki/data/default/meta")
    default_revs = sorted(os.listdir(default_meta))
    assert default_revs

    # simulate a backend that was added to the configuration of an existing wiki
    shutil.rmtree("wiki/data/help-en")
    p = run(["moin", "load-help", "-n", "help-en"])
    assert p.returncode != 0
    assert b"FileNotFoundError" in p.stderr
    index_files = sorted(os.listdir("wiki/index"))

    # without options, all backends are selected
    p = run(["moin", "backend-create"])
    assert_p_succcess(p)
    assert Path("wiki/data/help-en/meta").is_dir()
    assert Path("wiki/data/help-en/data").is_dir()

    # repeated invocation is harmless
    for args in ([], ["-b", "help-en"], ["-a"]):
        p = run(["moin", "backend-create", *args])
        assert_p_succcess(p)

    assert sorted(os.listdir(default_meta)) == default_revs
    assert sorted(os.listdir("wiki/index")) == index_files

    p = run(["moin", "load-help", "-n", "help-en"])
    assert_p_succcess(p)
    assert os.listdir("wiki/data/help-en/meta")


def test_backend_create_cli_errors(artifacts_dir2, index_create2):
    assert_p_succcess(index_create2)
    for args in (["-b", "nonexistent"], ["-b", ",,"], ["-b", " , "], ["-b", ""], ["-a", "-b", "help-en"]):
        p = run(["moin", "backend-create", *args])
        assert p.returncode == 1
