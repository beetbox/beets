"""Allows beets to embed album art into file metadata."""

from __future__ import annotations

import os
import tempfile
from mimetypes import guess_extension
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import mediafile
import requests

from beets import config, ui
from beets.exceptions import UserError
from beets.plugins import BeetsPlugin
from beets.ui import print_
from beets.util import normpath, syspath
from beets.util.artresizer import ArtResizer
from beetsplug._utils import art

if TYPE_CHECKING:
    from collections.abc import Sequence

    from beets.importer import ImportSession, ImportTask
    from beets.library import Album, Item, LibModel, Library


class EmbedArtCLIOpts(Protocol):
    file: str | None
    limit: int | None
    url: str | None
    yes: bool | None


class ExtractArtCLIOpts(Protocol):
    associate: bool | None
    filename: str | None
    limit: int | None
    outpath: str | None


class ClearArtCLIOpts(Protocol):
    limit: int | None
    yes: bool | None


def _confirm(objs: Sequence[LibModel], album: bool) -> bool:
    """Show the list of affected objects (items or albums) and confirm
    that the user wants to modify their artwork.

    `album` is a Boolean indicating whether these are albums (as opposed
    to items).
    """
    noun = "album" if album else "file"
    prompt = (
        "Modify artwork for"
        f" {len(objs)} {noun}{'s' if len(objs) > 1 else ''} (Y/n)?"
    )

    # Show all the items or albums.
    for obj in objs:
        print_(format(obj))

    # Confirm with user.
    return ui.input_yn(prompt)


class EmbedCoverArtPlugin(BeetsPlugin):
    """Allows albumart to be embedded into the actual files."""

    def __init__(self) -> None:
        super().__init__()
        self.config.add(
            {
                "maxwidth": 0,
                "auto": True,
                "compare_threshold": 0,
                "ifempty": False,
                "remove_art_file": False,
                "quality": 0,
                "clearart_on_import": False,
                "resize_existing": False,
            }
        )

        if self.config["maxwidth"].get(int) and not ArtResizer.shared.local:
            self.config["maxwidth"] = 0
            self._log.warning(
                "ImageMagick or PIL not found; 'maxwidth' option ignored"
            )
        if (
            self.config["compare_threshold"].get(int)
            and not ArtResizer.shared.can_compare
        ):
            self.config["compare_threshold"] = 0
            self._log.warning(
                "ImageMagick 6.8.7 or higher not installed; "
                "'compare_threshold' option ignored"
            )

        self.register_listener("art_set", self.process_album)

        if self.config["clearart_on_import"].get(bool):
            self.register_listener("import_task_files", self.import_task_files)

        if self.config["resize_existing"].get(bool):
            if self.config["maxwidth"].get(int):
                self.register_listener(
                    "album_imported", self.resize_existing_album
                )
            else:
                self._log.warning(
                    "'resize_existing' needs 'maxwidth' to be set: ignoring it"
                )

    def commands(self) -> list[ui.Subcommand]:
        # Embed command.
        embed_cmd = ui.Subcommand(
            "embedart", help="embed image files into file metadata"
        )
        embed_cmd.parser.add_option(
            "-f", "--file", metavar="PATH", help="the image file to embed"
        )

        embed_cmd.parser.add_option(
            "-y", "--yes", action="store_true", help="skip confirmation"
        )

        embed_cmd.parser.add_option(
            "-u",
            "--url",
            metavar="URL",
            help="the URL of the image file to embed",
        )

        maxwidth = self.config["maxwidth"].get(int)
        quality = self.config["quality"].get(int)
        compare_threshold = self.config["compare_threshold"].get(int)
        ifempty = self.config["ifempty"].get(bool)

        def embed_func(
            lib: Library, opts: EmbedArtCLIOpts, args: list[str]
        ) -> None:
            if opts.file:
                imagepath = normpath(Path(opts.file))
                if not imagepath.is_file():
                    raise UserError(f"image file {imagepath} not found")

                items = lib.items(args, limit=opts.limit)

                # Confirm with user.
                if not opts.yes and not _confirm(items, not opts.file):
                    return

                for item in items:
                    art.embed_item(
                        self._log,
                        item,
                        imagepath,
                        maxwidth,
                        None,
                        compare_threshold,
                        ifempty,
                        quality=quality,
                    )
            elif opts.url:
                try:
                    response = requests.get(opts.url, timeout=5)
                    response.raise_for_status()
                except requests.exceptions.RequestException as e:
                    self._log.error("{}", e)
                    return
                extension = guess_extension(response.headers["Content-Type"])
                if extension is None:
                    self._log.error("Invalid image file")
                    return
                file = f"image{extension}"
                tempimg = Path(tempfile.gettempdir()) / file
                try:
                    with tempimg.open("wb") as f:
                        f.write(response.content)
                except Exception as e:
                    self._log.error("Unable to save image: {}", e)
                    return
                items = lib.items(args, limit=opts.limit)
                # Confirm with user.
                if not opts.yes and not _confirm(items, not opts.url):
                    tempimg.unlink()
                    return
                for item in items:
                    art.embed_item(
                        self._log,
                        item,
                        tempimg,
                        maxwidth,
                        None,
                        compare_threshold,
                        ifempty,
                        quality=quality,
                    )
                tempimg.unlink()
            else:
                albums = lib.albums(args, limit=opts.limit)
                # Confirm with user.
                if not opts.yes and not _confirm(albums, not opts.file):
                    return
                for album in albums:
                    art.embed_album(
                        self._log,
                        album,
                        maxwidth,
                        False,
                        compare_threshold,
                        ifempty,
                        quality=quality,
                    )
                    self.remove_artfile(album)

        embed_cmd.parser.add_limit_option()
        embed_cmd.func = embed_func

        # Extract command.
        extract_cmd = ui.Subcommand(
            "extractart", help="extract an image from file metadata"
        )
        extract_cmd.parser.add_option(
            "-o", dest="outpath", help="image output file"
        )
        extract_cmd.parser.add_option(
            "-n",
            dest="filename",
            help="image filename to create for all matched albums",
        )
        extract_cmd.parser.add_option(
            "-a",
            dest="associate",
            action="store_true",
            help="associate the extracted images with the album",
        )

        def extract_func(
            lib: Library, opts: ExtractArtCLIOpts, args: list[str]
        ) -> None:
            if opts.outpath:
                art.extract_first(
                    self._log,
                    normpath(Path(opts.outpath)),
                    lib.items(args, limit=opts.limit),
                )
            else:
                filename = Path(opts.filename or config["art_filename"].get())
                if filename.parent != Path():
                    self._log.error(
                        "Only specify a name rather than a path for -n"
                    )
                    return
                for album in lib.albums(args, limit=opts.limit):
                    if opts.associate and (
                        artpath := art.extract_first(
                            self._log, album.filepath / filename, album.items()
                        )
                    ):
                        album.set_art(artpath)
                        album.store()

        extract_cmd.parser.add_limit_option()
        extract_cmd.func = extract_func

        # Clear command.
        clear_cmd = ui.Subcommand(
            "clearart", help="remove images from file metadata"
        )
        clear_cmd.parser.add_option(
            "-y", "--yes", action="store_true", help="skip confirmation"
        )

        def clear_func(
            lib: Library, opts: ClearArtCLIOpts, args: list[str]
        ) -> None:
            items = lib.items(args, limit=opts.limit)
            # Confirm with user.
            if not opts.yes and not _confirm(items, False):
                return
            art.clear(self._log, lib, args, opts.limit)

        clear_cmd.parser.add_limit_option()
        clear_cmd.func = clear_func

        return [embed_cmd, extract_cmd, clear_cmd]

    def process_album(self, album: Album) -> None:
        """Automatically embed art after art has been set"""
        if self.config["auto"] and ui.should_write():
            max_width = self.config["maxwidth"].get(int)
            art.embed_album(
                self._log,
                album,
                max_width,
                True,
                self.config["compare_threshold"].get(int),
                self.config["ifempty"].get(bool),
            )
            self.remove_artfile(album)

    def resize_existing_album(self, lib: Library, album: Album) -> None:
        """Downscale the embedded images of an imported album that are wider
        than ``maxwidth``, whether or not new art was fetched.
        """
        if not ui.should_write():
            return  # Respect `import: write: no`.

        for item in album.items():
            self.resize_existing_item(item)

    def resize_existing_item(self, item: Item) -> None:
        """Shrink the item's embedded images that are wider than ``maxwidth``.

        The images that are small enough are kept as they are, and the type
        and description of every image are preserved.
        """
        try:
            mf = mediafile.MediaFile(syspath(item.path))
        except mediafile.UnreadableFileError as exc:
            self._log.warning("Could not read {.filepath}: {}", item, exc)
            return

        originals = mf.images
        images = [self._downscale(item, image) for image in originals]
        if any(new is not old for new, old in zip(images, originals)):
            item.try_write(tags={"images": images})

    def _downscale(self, item: Item, image: mediafile.Image) -> mediafile.Image:
        """Return `image` resized to ``maxwidth``, or `image` itself if it
        does not need to be (or cannot be) resized.
        """
        if image.mime_type not in ("image/jpeg", "image/png"):
            return image  # Only JPEG and PNG can be safely re-encoded.

        maxwidth = self.config["maxwidth"].get(int)
        suffix = guess_extension(image.mime_type) or ".jpg"
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / f"art{suffix}"
            path.write_bytes(image.data)

            size = ArtResizer.shared.get_size(path)
            if size is None:
                self._log.warning(
                    "Could not get the size of an embedded image in {.filepath}:"
                    " leaving it as it is",
                    item,
                )
                return image
            if size[0] <= maxwidth:
                return image

            self._log.debug(
                "Resizing embedded art of {.filepath} to {} pixels wide",
                item,
                maxwidth,
            )
            resized = ArtResizer.shared.resize(
                maxwidth,
                path,
                path_out=Path(tmpdir) / f"resized{suffix}",
                quality=self.config["quality"].get(int),
            )
            if resized == path:
                return image  # The resizer failed and already logged why.

            return mediafile.Image(
                resized.read_bytes(), desc=image.desc, type=image.type
            )

    def remove_artfile(self, album: Album) -> None:
        """Possibly delete the album art file for an album (if the
        appropriate configuration option is enabled).
        """
        if (
            self.config["remove_art_file"]
            and album.artpath
            and os.path.isfile(syspath(album.artpath))
        ):
            self._log.debug("Removing album art file for {}", album)
            os.remove(syspath(album.artpath))
            album.artpath = None
            album.store()

    def import_task_files(
        self, session: ImportSession, task: ImportTask
    ) -> None:
        """Automatically clearart of imported files."""
        for item in task.imported_items():
            self._log.debug("clearart-on-import {.filepath}", item)
            art.clear_item(item, self._log)
