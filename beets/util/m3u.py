"""Provides utilities to read, write and manipulate m3u playlist files."""

from __future__ import annotations

import traceback
from typing import TYPE_CHECKING

from beets.util import FilesystemError, mkdirall, normpath, syspath

if TYPE_CHECKING:
    from beets.util import PathLike


class EmptyPlaylistError(Exception):
    """Raised when a playlist file without media files is saved or loaded."""


class M3UFile:
    """Reads and writes m3u or m3u8 playlist files."""

    media_list: list[bytes]

    def __init__(self, path: PathLike) -> None:
        """``path`` is the absolute path to the playlist file.

        The playlist file type, m3u or m3u8 is determined by 1) the ending
        being m3u8 and 2) the file paths contained in the list being utf-8
        encoded. Since the list is passed from the outside, this is currently
        out of control of this class.
        """
        self.path = path
        self.extm3u = False
        self.media_list = []

    def load(self) -> None:
        """Reads the m3u file from disk and sets the object's attributes."""
        pl_normpath = normpath(self.path)
        try:
            with open(syspath(pl_normpath), "rb") as pl_file:
                raw_contents = pl_file.readlines()
        except OSError as exc:
            raise FilesystemError(
                exc, "read", (pl_normpath,), traceback.format_exc()
            )

        if not raw_contents:
            raise EmptyPlaylistError

        self.extm3u = raw_contents[0].rstrip() == b"#EXTM3U"
        lines = raw_contents[1:] if self.extm3u else raw_contents
        for line in lines:
            stripped = line.rstrip()
            if not stripped or stripped.startswith(b"#"):
                # Support for specific EXTM3U comments could be added here.
                continue
            self.media_list.append(normpath(stripped))
        if not self.media_list:
            raise EmptyPlaylistError

    def set_contents(
        self, media_list: list[bytes], extm3u: bool = True
    ) -> None:
        """Sets self.media_list to a list of media file paths.

        Also sets additional flags, changing the final m3u-file's format.

        ``media_list`` is a list of paths to media files that should be added
        to the playlist (relative or absolute paths, that's the responsibility
        of the caller). By default the ``extm3u`` flag is set, to ensure a
        save-operation writes an m3u-extended playlist (comment "#EXTM3U" at
        the top of the file).
        """
        self.media_list = media_list
        self.extm3u = extm3u

    def write(self) -> None:
        """Writes the m3u file to disk.

        Handles the creation of potential parent directories.
        """
        header = [b"#EXTM3U"] if self.extm3u else []
        if not self.media_list:
            raise EmptyPlaylistError
        contents = header + self.media_list
        pl_normpath = normpath(self.path)
        mkdirall(pl_normpath)

        try:
            with open(syspath(pl_normpath), "wb") as pl_file:
                for line in contents:
                    pl_file.write(line + b"\n")
                pl_file.write(b"\n")  # Final linefeed to prevent noeol file.
        except OSError as exc:
            raise FilesystemError(
                exc, "create", (pl_normpath,), traceback.format_exc()
            )
