"""Regression test for #1695: embedart must not remove the art file before
other ``art_set`` listeners (like thumbnails) have used it.
"""

from unittest.mock import Mock, patch

from beets import plugins
from beets.test import _common
from beets.test.helper import BeetsTestCase, PluginMixin
from beetsplug.thumbnails import ThumbnailsPlugin


class ArtSetOrderTest(PluginMixin, BeetsTestCase):
    plugin = "embedart"
    preload_plugin = False

    def _run(self, order):
        seen = {}

        def spy(plugin, album):
            path = album.art_filepath
            seen["exists"] = bool(path and path.exists())

        self.config["embedart"]["remove_art_file"] = True
        album = self.add_album_fixture()
        src = self.temp_path / "cover.jpg"
        src.write_bytes((_common.RSRC / "image-2x3.jpg").read_bytes())

        with (
            patch.object(
                ThumbnailsPlugin, "_check_local_ok", Mock(return_value=True)
            ),
            patch.object(ThumbnailsPlugin, "process_album", spy),
        ):
            self.config["plugins"] = list(order)
            plugins.load_plugins()
            try:
                album.set_art(src)
                plugins.send("cli_exit", lib=self.lib)
            finally:
                self.unload_plugins()

        assert seen["exists"], "thumbnails did not find the art file"
        assert not self.lib.get_album(album.id).artpath

    def test_embedart_then_thumbnails(self):
        self._run(("embedart", "thumbnails"))

    def test_thumbnails_then_embedart(self):
        self._run(("thumbnails", "embedart"))
