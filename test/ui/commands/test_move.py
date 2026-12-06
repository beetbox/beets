import os
import shutil
from pathlib import Path

from beets import library
from beets.test.helper import BeetsTestCase, IOMixin


class MoveTest(IOMixin, BeetsTestCase):
    def setUp(self):
        super().setUp()

        self.initial_item_path = self.lib_path / "srcfile"
        shutil.copy(self.resource_path, self.initial_item_path)

        # Add a file to the library but don't copy it in yet.
        self.i = library.Item.from_path(self.initial_item_path)
        self.lib.add(self.i)
        self.album = self.lib.add_album([self.i])

        # Alternate destination directory.
        self.otherdir = self.temp_path / "testotherdir"
        self.otherdir.mkdir()
        self.item_moved_to = self.otherdir / "Compilations"

    def test_move_item(self):
        self.run_command("move")
        self.i.load()
        assert b"libdir" in self.i.path
        assert self.i.filepath.exists()
        assert not self.initial_item_path.exists()

    def test_copy_item(self):
        self.run_command("move", "-c")
        self.i.load()
        assert b"libdir" in self.i.path
        assert self.i.filepath.exists()
        assert self.initial_item_path.exists()

    def test_move_album(self):
        self.run_command("move", "-a")
        self.i.load()
        assert b"libdir" in self.i.path
        assert self.i.filepath.exists()
        assert not self.initial_item_path.exists()

    def test_copy_album(self):
        self.run_command("move", "-a", "-c")
        self.i.load()
        assert b"libdir" in self.i.path
        assert self.i.filepath.exists()
        assert self.initial_item_path.exists()

    def test_move_item_custom_dir(self):
        self.run_command("move", "--dest", str(self.otherdir))
        self.i.load()
        assert b"testotherdir" in self.i.path
        assert self.i.filepath.exists()
        assert not self.initial_item_path.exists()

    def test_move_album_custom_dir(self):
        self.run_command("move", "-a", "--dest", str(self.otherdir))
        self.i.load()
        assert b"testotherdir" in self.i.path
        assert self.i.filepath.exists()
        assert not self.initial_item_path.exists()

    def test_move_album_custom_dir_timid(self):
        self.io.addinput("s")  # select
        self.io.addinput("y")  # yes
        self.run_command("move", "-a", "--dest", str(self.otherdir), "-t")
        self.i.load()
        assert b"testotherdir" in self.i.path
        assert self.i.filepath.exists()
        assert not self.initial_item_path.exists()

    def test_pretend_move_item(self):
        self.run_command("move", "--dest", str(self.otherdir), "-p")
        self.i.load()
        assert self.i.filepath == self.initial_item_path

    def test_pretend_move_album(self):
        self.run_command("move", "-a", "-p")
        self.i.load()
        assert self.i.filepath == self.initial_item_path

    def test_export_item_custom_dir(self):
        self.run_command("move", "--dest", str(self.otherdir), "-e")
        self.i.load()
        assert self.i.filepath == self.initial_item_path
        assert self.item_moved_to.exists()

    def test_export_album_custom_dir(self):
        self.run_command("move", "--dest", str(self.otherdir), "-a", "-e")
        self.i.load()
        assert self.i.filepath == self.initial_item_path
        assert self.item_moved_to.exists()

    def test_pretend_export_item(self):
        self.run_command("move", "--dest", str(self.otherdir), "-e", "-p")
        self.i.load()
        assert self.i.filepath == self.initial_item_path
        assert not self.item_moved_to.exists()

    def test_move_missing_singleton_continues(self):
        self.i.load()
        old_path = self.i.filepath
        old_path.unlink()
        self.run_command("move")
        self.i.load()
        assert self.i.filepath == old_path

    def test_move_album_with_missing_track(self):
        self.i.load()
        old_i_path = self.i.filepath
        old_i_path.unlink()

        i2_path = self.lib_path / "srcfile2"
        shutil.copy(self.resource_path, i2_path)
        i2 = library.Item.from_path(i2_path)
        self.lib.add(i2)
        i2.album_id = self.album.id
        i2.store()

        self.run_command("move", "-a")
        self.i.load()
        i2.load()
        assert self.i.filepath == old_i_path
        assert i2.filepath.is_relative_to(self.lib_path)
        assert i2.filepath.exists()

    def test_move_item_skips_missing_file(self):
        self.i.load()
        old_path = self.i.filepath
        old_path.unlink()
        self.i.move()
        assert self.i.filepath == old_path

    def _add_other_item(self, name):
        path = self.lib_path / name
        shutil.copy(self.resource_path, path)
        item = library.Item.from_path(path)
        item.comp = False
        item.artist = item.albumartist = "other artist"
        self.lib.add(item)
        return item

    def _block_destination(self, item):
        """Put a file where the item's destination directory has to go."""
        relative = os.fsdecode(item.destination(relative_to_libdir=True))
        blocker = self.otherdir / Path(relative).parts[0]
        blocker.touch()
        return blocker

    def test_move_item_error_does_not_stop_other_items(self):
        other = self._add_other_item("srcfile2")
        self._block_destination(self.i)

        with self.assertLogs("beets", level="ERROR") as logs:
            self.run_command("move", "-d", str(self.otherdir))

        assert any("error moving item" in line for line in logs.output)
        self.i.load()
        assert self.i.filepath == self.initial_item_path
        assert self.i.filepath.exists()
        other.load()
        assert other.filepath.is_relative_to(self.otherdir)
        assert other.filepath.exists()

    def test_move_album_error_does_not_stop_other_albums(self):
        other = self._add_other_item("srcfile2")
        other_album = self.lib.add_album([other])
        self._block_destination(self.i)

        with self.assertLogs("beets", level="ERROR") as logs:
            self.run_command("move", "-a", "-d", str(self.otherdir))

        assert any("error moving album" in line for line in logs.output)
        self.i.load()
        assert self.i.filepath == self.initial_item_path
        other_album.load()
        moved = other_album.items().get()
        assert moved.filepath.is_relative_to(self.otherdir)
        assert moved.filepath.exists()

    def test_copy_item_error_does_not_stop_other_items(self):
        other = self._add_other_item("srcfile2")
        self._block_destination(self.i)

        with self.assertLogs("beets", level="ERROR") as logs:
            self.run_command("move", "-c", "-d", str(self.otherdir))

        assert any("error copying item" in line for line in logs.output)
        other.load()
        assert other.filepath.is_relative_to(self.otherdir)
        assert (self.lib_path / "srcfile2").exists()
