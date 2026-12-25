import threading
from typing import ClassVar

import pytest

from beets import plugins
from beets.test.helper import PluginTestHelper
from beetsplug.inline import InlineError, InlinePlugin


class TestInlineRecursion(PluginTestHelper):
    plugin: ClassVar[str] = "inline"

    def test_no_recursion_when_inline_shadows_fixed_field(self):
        self.config["item_fields"] = {
            "track_no": (
                "f'{disc:02d}-{track:02d}' if disctotal > 1 else f'{track:02d}'"
            )
        }

        plugins._instances.clear()
        plugins.load_plugins()

        item = self.add_item_fixture(
            artist="Artist",
            album="Album",
            title="Title",
            track=1,
            disc=1,
            disctotal=1,
        )

        out = item.evaluate_template("$track_no")

        assert out == "01"

    def test_inline_function_body_item_field(self):
        plugin = InlinePlugin()
        func = plugin.compile_inline(
            "return track + 1", album=False, field_name="next_track"
        )

        item = self.add_item_fixture(track=3)
        assert func(item) == 4

    def test_inline_album_expression_uses_items(self):
        plugin = InlinePlugin()
        func = plugin.compile_inline(
            "len(items)", album=True, field_name="item_count"
        )

        album = self.add_album_fixture()
        assert func(album) == len(list(album.items()))

    def test_inline_album_expression_uses_items_via_obj(self):
        plugin = InlinePlugin()
        func = plugin.compile_inline(
            "len(db_obj.items())", album=True, field_name="item_count"
        )

        album = self.add_album_fixture()
        assert func(album) == len(list(album.items()))

    def test_inline_function_body_item_field_via_obj(self):
        plugin = InlinePlugin()
        func = plugin.compile_inline(
            "return db_obj.track + 1", album=False, field_name="next_track"
        )

        item = self.add_item_fixture(track=3)
        assert func(item) == 4

    def test_inline_obj_missing(self):
        self.config["plugins"] = ["inline", "missing"]
        self.config["album_fields"] = {"has_missing": ("bool(db_obj.missing)")}

        plugins._instances.clear()
        plugins.load_plugins()

        album = self.add_album_fixture(track_count=1)
        album.tracktotal = 3
        for item in album.items():
            item.tracktotal = 3
            item.store()
        album.store()
        assert album._get("has_missing")

    def test_inline_function_body_obj(self):
        plugin = InlinePlugin()
        func = plugin.compile_inline(
            "return db_obj.title", album=False, field_name="title_value"
        )

        item = self.add_item_fixture(track=3)
        assert func(item)

    def test_inline_redefines_original_year_self_reference(self):
        self.config["item_fields"] = {
            "original_year": "original_year if original_year > 0 else year"
        }
        self.config["album_fields"] = {
            "original_year": "original_year if original_year > 0 else year"
        }

        plugins._instances.clear()
        plugins.load_plugins()

        album = self.add_album(album="Album", year=2020, original_year=0)
        item = next(iter(album.items()))
        item.year = 2020
        item.original_year = 0

        assert item.original_year == 2020
        assert album.original_year == 2020

        album.original_year = 1999
        item.original_year = 1999
        assert item.original_year == 1999
        assert album.original_year == 1999

    def test_inline_redefines_album_field(self):
        # Create album before loading plugin so add_album stores raw metadata.
        album = self.add_album(album="Album")
        item = next(iter(album.items()))

        self.config["album_fields"] = {"album": "f'{album} (custom)'"}
        self.config["item_fields"] = {"album": "return album + ' (custom)'"}

        plugins._instances.clear()
        plugins.load_plugins()

        assert album.album == "Album (custom)"
        assert album.evaluate_template("$album") == "Album (custom)"
        assert item.album == "Album (custom)"
        assert item.evaluate_template("$album") == "Album (custom)"

    def test_inline_redefines_flex_field(self):
        self.config["item_fields"] = {"rating": "rating * 2"}

        plugins._instances.clear()
        plugins.load_plugins()

        item = self.add_item_fixture(rating=4)
        assert item.rating == 8

    def test_inline_redefines_field_via_db_obj(self):
        self.config["item_fields"] = {
            "original_year": (
                "db_obj.original_year if db_obj.original_year > 0 "
                "else db_obj.year"
            )
        }

        plugins._instances.clear()
        plugins.load_plugins()

        item = self.add_item_fixture(year=2020, original_year=0)
        assert item.original_year == 2020

    def test_inline_multiple_shadowed_fields_no_recursion(self):
        album = self.add_album(album="Album", year=2020, original_year=0)
        item = next(iter(album.items()))
        item.album = "Album"
        item.year = 0
        item.original_year = 0

        self.config["item_fields"] = {
            "year": "year if year > 0 else 1999",
            "original_year": "original_year if original_year > 0 else year",
            "album": "f'{album} ({original_year})'",
        }
        self.config["album_fields"] = {
            "original_year": "original_year if original_year > 0 else year",
            "album": "f'{album} ({original_year})'",
        }

        plugins._instances.clear()
        plugins.load_plugins()

        assert item.year == 1999
        assert item.original_year == 1999
        assert item.album == "Album (1999)"
        assert album.original_year == 2020
        assert album.album == "Album (2020)"

    def test_inline_field_references_another_inline_field(self):
        self.config["item_fields"] = {
            "base": "year + 1",
            "derived": "db_obj.base * 2",
        }

        plugins._instances.clear()
        plugins.load_plugins()

        item = self.add_item_fixture(year=2020)
        assert item.derived == 4042

    def test_inline_mutual_recursion_raises_inline_error(self):
        self.config["item_fields"] = {
            "field_a": "db_obj.field_b + 1",
            "field_b": "db_obj.field_a + 1",
        }

        plugins._instances.clear()
        plugins.load_plugins()

        item = self.add_item_fixture()
        with pytest.raises(InlineError, match="RecursionError") as exc_info:
            _ = item.field_a
        assert "InlineError" not in str(exc_info.value)

    def test_inline_function_body_thread_safe(self):
        t1_entered = threading.Event()
        t2_entered = threading.Event()
        t1_done = threading.Event()
        plugin = InlinePlugin()
        func = plugin.compile_inline(
            "db_obj._sync()\nreturn title",
            album=False,
            field_name="thread_title",
        )
        assert func is not None

        item1 = self.add_item_fixture(title="First")
        item2 = self.add_item_fixture(title="Second")

        def sync1():
            t1_entered.set()
            t2_entered.wait(timeout=5)

        def sync2():
            t1_entered.wait(timeout=5)
            t2_entered.set()
            t1_done.wait(timeout=5)

        item1._sync = sync1
        item2._sync = sync2

        results: dict[str, object] = {}
        errors: list[BaseException] = []

        def worker(name, item, after=None):
            try:
                results[name] = func(item)
            except BaseException as exc:
                errors.append(exc)
            finally:
                if after is not None:
                    after.set()

        t1 = threading.Thread(target=worker, args=("one", item1, t1_done))
        t2 = threading.Thread(target=worker, args=("two", item2))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert errors == []
        assert results == {"one": "First", "two": "Second"}
