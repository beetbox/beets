from __future__ import annotations

import ctypes
import sys
from typing import TYPE_CHECKING, Any, ClassVar
from unittest import mock

import pytest

from beets import importer
from beets.test.helper import (
    AutotagImportHelper,
    IOMixin,
    PluginMixin,
    PluginTestHelper,
)
from beetsplug.fetchart import CoverArtArchive, FetchArtPlugin, FileSystem

if TYPE_CHECKING:
    from pathlib import Path


class TestFetchartImport(PluginMixin, AutotagImportHelper):
    plugin = "fetchart"
    preload_plugin = False
    plugin_defaults: ClassVar[Any] = {"sources": ["filesystem", "coverart"]}

    def setup_beets(self):
        super().setup_beets()

        self.prepare_album_for_import(1)
        self.setup_importer()

        self.local_art_patcher = mock.patch.object(
            FileSystem, "get", autospec=True, return_value=iter(())
        )
        self.local_art_mock = self.local_art_patcher.start()
        self.remote_art_patcher = mock.patch.object(
            CoverArtArchive, "get", autospec=True, return_value=iter(())
        )
        self.remote_art_mock = self.remote_art_patcher.start()

    def teardown_beets(self):
        super().teardown_beets()
        self.local_art_patcher.stop()
        self.remote_art_patcher.stop()

    def test_asis_skips_network_sources(self):
        self.importer.add_choice(importer.Action.ASIS)
        with self.configure_plugin(self.plugin_defaults):
            self.importer.run()
        self.local_art_mock.assert_called()
        self.remote_art_mock.assert_not_called()

    def test_apply_uses_network_sources(self):
        self.importer.add_choice(importer.Action.APPLY)
        with self.configure_plugin(self.plugin_defaults):
            self.importer.run()
        self.local_art_mock.assert_called()
        self.remote_art_mock.assert_called()

    def test_fetch_for_asis_uses_network_sources(self):
        self.importer.add_choice(importer.Action.ASIS)
        with self.configure_plugin(
            self.plugin_defaults | {"fetch_for_asis": True}
        ):
            self.importer.run()
        self.local_art_mock.assert_called()
        self.remote_art_mock.assert_called()


class TestFetchartCli(IOMixin, PluginTestHelper):
    plugin = "fetchart"

    def setup_beets(self):
        super().setup_beets()
        self.config["fetchart"]["cover_names"] = "c\xc3\xb6ver.jpg"
        self.config["art_filename"] = "mycover"
        self.album = self.add_album()
        self.album.filepath.mkdir(parents=True)

    def cover_path(self, ext: str = "jpg"):
        return self.album.filepath / f"mycover.{ext}"

    def check_cover_is_stored(self, ext: str = "jpg"):
        cover_path = self.cover_path(ext)
        assert cover_path == self.album.art_filepath
        assert cover_path.read_text() == "IMAGE"

    def hide_file_windows(self, path: Path) -> None:
        if sys.platform == "win32":
            hidden_mask = 2
            assert ctypes.windll.kernel32.SetFileAttributesW(
                str(path), hidden_mask
            )

    def test_set_art_from_folder(self):
        (self.album.filepath / "c\xc3\xb6ver.jpg").write_text("IMAGE")

        self.run_command("fetchart")

        self.album.load()
        self.check_cover_is_stored()

    def test_filesystem_does_not_pick_up_folder(self):
        self.run_command("fetchart")
        self.album.load()
        assert self.album["artpath"] is None

    def test_filesystem_does_not_pick_up_ignored_file(self):
        (self.album.filepath / "co_ver.jpg").write_text("IMAGE")
        self.config["ignore"] = ["*_*"]
        self.run_command("fetchart")
        self.album.load()
        assert self.album["artpath"] is None

    def test_filesystem_picks_up_non_ignored_file(self):
        (self.album.filepath / "cover.jpg").write_text("IMAGE")
        self.config["ignore"] = ["*_*"]
        self.run_command("fetchart")
        self.album.load()
        self.check_cover_is_stored()

    def test_filesystem_does_not_pick_up_hidden_file(self):
        path = self.album.filepath / ".cover.jpg"
        path.write_text("IMAGE")
        self.hide_file_windows(path)
        self.config["ignore"] = []  # By default, ignore includes '.*'.
        self.config["ignore_hidden"] = True
        self.run_command("fetchart")
        self.album.load()
        assert self.album["artpath"] is None

    def test_filesystem_picks_up_non_hidden_file(self):
        (self.album.filepath / "cover.jpg").write_text("IMAGE")
        self.config["ignore_hidden"] = True
        self.run_command("fetchart")
        self.album.load()
        self.check_cover_is_stored()

    def test_filesystem_picks_up_hidden_file(self):
        path = self.album.filepath / ".cover.jpg"
        path.write_text("IMAGE")
        self.hide_file_windows(path)
        self.config["ignore"] = []  # By default, ignore includes '.*'.
        self.config["ignore_hidden"] = False
        self.run_command("fetchart")
        self.album.load()
        self.check_cover_is_stored()

    def test_filesystem_picks_up_webp_file(self):
        (self.album.filepath / "cover.webp").write_text("IMAGE")
        self.run_command("fetchart")
        self.album.load()
        self.check_cover_is_stored("webp")

    def test_filesystem_picks_up_png_file(self):
        (self.album.filepath / "cover.png").write_text("IMAGE")
        self.run_command("fetchart")
        self.album.load()
        self.check_cover_is_stored("png")

    def test_colorization(self):
        self.config["ui"]["color"] = True
        out = self.run_with_output("fetchart")
        assert out == " - the älbum: \x1b[1;31mno art found\x1b[39;49;00m\n"

    def test_set_art_oserror_is_handled_gracefully(self):
        """OSError (e.g. PermissionError) in set_art is logged as a warning,
        not an unhandled crash. Regression test for #6193.
        """
        (self.album.filepath / "c\xc3\xb6ver.jpg").write_text("IMAGE")
        with mock.patch(
            "beets.library.Album.set_art",
            side_effect=PermissionError("[WinError 32] file in use"),
        ):
            out = self.run_with_output("fetchart")
        self.album.load()
        assert "error writing album art" in out
        assert self.album["artpath"] is None

    def test_sources_is_a_string(self):
        self.config["fetchart"].set({"sources": "filesystem"})
        fa = FetchArtPlugin()
        assert len(fa.sources) == 1
        assert isinstance(fa.sources[0], FileSystem)

    def test_sources_is_an_asterisk(self):
        self.config["fetchart"].set({"sources": "*"})
        fa = FetchArtPlugin()
        assert len(fa.sources) == 10

    def test_sources_is_a_string_list(self):
        self.config["fetchart"].set({"sources": ["filesystem", "coverart"]})
        fa = FetchArtPlugin()
        assert len(fa.sources) == 3

    def test_sources_is_a_mapping_list(self):
        self.config["fetchart"].set(
            {"sources": {"filesystem": "*", "coverart": "*"}}
        )
        fa = FetchArtPlugin()
        assert len(fa.sources) == 3

    def test_cover_format_normalizes_alias_and_reformats_rgba_png(self):
        from beets.util.artresizer import ArtResizer, PILBackend
        from beetsplug.fetchart import Candidate

        self.config["fetchart"].set(
            {"cover_format": "jpg", "deinterlace": True}
        )
        fa = FetchArtPlugin()
        assert fa.cover_format == "JPEG"

        image_mod = pytest.importorskip("PIL.Image")

        src = self.album.filepath / "rgba_cover.png"
        image_mod.new("RGBA", (32, 32), (10, 20, 30, 128)).save(src)

        resizer = ArtResizer()
        resizer.local_method = PILBackend()
        candidate = Candidate(log=fa._log, path=src, source_name="filesystem")

        with (
            mock.patch.object(ArtResizer, "shared", resizer),
            mock.patch.object(
                resizer, "deinterlace", wraps=resizer.deinterlace
            ) as deinterlace_mock,
        ):
            candidate.resize(fa)

        assert candidate.path is not None
        assert candidate.path.suffix == ".jpg"
        assert resizer.get_format(candidate.path) == "JPEG"
        deinterlace_mock.assert_not_called()

        self.config["fetchart"].set(
            {"cover_format": " png ", "deinterlace": False}
        )
        fa_png = FetchArtPlugin()
        assert fa_png.cover_format == "PNG"
        candidate_png = Candidate(
            log=fa_png._log, path=candidate.path, source_name="filesystem"
        )
        with mock.patch.object(ArtResizer, "shared", resizer):
            candidate_png.resize(fa_png)
        assert candidate_png.path is not None
        assert candidate_png.path.suffix == ".png"
        assert resizer.get_format(candidate_png.path) == "PNG"
