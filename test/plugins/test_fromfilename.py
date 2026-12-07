"""Tests for the fromfilename plugin."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, ClassVar
from unittest.mock import patch

import pytest
from mediafile import MediaFile

from beets import importer
from beets.importer.tasks import ImportTask, SingletonImportTask
from beets.library import Item
from beets.test.helper import (
    AutotagImportTestCase,
    PluginTestHelper,
    TerminalImportMixin,
)
from beetsplug.fromfilename import FilenameMatch, FromFilenamePlugin

if TYPE_CHECKING:
    from pathlib import Path


class Session:
    """Mock session, not used by the plugin."""


def mock_item(**kwargs):
    """Mock item with blank defaults."""
    defaults = dict(
        title="",
        artist="",
        albumartist="",
        album="",
        disc=0,
        track=0,
        catalognum="",
        media="",
        mtime=12345,
    )
    return Item(**{**defaults, **kwargs})


def mock_task(items):
    """Mock task for ease of testing."""
    return ImportTask(toppath=None, paths=None, items=items)


def _item_id(val: object) -> str | None:
    """Generate deterministic test IDs for parametrized tests with Items."""
    if isinstance(val, Item):
        fields: list[str] = []
        if val.path:
            path_str = (
                val.path.decode("utf-8", "replace")
                if isinstance(val.path, bytes)
                else str(val.path)
            )
            fields.append(f"path={path_str}")
        for k in sorted(val._fields.keys()):
            if k in ("path", "mtime"):
                continue
            v = val.get(k, with_album=False)
            if v:
                fields.append(f"{k}={v!r}")
        for k in sorted(val._values_flex.keys()):
            v = val._values_flex[k]
            if v:
                fields.append(f"{k}={v!r}")
        return f"Item({', '.join(fields)})"
    if isinstance(val, (list, tuple)) and any(isinstance(x, Item) for x in val):
        return f"[{', '.join(_item_id(x) or str(x) for x in val)}]"
    if isinstance(val, FilenameMatch):
        return repr(val)
    return None


@pytest.mark.parametrize(
    "text,matchgroup",
    [
        ("3", FilenameMatch({"track": "3", "title": "3"})),
        ("04", FilenameMatch({"track": "04", "title": "04"})),
        ("6.", FilenameMatch({"track": "6", "title": "6"})),
        ("3.5", FilenameMatch({"disc": "3", "track": "5"})),
        ("1-02", FilenameMatch({"disc": "1", "track": "02"})),
        ("100-4", FilenameMatch({"disc": "100", "track": "4"})),
        ("04.Title", FilenameMatch({"track": "04", "title": "Title"})),
        ("5_-_Title", FilenameMatch({"track": "5", "title": "Title"})),
        (
            "1-02 Title",
            FilenameMatch({"disc": "1", "track": "02", "title": "Title"}),
        ),
        (
            "3.5 - Title",
            FilenameMatch({"disc": "3", "track": "5", "title": "Title"}),
        ),
        (
            "5_-_Artist_-_Title",
            FilenameMatch({"track": "5", "artist": "Artist", "title": "Title"}),
        ),
        (
            "3-8- Artist-Title",
            FilenameMatch(
                {
                    "disc": "3",
                    "track": "8",
                    "artist": "Artist",
                    "title": "Title",
                }
            ),
        ),
        (
            "4-3 - Artist Name - Title",
            FilenameMatch(
                {
                    "disc": "4",
                    "track": "3",
                    "artist": "Artist Name",
                    "title": "Title",
                }
            ),
        ),
        (
            "4-3_-_Artist_Name_-_Title",
            FilenameMatch(
                {
                    "disc": "4",
                    "track": "3",
                    "artist": "Artist_Name",
                    "title": "Title",
                }
            ),
        ),
        (
            "6 Title by Artist",
            FilenameMatch({"track": "6", "artist": "Artist", "title": "Title"}),
        ),
        ("Title", FilenameMatch({"title": "Title"})),
        ("track01", FilenameMatch({"track": "01", "title": "track01"})),
        ("track 2", FilenameMatch({"track": "2", "title": "track 2"})),
        ("track 01 - Title", FilenameMatch({"track": "01", "title": "Title"})),
        (
            "track 01 - Artist - Title",
            FilenameMatch(
                {"track": "01", "artist": "Artist", "title": "Title"}
            ),
        ),
    ],
)
def test_parse_track_info(text, matchgroup):
    """Test parsing track information from a filename."""
    f = FromFilenamePlugin()
    m = f._parse_track_info(text)
    assert dict(matchgroup.items()) == dict(m.items())


@pytest.mark.parametrize(
    "text,matchgroup",
    [
        (
            # highly unlikely
            "",
            FilenameMatch(),
        ),
        ("1970", FilenameMatch({"year": "1970"})),
        ("Album Title", FilenameMatch({"album": "Album Title"})),
        (
            "Artist - Album Title",
            FilenameMatch({"albumartist": "Artist", "album": "Album Title"}),
        ),
        (
            "Artist - Album Title (2024)",
            FilenameMatch(
                {
                    "albumartist": "Artist",
                    "album": "Album Title",
                    "year": "2024",
                }
            ),
        ),
        (
            "Artist - 2024 - Album Title [flac]",
            FilenameMatch(
                {
                    "albumartist": "Artist",
                    "album": "Album Title",
                    "year": "2024",
                }
            ),
        ),
        (
            "(2024) Album Title [CATALOGNUM] WEB",
            # sometimes things are just going to be unparsable
            FilenameMatch(
                {
                    "albumartist": "Album Title",
                    "album": "WEB",
                    "year": "2024",
                    "catalognum": "CATALOGNUM",
                }
            ),
        ),
        (
            "{2024} Album Artist - Album Title [INFO-WAV]",
            FilenameMatch(
                {
                    "albumartist": "Album Artist",
                    "album": "Album Title",
                    "year": "2024",
                }
            ),
        ),
        (
            "VA - Album Title [2025] [CD-FLAC]",
            FilenameMatch(
                {
                    "albumartist": "Various Artists",
                    "album": "Album Title",
                    "year": "2025",
                    "media": "CD",
                }
            ),
        ),
        (
            "Artist - Album Title 3000 (1998) [FLAC] {CATALOGNUM}",
            FilenameMatch(
                {
                    "albumartist": "Artist",
                    "album": "Album Title 3000",
                    "year": "1998",
                    "catalognum": "CATALOGNUM",
                }
            ),
        ),
        (
            "various - cd album (2023) [catalognum 123] {vinyl mp3}",
            FilenameMatch(
                {
                    "albumartist": "Various Artists",
                    "album": "cd album",
                    "year": "2023",
                    "catalognum": "catalognum 123",
                    "media": "Vinyl",
                }
            ),
        ),
        (
            "[CATALOG567] Album - Various (2020) [WEB-FLAC]",
            FilenameMatch(
                {
                    "albumartist": "Various Artists",
                    "album": "Album",
                    "year": "2020",
                    "catalognum": "CATALOG567",
                    "media": "Digital Media",
                }
            ),
        ),
        (
            "Album 3000 {web}",
            FilenameMatch({"album": "Album 3000", "media": "Digital Media"}),
        ),
    ],
)
def test_build_album_match(text, matchgroup):
    """Test parsing album information from a folder name."""
    f = FromFilenamePlugin()
    m = f._build_album_match(text, [])
    assert matchgroup == m


@pytest.mark.parametrize(
    "string,pattern",
    [
        (
            "$albumartist - $album ($year)  {$comments}",
            (
                r"(?P<albumartist>.+)\ \-\ (?P<album>.+)\ "
                r"\((?P<year>.+)\)\ \ \{(?P<comments>.+)\}"
            ),
        ),
        ("$", None),
    ],
)
def test_parse_user_pattern_strings(string, pattern):
    """Test converting a user's format string to regexp"""
    f = FromFilenamePlugin()
    assert f._parse_user_pattern_strings(string, set()) == pattern


class TestFromFilename(PluginTestHelper):
    plugin = "fromfilename"
    preload_plugin = False

    @pytest.mark.parametrize(
        "expected_item",
        [
            mock_item(
                path="/tmp/01 - The Artist - Song One.m4a",
                artist="The Artist",
                track=1,
                title="Song One",
            ),
            mock_item(
                path="/tmp/01 The Artist - Song One.m4a",
                artist="The Artist",
                track=1,
                title="Song One",
            ),
            mock_item(
                path="/tmp/02 The Artist - Song Two.m4a",
                artist="The Artist",
                track=2,
                title="Song Two",
            ),
            mock_item(
                path="/tmp/01-The_Artist-Song_One.m4a",
                artist="The_Artist",
                track=1,
                title="Song_One",
            ),
            mock_item(
                path="/tmp/02.-The_Artist-Song_Two.m4a",
                artist="The_Artist",
                track=2,
                title="Song_Two",
            ),
            mock_item(path="/tmp/01 - Song_One.m4a", track=1, title="Song_One"),
            mock_item(
                path="/tmp/02. - Song_Two.m4a", track=2, title="Song_Two"
            ),
            mock_item(
                path="/tmp/Song One by The Artist.m4a",
                artist="The Artist",
                title="Song One",
            ),
            mock_item(
                path="/tmp/Song Two by The Artist.m4a",
                artist="The Artist",
                title="Song Two",
            ),
            mock_item(path="/tmp/01.m4a", track=1, title="01"),
            mock_item(path="/tmp/02.m4a", track=2, title="02"),
            mock_item(path="/tmp/Song One.m4a", title="Song One"),
            mock_item(path="/tmp/Song Two.m4a", title="Song Two"),
            mock_item(path="/tmp/track01.m4a", track=1, title="track01"),
            mock_item(path="/tmp/track 2.m4a", track=2, title="track 2"),
            mock_item(
                path=(
                    "/tmp/"
                    "[CATALOG567] Album - Various - [WEB-FLAC]"
                    "/2-10 - Artist - Song One.m4a"
                ),
                album="Album",
                artist="Artist",
                track=10,
                disc=2,
                albumartist="Various Artists",
                catalognum="CATALOG567",
                title="Song One",
                media="Digital Media",
            ),
            mock_item(
                path=(
                    "/tmp/"
                    "[CATALOG567] Album - Various - [WEB-FLAC]"
                    "/03-04 - Other Artist - Song Two.m4a"
                ),
                album="Album",
                artist="Other Artist",
                disc=3,
                track=4,
                albumartist="Various Artists",
                catalognum="CATALOG567",
                title="Song Two",
                media="Digital Media",
            ),
        ],
        ids=_item_id,
    )
    def test_fromfilename(self, expected_item):
        """
        Take expected items, create a task with just the paths.

        After parsing, compare to the original with the expected attributes defined.
        """
        task = mock_task(items=[mock_item(path=expected_item.path)])
        f = FromFilenamePlugin()
        f.filename_task(task, Session())
        res = task.items[0]
        exp = expected_item
        assert res.path == exp.path
        assert res.artist == exp.artist
        assert res.albumartist == exp.albumartist
        assert res.disc == exp.disc
        assert res.track == exp.track
        assert res.catalognum == exp.catalognum
        assert res.year == exp.year
        assert res.title == exp.title

    @pytest.mark.parametrize(
        "expected_items",
        [
            [
                mock_item(
                    path="/Artist - Album/01 - Track1 - Performer.flac",
                    track=1,
                    title="Track1",
                    album="Album",
                    albumartist="Artist",
                    artist="Performer",
                ),
                mock_item(
                    path="/Artist - Album/02 - Track2 - Artist.flac",
                    track=2,
                    title="Track2",
                    album="Album",
                    albumartist="Artist",
                    artist="Artist",
                ),
            ],
            [
                mock_item(
                    path=(
                        "/DiY - 8 Definitions of Bounce/"
                        "01 - Essa - Definition of Bounce.flac"
                    ),
                    track=1,
                    title="Definition of Bounce",
                    albumartist="DiY",
                    album="8 Definitions of Bounce",
                    artist="Essa",
                ),
                mock_item(
                    path=(
                        "/DiY - 8 Definitions of Bounce/"
                        "02 - Digs - Definition of Bounce.flac"
                    ),
                    track=2,
                    title="Definition of Bounce",
                    album="8 Definitions of Bounce",
                    albumartist="DiY",
                    artist="Digs",
                ),
            ],
            [
                mock_item(
                    path=("/Essa - Magneto Essa/1 - Essa - Magneto Essa.flac"),
                    track=1,
                    title="Magneto Essa",
                    album="Magneto Essa",
                    albumartist="Essa",
                    artist="Essa",
                ),
                mock_item(
                    path=("/Essa - Magneto Essa/2 - Essa - The Immortals.flac"),
                    track=2,
                    title="The Immortals",
                    album="Magneto Essa",
                    albumartist="Essa",
                    artist="Essa",
                ),
            ],
            [
                mock_item(
                    path=("/Magneto Essa/1 - Magneto Essa - Essa.flac"),
                    track=1,
                    title="Magneto Essa",
                    album="Magneto Essa",
                    artist="Essa",
                ),
                mock_item(
                    path=("/Magneto Essa/2 - The Immortals - Essa.flac"),
                    track=2,
                    title="The Immortals",
                    album="Magneto Essa",
                    artist="Essa",
                ),
            ],
            [
                # Even though it might be clear to human eyes,
                # we can't guess since the various flag is thrown
                mock_item(
                    path=(
                        "/Various - 303 Alliance 012/"
                        "1 - The End of Satellite - Benji303.flac"
                    ),
                    track=1,
                    title="Benji303",
                    album="303 Alliance 012",
                    artist="The End of Satellite",
                    albumartist="Various Artists",
                ),
                mock_item(
                    path=(
                        "/Various - 303 Alliance 012/"
                        "2 - Ruff Beats - Benji303.flac"
                    ),
                    track=2,
                    title="Benji303",
                    album="303 Alliance 012",
                    artist="Ruff Beats",
                    albumartist="Various Artists",
                ),
            ],
            [
                mock_item(
                    path=(
                        "/303 Alliance 012/"
                        "1 - The End of Satellite - Benji303.flac"
                    ),
                    track=1,
                    title="Benji303",
                    album="303 Alliance 012",
                    artist="The End of Satellite",
                ),
                mock_item(
                    path=(
                        "/303 Alliance 012/"
                        "2 - Ruff Beats - Benji303 & Sam J.flac"
                    ),
                    track=2,
                    title="Benji303 & Sam J",
                    album="303 Alliance 012",
                    artist="Ruff Beats",
                ),
            ],
        ],
        ids=_item_id,
    )
    def test_sanity_check(self, expected_items):
        """Take a list of expected items, create a task with just the paths.
        Assert the conditions that cause sanity check to change artist and title
        fields.
        """
        task = mock_task([mock_item(path=item.path) for item in expected_items])
        f = FromFilenamePlugin()
        f.filename_task(task, Session())
        res = task.items
        exp = expected_items
        assert res[0].path == exp[0].path
        assert res[0].artist == exp[0].artist
        assert res[0].albumartist == exp[0].albumartist
        assert res[0].disc == exp[0].disc
        assert res[0].catalognum == exp[0].catalognum
        assert res[0].year == exp[0].year
        assert res[0].title == exp[0].title
        assert res[1].path == exp[1].path
        assert res[1].artist == exp[1].artist
        assert res[1].albumartist == exp[1].albumartist
        assert res[1].disc == exp[1].disc
        assert res[1].catalognum == exp[1].catalognum
        assert res[1].year == exp[1].year
        assert res[1].title == exp[1].title

    def test_singleton_import(self):
        """Ensure that singletons behave correctly."""
        task = SingletonImportTask(
            toppath=None, item=mock_item(path="/01 Track.wav")
        )
        f = FromFilenamePlugin()
        f.filename_task(task, Session())
        assert task.item.track == 1
        assert task.item.title == "Track"

    def test_item_with_existing_data(self):
        """Ensure that existing metadata is not overwritten, no matter
        how incorrect it may be."""
        path = "/Album Artist - Album (1999)/01 - Track Title.wav"
        albumartist = "Other Artist"
        title = "Existing Title"
        given = mock_item(
            path=path,
            albumartist=albumartist,
            album=" ",
            title=title,
            year=2024,
        )
        f = FromFilenamePlugin()
        f.filename_task(mock_task([given]), Session())
        assert given.title == title
        assert given.albumartist == albumartist
        assert given.album == "Album"
        assert given.year == 2024

    @pytest.mark.parametrize(
        "file_fields,folder_fields,expected",
        [
            (
                ["artist", "track", "disc", "title"],
                ["albumartist", "album", "year", "media", "catalognum"],
                mock_item(
                    albumartist="Album Artist",
                    album="Album",
                    year="2025",
                    media="CD",
                    catalognum="CATALOGNUM",
                    disc=1,
                    track=2,
                    artist="Artist",
                    title="Track",
                ),
            ),
            (
                ["track", "title", "disc"],
                ["album", "year", "media"],
                mock_item(
                    album="Album",
                    year="2025",
                    media="CD",
                    disc=1,
                    title="Track",
                ),
            ),
        ],
        ids=_item_id,
    )
    def test_fields(self, file_fields, folder_fields, expected):
        """Test that the applied fields can be adjusted by the user."""
        path = (
            "/Album Artist - Album (2025) [FLAC CD] {CATALOGNUM}/"
            "1-2 Artist - Track.wav"
        )
        task = mock_task([mock_item(path=path)])
        expected.path = path
        config = {
            "fields": file_fields,
            "fromfolder": {"fields": folder_fields},
        }
        with self.configure_plugin(config):
            f = FromFilenamePlugin()
            f.filename_task(task, Session())
            res = task.items[0]
            assert res.path == expected.path
            assert res.artist == expected.artist
            assert res.albumartist == expected.albumartist
            assert res.disc == expected.disc
            assert res.catalognum == expected.catalognum
            assert res.year == expected.year
            assert res.title == expected.title

    @pytest.mark.parametrize(
        "folder_patterns,file_patterns,expected",
        [
            (
                ["($comments) - {$albumartist} - {$album}"],
                ["$artist - $track - $title"],
                mock_item(
                    path=(
                        "/(Comment) - {Album Artist} - {Album}"
                        "/Artist - 02 - Title.flac"
                    ),
                    comments="Comment",
                    albumartist="Album Artist",
                    album="Album",
                    artist="Artist",
                    track=2,
                    title="Title",
                ),
            ),
            (
                ["[$comments] - {$albumartist} - {$album}"],
                ["$artist - $track - $title"],
                mock_item(
                    path=(
                        "/(Comment) - {Album Artist} - {Album}"
                        "/Artist - 02 - Title.flac"
                    ),
                    artist="Artist",
                    track=2,
                    title="Title",
                    catalognum="Comment",
                ),
            ),
        ],
        ids=_item_id,
    )
    def test_user_patterns(self, folder_patterns, file_patterns, expected):
        """Test recognizing data from a given user pattern."""
        task = mock_task([mock_item(path=expected.path)])
        config = {
            "patterns": file_patterns,
            "fromfolder": {"patterns": folder_patterns},
        }
        with self.configure_plugin(config):
            f = FromFilenamePlugin()
            f.filename_task(task, Session())
            res = task.items[0]
            assert res.comments == expected.comments
            assert res.path == expected.path
            assert res.artist == expected.artist
            assert res.albumartist == expected.albumartist
            assert res.disc == expected.disc
            assert res.catalognum == expected.catalognum
            assert res.year == expected.year
            assert res.title == expected.title

    @pytest.mark.parametrize(
        "expected",
        [
            (
                mock_item(path="/temp/A - track.wav", track=1),
                mock_item(path="/temp/B - track.wav", track=2),
                mock_item(path="/temp/C - track.wav", track=3),
            ),
            # Test with numbers
            (
                mock_item(path="/temp/A1 - track.wav", track=1),
                mock_item(path="/temp/A2 - track.wav", track=2),
                mock_item(path="/temp/B1 - track.wav", track=3),
            ),
            # Test out of order
            (
                mock_item(path="/temp/Z - track.wav", track=3),
                mock_item(path="/temp/X - track.wav", track=1),
                mock_item(path="/temp/Y - track.wav", track=2),
            ),
        ],
        ids=_item_id,
    )
    def test_alphanumeric_index(self, expected):
        """Assert that an alphanumeric index is guessed in order."""
        task = mock_task([mock_item(path=item.path) for item in expected])
        f = FromFilenamePlugin()
        f.filename_task(task, Session())
        assert task.items[0].track == expected[0].track
        assert task.items[1].track == expected[1].track
        assert task.items[2].track == expected[2].track

    def test_no_guesses(self):
        """Assert that an item with complete information
        has no guesses attempted."""
        item = mock_item(
            path="/Folder/File.wav",
            albumartist="AlbumArtist",
            artist="Artist",
            title="Title",
        )
        config = {
            "fields": ["artist", "title"],
            "fromfolder": {"fields": ["albumartist"]},
        }
        task = mock_task([item])
        with (
            self.configure_plugin(config),
            patch.object(FromFilenamePlugin, "_build_track_matches") as mock,
        ):
            f = FromFilenamePlugin()
            f.filename_task(task, Session())
            mock.assert_not_called()

    def test_ignored_directories(self):
        """Assert that a given parent directory name is ignored."""
        ignored = "Incoming"
        item = mock_item(path="/tmp/" + ignored + "/01 - File.wav")
        with self.configure_plugin({"fromfolder": {"ignore": [ignored]}}):
            f = FromFilenamePlugin()
            parent_folder, _ = f._get_path_strings([item])
            assert parent_folder == ""

    def test_guess_folder(self):
        """Assert that from filename does not
        guess from the folder, if no folder fields are specified."""
        config = {
            "fromfolder": {"fields": []},
            "fields": [
                "albumartist",
                "album",
                "year",
                "track",
                "artist",
                "title",
            ],
        }
        item = mock_item(
            path=(
                "/Not Guessing - This Tempting Folder (2005)/"
                "01 - Artist - Title.wav"
            )
        )
        task = mock_task([item])
        with self.configure_plugin(config):
            f = FromFilenamePlugin()
            f.filename_task(task, Session())
            guess = task.items[0]
            assert guess.albumartist == ""
            assert guess.album == ""
            assert guess.year == 0
            assert guess.artist == "Artist"
            assert guess.title == "Title"
            assert guess.track == 1

    def test_config_sanity_check(self):
        """Assert that the sanity check can be disabled in the config."""
        items = [
            mock_item(
                path=("/Album Artist - Album Title/Title - Album Artist.mp3")
            ),
            mock_item(
                path=("/Album Artist - Album Title/Title2 - Album Artist.mp3")
            ),
        ]
        with self.configure_plugin({"sanity_check": False}):
            task = mock_task(items)
            f = FromFilenamePlugin()
            f.filename_task(task, Session())
            guess = task.items[0]
            assert guess.title == "Album Artist"

    def test_sanity_check_no_album(self):
        """Assert that sanity check can function with no album match."""
        items = [
            mock_item(path=("/Title - Album Artist.mp3")),
            mock_item(path=("/Title2 - Album Artist.mp3")),
        ]
        task = mock_task(items)
        f = FromFilenamePlugin()
        f.filename_task(task, Session())
        guess = task.items[0]
        assert guess.title == "Title"

    def test_sanity_check_function_albumartist(self):
        album_path = (
            "Calibre - Musique Concrete "
            "(2001, Creative Source CRSE0002LP) [Drum & Bass]"
        )
        items = [
            mock_item(path=f"{album_path}/1 - Calibre - Version.aiff"),
            mock_item(path=f"{album_path}/2 - Calibre - Vice.aiff"),
            mock_item(path=f"{album_path}/3 - Calibre - U Make It Hot.aiff"),
            mock_item(path=f"{album_path}/4 - Calibre - Untitled.aiff"),
        ]
        task = mock_task(items)
        f = FromFilenamePlugin()
        f.filename_task(task, Session())
        guess = task.items[0]
        assert guess.album == "Musique Concrete"
        assert guess.albumartist == "Calibre"
        assert guess.track == 1
        assert guess.title == "Version"


class FromfilenameImportTest(
    TerminalImportMixin, AutotagImportTestCase, PluginTestHelper
):
    plugin: ClassVar[str] = "fromfilename"

    def setUp(self):
        super().setUp()
        # Create some albums to import
        album_path = self.import_path / "Album Artist - Album Title (2026)"
        self.prepare_blank_album_for_import(
            album_path=album_path,
            track_filenames=["1 - This Track.mp3", "2 - The Other Track.mp3"],
        )
        self.setup_importer()

    def prepare_blank_track_for_import(
        self, track_filename: str, album_path: Path
    ) -> None:
        track_path = album_path / track_filename
        shutil.copy(self.resource_path, track_path)
        medium = MediaFile(track_path)
        medium.update({tag: None for tag in medium.fields()})
        medium.save()
        self.import_media.append(medium)

    def prepare_blank_album_for_import(
        self, album_path: Path, track_filenames: list[str]
    ) -> None:

        album_path.mkdir(exist_ok=True)

        for filename in track_filenames:
            self.prepare_blank_track_for_import(filename, album_path)

    def prepare_metadata(self, items: list[MediaFile]):
        items[0].album = "This Album"
        items[0].title = "First Distinct Title"
        items[0].save()
        items[1].album = "That Album"
        items[1].title = "Second Distinct Title"
        items[1].save()

    def test_album_guessed(self):
        """
        If we don't tell it split, assert the year
        and artist tag are written, but existing tags are not.
        """
        self.prepare_metadata(self.import_media)
        self.importer.add_choice(importer.Action.ASIS)

        self.importer.run()
        year = {item.get("year", with_album=False) for item in self.lib.items()}
        albumartist = {item.get("albumartist") for item in self.lib.items()}
        item_albums = {item.album for item in self.lib.items()}
        item_titles = {item.title for item in self.lib.items()}
        albums = {album.album for album in self.lib.albums()}

        # Both have been set from the folder!
        assert year == {2026}
        # The album artist has beeen set from the folder!
        assert albumartist == {"Album Artist"}
        assert item_titles == {"First Distinct Title", "Second Distinct Title"}
        # There is only one actual album imported
        # the tags are just bad & unupdated!
        assert item_albums == {"This Album", "That Album"}
        assert albums == {"This Album"}

    def test_album_not_guessed(self):
        """
        Assert that the album fields were not guessed.
        """
        self.prepare_metadata(self.import_media)
        # Now we give it the import task actions
        self.importer.add_choice(importer.Action.ALBUMS)
        self.importer.add_choice(importer.Action.ASIS)
        self.importer.add_choice(importer.Action.ASIS)

        self.importer.run()
        albumartist = {item.get("albumartist") for item in self.lib.items()}
        year = {item.get("year", with_album=False) for item in self.lib.items()}
        albums = {album.album for album in self.lib.albums()}
        # We don't see these guessed
        assert year == {0}
        assert albumartist == {""}
        # These were there from the start
        assert albums == {"This Album", "That Album"}

    def test_singleton_flag_import(self):
        """If the import task is a singleton, assert that
        the plugin does not guess from the folder."""
        self.prepare_metadata(self.import_media)

        # The importer will have set the singleton option
        self.importer.add_choice(importer.Action.TRACKS)
        self.importer.add_choice(importer.Action.ASIS)
        self.importer.add_choice(importer.Action.APPLY)

        self.importer.run()

        year = {item.get("year", with_album=False) for item in self.lib.items()}
        albumartist = {item.get("albumartist") for item in self.lib.items()}
        item_albums = {item.album for item in self.lib.items()}

        assert year == {0}
        assert albumartist == {""}
        expected_albums = {"This Album", "That Album"}
        assert item_albums == expected_albums

    def test_skipped_import(self):
        """
        If an import task is skipped,
        nothing goes awry with the management of split
        import tasks in the plugin.
        """
        self.prepare_metadata(self.import_media)

        self.importer.add_choice(importer.Action.ALBUMS)
        self.importer.add_choice(importer.Action.SKIP)
        self.importer.add_choice(importer.Action.ASIS)

        self.importer.run()

        albums = {album.album for album in self.lib.albums()}
        assert albums == {"This Album"}

    def test_toggle_from_filename(self):
        """
        Assert that from filename can be toggled off and on.
        """
        # FromeFilename starts enabled
        # toggle Fromfilename to "False"
        self.io.addinput("f")
        # toggle Fromfilename to "True"
        self.io.addinput("f")
        # accept what it found!
        self.importer.add_choice(importer.Action.ASIS)

        self.importer.run()
        run_output = self.io.getoutput().split("\n")
        # What we should see with it enabled
        assert "Album Artist - Album Title" in run_output[4]
        assert "The Other Track" in run_output[9]
        # The line where we have dropped fromfilename
        assert " - " in run_output[14]
        assert "2 - The Other Track.mp3" in run_output[19]
        # And on again!
        assert "Album Artist - Album Title" in run_output[24]
        assert "The Other Track" in run_output[29]

    def test_toggle_off_no_write(self):
        """
        Assert that when fromefilename is toggled off
        the data found is not written.
        """
        # Toggles from filename off
        self.io.addinput("f")
        self.importer.add_choice(importer.Action.ASIS)
        self.importer.run()
        library_paths = [item.path for item in self.lib.items()]
        file = MediaFile(library_paths[0])
        assert not file.title
        assert not file.album
        assert not file.albumartist
        assert not file.artist
        assert not file.year

    def test_writes_album(self):
        """
        When the user selects "ASIS" fromfilename
        writes the data it found to the imported
        copy of the file.
        """
        self.importer.add_choice(importer.Action.ASIS)
        self.importer.run()
        library_paths = [item.path for item in self.lib.items()]
        assert MediaFile(library_paths[0]).album == "Album Title"

    def test_asis_writes_single(self):
        """
        When the user selects "ASIS" fromfilename
        writes the data it found to the imported
        copy of the file.
        """
        self.importer.add_choice(importer.Action.TRACKS)
        self.importer.add_choice(importer.Action.ASIS)
        self.importer.add_choice(importer.Action.ASIS)
        self.importer.run()
        library_paths = [item.path for item in self.lib.items()]
        assert MediaFile(library_paths[0]).title == "This Track"
        assert MediaFile(library_paths[1]).title == "The Other Track"

    def test_as_tracks_toggle(self):
        self.importer.add_choice(importer.Action.TRACKS)
        self.io.addinput("f")
        self.io.addinput("t")
        self.io.addinput("f")
        self.io.addinput("s")
        self.io.addinput("a")
        self.importer.run()
        titles = [item.title for item in self.lib.items()]
        assert titles[0] == "The Other Track"
