# Copyright: 2011 MoinMoin:ThomasWaldmann
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - fileserver backend, exposing part of the filesystem (read-only).

Files show as single-revision items.

  - Metadata is made up from file system metadata plus MIME type guessing.
  - Data is read from the file.

Directories create a virtual directory item that lists the files in that
directory.
"""

from __future__ import annotations

from typing import Any, Iterator
from typing_extensions import override, Self

import os
import errno
import stat
from io import BytesIO, BufferedReader
from urllib.parse import quote as url_quote
from urllib.parse import unquote as url_unquote

from moin.constants.keys import NAME, ITEMID, REVID, MTIME, SIZE, CONTENTTYPE, HASH_ALGORITHM
from moin.storage.error import ReadOnlyBackendError
from moin.utils.mimetype import MimeType
from . import BackendBase

NAME_SEP = "/"


class Backend(BackendBase):
    """
    Expose part of the filesystem (read-only).
    """

    @override
    @classmethod
    def from_uri(cls, uri: str) -> Self:
        return cls(uri)

    def __init__(self, path: str | os.PathLike) -> None:
        """
        :param path: base directory (all files/dirs below will be exposed)
        """
        self.path = str(path)

    @property
    @override
    def read_only(self) -> bool:
        return True

    @override
    def create(self) -> None:
        raise ReadOnlyBackendError("backend is read-only!")

    @override
    def destroy(self) -> None:
        raise ReadOnlyBackendError("backend is read-only!")

    @override
    def open(self) -> None:
        pass

    @override
    def close(self) -> None:
        pass

    def _mkpath(self, key: str) -> tuple[str, str]:
        """
        key -> itemname, absolute path (strip mtime)
        """
        # XXX unsafe keys?
        try:
            itemname, mtime = key.rsplit(".", 1)
        except ValueError:
            # we only generate revids that look like path.mtime,
            # so if the split does not work, the revid is invalid
            # and we raise KeyError like if the rev is not there
            raise KeyError(key)
        # We get NAME_SEP and need to replace it with os.sep to make valid paths:
        if os.sep == NAME_SEP:
            relpath = itemname
        else:
            relpath = itemname.replace(NAME_SEP, os.sep)
        return itemname, os.path.join(self.path, relpath)

    def _mkkey(self, path: str) -> tuple[str, int]:
        """
        absolute path -> itemname, mtime
        """
        st = os.stat(path)
        root = self.path
        assert path.startswith(root)
        relpath = path[len(root) + 1 :]
        # we always want to give NAME_SEP-separated names (not backslash):
        if os.sep == NAME_SEP:
            itemname = relpath
        else:
            itemname = relpath.replace(os.sep, NAME_SEP)
        mtime = int(st.st_mtime)
        return itemname, mtime

    def _encode(self, key: str) -> str:
        """
        we need to get rid of slashes in revids because we put them into URLs
        and it would confuse the URL routing.
        """
        return url_quote(key, safe="")

    def _decode(self, qkey: str) -> str:
        return url_unquote(qkey)

    def _get_meta(self, itemname, path) -> dict[str, Any]:
        try:
            st = os.stat(path)
        except OSError as e:
            if e.errno == errno.ENOENT:
                raise KeyError(itemname)
            raise
        meta: dict[str, Any] = {}
        meta[NAME] = itemname
        meta[MTIME] = int(st.st_mtime)  # use int, not float
        meta[REVID] = str(self._encode("%s.%d" % (meta[NAME], meta[MTIME])))
        meta[ITEMID] = meta[REVID]
        meta[HASH_ALGORITHM] = ""  # XXX crap, but sendfile needs it for etag
        if stat.S_ISDIR(st.st_mode):
            # directory
            # we create a virtual wiki page listing links to subitems:
            ct = "text/x.moin.wiki;charset=utf-8"
            size = 0
        elif stat.S_ISREG(st.st_mode):
            # normal file
            ct = str(MimeType.from_filename(itemname).content_type())
            size = int(st.st_size)  # use int instead of long
        else:
            # symlink, device file, etc.
            ct = "application/octet-stream"
            size = 0
        meta[CONTENTTYPE] = ct
        meta[SIZE] = size
        return meta

    def _make_directory_page(self, path: str) -> str:
        try:
            dirs = []
            files = []
            names = os.listdir(path)
            for name in names:
                filepath = os.path.join(path, name)
                if os.path.isdir(filepath):
                    dirs.append(name)
                else:
                    files.append(name)
            lines = ["= Directory contents =", " * [[../]]"]
            lines.extend(f" * [[/{name}|{name}/]]" for name in sorted(dirs))
            lines.extend(f" * [[/{name}|{name}]]" for name in sorted(files))
            lines.append("")
            content = "\r\n".join(lines)
        except OSError as err:
            content = str(err)
        return content

    def _get_data(self, itemname: str, path: str) -> BufferedReader | BytesIO:
        try:
            st = os.stat(path)
            if stat.S_ISDIR(st.st_mode):
                data = self._make_directory_page(path)
                return BytesIO(data.encode("utf-8"))
            elif stat.S_ISREG(st.st_mode):
                return open(path, "rb")
            else:
                return BytesIO(b"")
        except OSError as e:
            if e.errno == errno.ENOENT:
                raise KeyError(itemname)
            raise

    @override
    def __iter__(self) -> Iterator[str]:
        # Note: Instead of just yielding the relative <path>, yield <path>.<mtime>,
        # so if the file is updated, the revid will change (and the indexer's
        # update() method can efficiently update the index).
        for dirpath, dirnames, filenames in os.walk(self.path):
            key, mtime = self._mkkey(dirpath)
            if 1:  # key:
                yield self._encode("%s.%d" % (key, mtime))
            for filename in filenames:
                yield self._encode("%s.%d" % self._mkkey(os.path.join(dirpath, filename)))

    @override
    def retrieve(self, metaid: str) -> tuple[Any, Any]:
        key = self._decode(metaid)
        itemname, path = self._mkpath(key)
        meta = self._get_meta(itemname, path)
        data = self._get_data(itemname, path)
        return meta, data

    @override
    def retrieve_meta(self, metaid: str) -> dict[str, Any]:
        key = self._decode(metaid)
        itemname, path = self._mkpath(key)
        return self._get_meta(itemname, path)

    @override
    def store(self, meta: dict[str, Any], data) -> str:
        raise ReadOnlyBackendError("backend is read-only!")

    @override
    def remove(self, metaid: str, destroy_data: bool = False) -> None:
        raise ReadOnlyBackendError("backend is read-only!")
