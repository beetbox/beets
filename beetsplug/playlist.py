from __future__ import annotations

import os
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

import confuse

import beets
from beets.dbcore.pathutils import normalize_path_for_db
from beets.dbcore.query import InQuery
from beets.plugins import BeetsPlugin
from beets.util import path_as_posix

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from beets.dbcore.query import FieldQueryType
    from beets.library import Item, Library


def is_m3u_file(path: str) -> bool:
    return Path(path).suffix.lower() in {".m3u", ".m3u8"}


class PlaylistQuery(InQuery[bytes]):
    """Matches files listed by a playlist file."""

    @property
    def subvals(self) -> Sequence[bytes]:
        return [normalize_path_for_db(p) for p in self.pattern]

    def __init__(self, _, pattern: str, __) -> None:
        config = beets.config["playlist"]

        # Get the full path to the playlist
        playlist_paths = (
            pattern,
            os.path.abspath(
                os.path.join(
                    config["playlist_dir"].as_filename(), f"{pattern}.m3u"
                )
            ),
        )

        paths = []
        for playlist_path in playlist_paths:
            if not is_m3u_file(playlist_path):
                # This is not am M3U playlist, skip this candidate
                continue

            try:
                with open(beets.util.syspath(playlist_path), mode="rb") as f:
                    if config["relative_to"].get() == "library":
                        relative_to = beets.config["directory"].as_filename()
                    elif config["relative_to"].get() == "playlist":
                        relative_to = os.path.dirname(playlist_path)
                    else:
                        relative_to = config["relative_to"].as_filename()
                    relative_to_bytes = beets.util.bytestring_path(relative_to)

                    for line in f:
                        line = line.rstrip()
                        if not line or line.startswith(b"#"):
                            # ignore blank lines, comments, and extm3u extension
                            continue

                        path = beets.util.normpath(
                            os.path.join(relative_to_bytes, line)
                        )
                        paths.append(path)
                        # macOS can resolve both forms to the same file.
                        if sys.platform == "darwin":
                            decoded = os.fsdecode(path)
                            for form in ("NFC", "NFD"):
                                normalized = unicodedata.normalize(
                                    form, decoded
                                )
                                if normalized != decoded:
                                    paths.append(os.fsencode(normalized))
                    break
            except OSError:
                paths.clear()
                continue
        super().__init__("path", paths)


class PlaylistPlugin(BeetsPlugin):
    item_queries: ClassVar[dict[str, FieldQueryType]] = {
        "playlist": PlaylistQuery
    }

    changes: dict[bytes, bytes | None]

    def __init__(self) -> None:
        super().__init__()
        self.config.add(
            {
                "auto": False,
                "playlist_dir": ".",
                "relative_to": "library",
                "forward_slash": False,
            }
        )

        self.playlist_dir = self.config["playlist_dir"].as_filename()
        self.changes = {}

        relative_to_val: Literal["library", "playlist"] | Path = self.config[
            "relative_to"
        ].get(
            confuse.OneOf(
                [confuse.Choice(["library", "playlist"]), confuse.Path()]
            )
        )
        if relative_to_val == "playlist":
            relative_to = None
        else:
            if relative_to_val == "library":
                relative_to_filename = beets.config["directory"].as_filename()
            else:
                relative_to_filename = self.config["relative_to"].as_filename()
            relative_to = beets.util.bytestring_path(relative_to_filename)
        self.relative_to = relative_to

        if self.config["auto"]:
            self.register_listener("item_moved", self.item_moved)
            self.register_listener("item_removed", self.item_removed)
            self.register_listener("cli_exit", self.cli_exit)

    def item_moved(self, item: Item, source: bytes, destination: bytes) -> None:
        self.changes[source] = destination

    def item_removed(self, item: Item) -> None:
        if not os.path.exists(beets.util.syspath(item.path)):
            self.changes[item.path] = None

    def cli_exit(self, lib: Library) -> None:
        for playlist in self.find_playlists():
            self._log.info("Updating playlist: {}", playlist)
            base_dir = beets.util.bytestring_path(
                self.relative_to
                if self.relative_to
                else os.path.dirname(playlist)
            )

            try:
                self.update_playlist(playlist, base_dir)
            except beets.util.FilesystemError:
                self._log.error("Failed to update playlist: {}", playlist)

    def find_playlists(self) -> Iterator[str]:
        """Find M3U playlists in the playlist directory."""
        playlist_dir = beets.util.syspath(self.playlist_dir)
        try:
            dir_contents = os.listdir(playlist_dir)
        except OSError:
            self._log.warning(
                "Unable to open playlist directory {.playlist_dir}", self
            )
            return

        for filename in dir_contents:
            if is_m3u_file(filename):
                yield os.path.join(self.playlist_dir, filename)

    def update_playlist(self, filename: str, base_dir: bytes) -> None:
        """Find M3U playlists in the specified directory."""
        changes = 0
        deletions = 0

        with tempfile.NamedTemporaryFile(mode="w+b", delete=False) as tempfp:
            new_playlist = tempfp.name
            with open(filename, mode="rb") as fp:
                for line in fp:
                    original_path = line.rstrip(b"\r\n")

                    # Ensure that path from playlist is absolute
                    is_relative = not os.path.isabs(line)
                    if is_relative:
                        lookup = os.path.join(base_dir, original_path)
                    else:
                        lookup = original_path

                    try:
                        new_path = self.changes[beets.util.normpath(lookup)]
                    except KeyError:
                        if self.config["forward_slash"]:
                            line = path_as_posix(line)
                        tempfp.write(line)
                    else:
                        if new_path is None:
                            # Item has been deleted
                            deletions += 1
                            continue

                        changes += 1
                        if is_relative:
                            new_path = os.path.relpath(new_path, base_dir)
                        line = line.replace(original_path, new_path)
                        if self.config["forward_slash"]:
                            line = path_as_posix(line)
                        tempfp.write(line)

        if changes or deletions:
            self._log.info(
                "Updated playlist {} ({} changes, {} deletions)",
                filename,
                changes,
                deletions,
            )
            beets.util.copy(new_playlist, filename, replace=True)
        beets.util.remove(new_playlist)
