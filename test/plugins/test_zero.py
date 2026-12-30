"""Tests for the 'zero' plugin"""

import datetime

from mediafile import MediaFile

from beets.library import Item
from beets.test.helper import IOMixin, PluginTestCase
from beetsplug.zero import ZeroPlugin


class ZeroPluginTest(IOMixin, PluginTestCase):
    plugin = "zero"
    preload_plugin = False

    def test_no_patterns(self):
        item = self.add_item_fixture(
            comments="test comment", title="Title", month=1, year=2000
        )
        item.write()

        with self.configure_plugin({"fields": ["comments", "month"]}):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.comments is None
        assert mf.month is None
        assert mf.title == "Title"
        assert mf.year == 2000

    def test_pattern_match(self):
        item = self.add_item_fixture(comments="encoded by encoder")
        item.write()

        with self.configure_plugin(
            {"fields": ["comments"], "comments": ["encoded by"]}
        ):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.comments is None

    def test_pattern_nomatch(self):
        item = self.add_item_fixture(comments="recorded at place")
        item.write()

        with self.configure_plugin(
            {"fields": ["comments"], "comments": ["encoded_by"]}
        ):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.comments == "recorded at place"

    def test_do_not_change_database(self):
        item = self.add_item_fixture(year=2000)
        item.write()

        with self.configure_plugin({"fields": ["year"]}):
            item.write()

        assert item["year"] == 2000

    def test_change_database(self):
        item = self.add_item_fixture(year=2000)
        item.write()

        with self.configure_plugin(
            {"fields": ["year"], "update_database": True}
        ):
            item.write()

        assert item["year"] == 0

    def test_album_art(self):
        path = self.create_mediafile_fixture(images=["jpg"])
        item = Item.from_path(path)

        with self.configure_plugin({"fields": ["images"]}):
            item.write()

        mf = MediaFile(path)
        assert not mf.images

    def test_auto_false(self):
        item = self.add_item_fixture(year=2000)
        item.write()

        with self.configure_plugin(
            {"fields": ["year"], "update_database": True, "auto": False}
        ):
            item.write()

        assert item["year"] == 2000

    def test_subcommand_update_database_true(self):
        item = self.add_item_fixture(
            year=2016, day=13, month=3, comments="test comment"
        )
        item.write()
        item_id = item.id

        with self.configure_plugin(
            {"fields": ["comments"], "update_database": True, "auto": False}
        ):
            self.io.addinput("y")
            self.run_command("zero")

        mf = MediaFile(item.filepath)
        item = self.lib.get_item(item_id)

        assert item["year"] == 2016
        assert mf.year == 2016
        assert mf.comments is None
        assert item["comments"] == ""

    def test_subcommand_update_database_false(self):
        item = self.add_item_fixture(
            year=2016, day=13, month=3, comments="test comment"
        )
        item.write()
        item_id = item.id

        with self.configure_plugin(
            {"fields": ["comments"], "update_database": False, "auto": False}
        ):
            self.io.addinput("y")
            self.run_command("zero")

        mf = MediaFile(item.filepath)
        item = self.lib.get_item(item_id)

        assert item["year"] == 2016
        assert mf.year == 2016
        assert item["comments"] == "test comment"
        assert mf.comments is None

    def test_subcommand_query_include(self):
        item = self.add_item_fixture(
            year=2016, day=13, month=3, comments="test comment"
        )

        item.write()

        with self.configure_plugin(
            {"fields": ["comments"], "update_database": False, "auto": False}
        ):
            self.run_command("zero", "year: 2016")

        mf = MediaFile(item.filepath)

        assert mf.year == 2016
        assert mf.comments is None

    def test_subcommand_query_exclude(self):
        item = self.add_item_fixture(
            year=2016, day=13, month=3, comments="test comment"
        )

        item.write()

        with self.configure_plugin(
            {"fields": ["comments"], "update_database": False, "auto": False}
        ):
            self.run_command("zero", "year: 0000")

        mf = MediaFile(item.filepath)

        assert mf.year == 2016
        assert mf.comments == "test comment"

    def test_no_fields(self):
        item = self.add_item_fixture(year=2016)
        item.write()
        mediafile = MediaFile(item.filepath)
        assert mediafile.year == 2016

        item_id = item.id

        with self.configure_plugin({"fields": []}):
            self.io.addinput("y")
            self.run_command("zero")

        item = self.lib.get_item(item_id)

        assert item["year"] == 2016
        assert mediafile.year == 2016

    def test_whitelist_and_blacklist(self):
        item = self.add_item_fixture(year=2016)
        item.write()
        mf = MediaFile(item.filepath)
        assert mf.year == 2016

        item_id = item.id

        with self.configure_plugin(
            {"fields": ["year"], "keep_fields": ["comments"]}
        ):
            self.io.addinput("y")
            self.run_command("zero")

        item = self.lib.get_item(item_id)

        assert item["year"] == 2016
        assert mf.year == 2016

    def test_keep_fields(self):
        item = self.add_item_fixture(year=2016, comments="test comment")
        tags = {"comments": "test comment", "year": 2016}

        with self.configure_plugin(
            {"fields": None, "keep_fields": ["year"], "update_database": True}
        ):
            z = ZeroPlugin()
            z.write_event(item, item.path, tags)

        assert tags["comments"] is None
        assert tags["year"] == 2016

    def test_keep_fields_removes_preserved_tags(self):
        self.config["zero"]["keep_fields"] = ["year"]
        self.config["zero"]["fields"] = None
        self.config["zero"]["update_database"] = True

        z = ZeroPlugin()

        assert "id" not in z.fields_to_progs

    def test_fields_removes_preserved_tags(self):
        self.config["zero"]["fields"] = ["year id"]
        self.config["zero"]["update_database"] = True

        z = ZeroPlugin()

        assert "id" not in z.fields_to_progs

    def test_omit_single_disc_with_tags_single(self):
        item = self.add_item_fixture(
            disctotal=1, disc=1, comments="test comment"
        )
        item.write()
        with self.configure_plugin(
            {"omit_single_disc": True, "fields": ["comments"]}
        ):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.comments is None
        assert mf.disc is None
        assert mf.disctotal is None

    def test_omit_single_disc_with_tags_multi(self):
        item = self.add_item_fixture(
            disctotal=4, disc=1, comments="test comment"
        )
        item.write()
        with self.configure_plugin(
            {"omit_single_disc": True, "fields": ["comments"]}
        ):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.comments is None
        assert mf.disc == 1
        assert mf.disctotal == 4

    def test_omit_single_disc_only_change_single(self):
        item = self.add_item_fixture(disctotal=1, disc=1)
        item.write()

        with self.configure_plugin({"omit_single_disc": True}):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.disc is None
        assert mf.disctotal is None

    def test_omit_single_disc_only_change_multi(self):
        item = self.add_item_fixture(disctotal=4, disc=1)
        item.write()

        with self.configure_plugin({"omit_single_disc": True}):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.disc == 1
        assert mf.disctotal == 4

    def test_empty_query_n_response_no_changes(self):
        item = self.add_item_fixture(
            year=2016, day=13, month=3, comments="test comment"
        )
        item.write()
        item_id = item.id
        with self.configure_plugin(
            {"fields": ["comments"], "update_database": True, "auto": False}
        ):
            self.io.addinput("n")
            self.run_command("zero")

        mf = MediaFile(item.filepath)
        item = self.lib.get_item(item_id)

        assert item["year"] == 2016
        assert mf.year == 2016
        assert mf.comments == "test comment"
        assert item["comments"] == "test comment"

    def test_keep_fields_images_preserves_art(self):
        path = self.create_mediafile_fixture(images=["jpg"])
        item = Item.from_path(path)

        with self.configure_plugin({"fields": None, "keep_fields": ["images"]}):
            item.write()

        mf = MediaFile(path)
        assert mf.images, (
            "images should be preserved when 'images' is in keep_fields"
        )

    def test_keep_fields_art_preserves_images(self):
        path = self.create_mediafile_fixture(images=["jpg"])
        item = Item.from_path(path)

        with self.configure_plugin({"fields": None, "keep_fields": ["art"]}):
            item.write()

        mf = MediaFile(path)
        assert mf.images, (
            "images should be preserved when 'art' is in keep_fields"
        )

    def test_keep_fields_genre_preserves_genres(self):
        item = self.add_item_fixture(genres=["Elektro", "Techno/House"])
        item.write()

        with self.configure_plugin({"fields": None, "keep_fields": ["genre"]}):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.genres == ["Elektro", "Techno/House"]

    def test_keep_fields_genres_preserves_genres(self):
        item = self.add_item_fixture(genres=["Elektro", "Techno/House"])
        item.write()

        with self.configure_plugin({"fields": None, "keep_fields": ["genres"]}):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.genres == ["Elektro", "Techno/House"]

    def test_keep_fields_artist_preserves_artists(self):
        item = self.add_item_fixture(
            artist="Test Artist", artists=["Test Artist"]
        )
        item.write()

        with self.configure_plugin({"fields": None, "keep_fields": ["artist"]}):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.artist == "Test Artist"
        assert mf.artists == ["Test Artist"]

    def test_keep_fields_date_preserves_full_date(self):
        item = self.add_item_fixture(year=2016, month=8, day=19)
        item.write()

        with self.configure_plugin({"fields": None, "keep_fields": ["date"]}):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.date == datetime.date(2016, 8, 19)
        assert mf.year == 2016
        assert mf.month == 8
        assert mf.day == 19

    def test_keep_fields_date_and_year_preserves_full_date(self):
        item = self.add_item_fixture(year=2016, month=8, day=19)
        item.write()

        with self.configure_plugin(
            {"fields": None, "keep_fields": ["date", "year"]}
        ):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.date == datetime.date(2016, 8, 19)
        assert mf.year == 2016
        assert mf.month == 8
        assert mf.day == 19

    def test_keep_fields_original_date_preserves_full_original_date(self):
        item = self.add_item_fixture(
            original_year=2016, original_month=8, original_day=19
        )
        item.write()

        with self.configure_plugin(
            {"fields": None, "keep_fields": ["original_date"]}
        ):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.original_date == datetime.date(2016, 8, 19)
        assert mf.original_year == 2016
        assert mf.original_month == 8
        assert mf.original_day == 19

    def test_keep_fields_year_does_not_preserve_month_day(self):
        item = self.add_item_fixture(year=2016, month=8, day=19)
        item.write()

        with self.configure_plugin({"fields": None, "keep_fields": ["year"]}):
            item.write()

        mf = MediaFile(item.filepath)
        assert mf.year == 2016
        assert mf.month is None
        assert mf.day is None
