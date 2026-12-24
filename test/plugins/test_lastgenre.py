"""Tests for the 'lastgenre' plugin."""

import re
from collections import defaultdict
from unittest.mock import Mock, patch

import confuse
import pytest

from beets import plugins
from beets.library import Album
from beets.test import _common
from beets.test.helper import IOMixin, PluginTestCase, PluginTestHelper
from beets.ui import UserError
from beetsplug import lastgenre
from beetsplug.lastgenre.utils import is_ignored, normalize_genre

_p = pytest.param


class LastGenrePluginTest(IOMixin, PluginTestCase):
    plugin = "lastgenre"

    def setUp(self):
        super().setUp()
        self.plugin = lastgenre.LastGenrePlugin()

    def _setup_config(
        self, whitelist=False, canonical=False, count=1, prefer_specific=False
    ):
        self.config["lastgenre"]["canonical"] = canonical
        self.config["lastgenre"]["count"] = count
        self.config["lastgenre"]["prefer_specific"] = prefer_specific
        if isinstance(whitelist, (bool, (str,))):
            # Filename, default, or disabled.
            self.config["lastgenre"]["whitelist"] = whitelist
        self.plugin.setup()
        if not isinstance(whitelist, (bool, (str,))):
            # Explicit list of genres.
            self.plugin.whitelist = whitelist

    def test_default(self):
        """Fetch genres with whitelist and c14n deactivated"""
        self._setup_config()
        assert self.plugin._resolve_genres(["delta blues"]) == ["delta blues"]

    def test_c14n_only(self):
        """Default c14n tree funnels up to most common genre except for *wrong*
        genres that stay unchanged.
        """
        self._setup_config(canonical=True, count=99)
        assert self.plugin._resolve_genres(["delta blues"]) == ["blues"]
        assert self.plugin._resolve_genres(["iota blues"]) == ["iota blues"]

    def test_whitelist_only(self):
        """Default whitelist rejects *wrong* (non existing) genres."""
        self._setup_config(whitelist=True)
        assert self.plugin._resolve_genres(["iota blues"]) == []

    def test_whitelist_c14n(self):
        """Default whitelist and c14n both activated result in all parents
        genres being selected (from specific to common).
        """
        self._setup_config(canonical=True, whitelist=True, count=99)
        assert self.plugin._resolve_genres(["delta blues"]) == [
            "delta blues",
            "blues",
        ]

    def test_default_tree_genres_are_whitelisted(self):
        self._setup_config(canonical=True, whitelist=True)
        # flatten_tree represents null leaves as the string "None".
        tree_genres = {
            genre
            for branch in self.plugin.c14n_branches
            for genre in (branch[:-1] if branch[-1] == "None" else branch)
        }
        missing = tree_genres - self.plugin.whitelist
        assert not missing, (
            f"Tree genres missing from whitelist: {sorted(missing)}"
        )

    def test_whitelist_custom(self):
        """Keep only genres that are in the whitelist."""
        self._setup_config(whitelist={"blues", "rock", "jazz"}, count=2)
        assert self.plugin._resolve_genres(["pop", "blues"]) == ["blues"]

        self._setup_config(canonical=True, whitelist={"rock"})
        assert self.plugin._resolve_genres(["delta blues"]) == []

    def test_format_genres(self):
        """Format genres list."""
        self._setup_config(count=2)
        assert self.plugin._format_genres(["jazz", "pop", "rock", "blues"]) == [
            "Jazz",
            "Pop",
            "Rock",
            "Blues",
        ]

    def test_count_c14n(self):
        """Keep the n first genres, after having applied c14n when necessary"""
        self._setup_config(
            whitelist={"blues", "rock", "jazz"}, canonical=True, count=2
        )
        # thanks to c14n, 'blues' superseeds 'country blues' and takes the
        # second slot
        assert self.plugin._resolve_genres(
            ["jazz", "pop", "country blues", "rock"]
        ) == ["jazz", "blues"]

    def test_c14n_whitelist(self):
        """Genres first pass through c14n and are then filtered"""
        self._setup_config(canonical=True, whitelist={"rock"})
        assert self.plugin._resolve_genres(["delta blues"]) == []

    def test_empty_canonical_raises_user_error(self):
        """An empty or null `canonical` setting is rejected instead of
        silently falling back to the default tree.
        """
        for value in ("", None):
            self.config["lastgenre"]["canonical"] = value
            with pytest.raises(UserError, match="Invalid canonical setting"):
                self.plugin.setup()

    def test_empty_whitelist_raises_user_error(self):
        """An empty or null `whitelist` setting is rejected instead of
        silently falling back to the default whitelist.
        """
        for value in ("", None):
            self.config["lastgenre"]["whitelist"] = value
            with pytest.raises(UserError, match="Invalid whitelist setting"):
                self.plugin.setup()

    def test_prefer_specific_loads_tree(self):
        """When prefer_specific is enabled but canonical is not the
        tree still has to be loaded.
        """
        self._setup_config(prefer_specific=True, canonical=False)
        assert self.plugin.c14n_branches != []

    def test_prefer_specific_without_canonical(self):
        """Prefer_specific works without canonical."""
        self._setup_config(prefer_specific=True, canonical=False, count=4)
        assert self.plugin._resolve_genres(["math rock", "post-rock"]) == [
            "post-rock",
            "math rock",
        ]

    @patch("beets.ui.should_write", Mock(return_value=True))
    @patch(
        "beetsplug.lastgenre.LastGenrePlugin._get_genre",
        Mock(
            return_value=lastgenre.GenresWithLabel(["Mock Genre"], "mock stage")
        ),
    )
    def test_pretend_option_skips_library_updates(self):
        item = self.create_item(
            album="Pretend Album",
            albumartist="Pretend Artist",
            artist="Pretend Artist",
            title="Pretend Track",
            genres=["Original Genre"],
        )
        album = self.lib.add_album([item])

        def unexpected_store(*_, **__):
            raise AssertionError("Unexpected store call")

        # Verify that try_write was never called (file operations skipped)
        with patch("beetsplug.lastgenre.Item.store", unexpected_store):
            output = self.run_with_output("lastgenre", "--pretend")

        assert "genres:" in output
        album.load()
        assert album.genres == ["Original Genre"]
        assert album.items()[0].genres == ["Original Genre"]

    def _add_album_with_distinct_genres(self, first_genres=None):
        first = self.create_item(
            album="Failsafe Album",
            albumartist="Failsafe Artist",
            artist="Failsafe Artist",
            title="First",
            genres=["First Genre"] if first_genres is None else first_genres,
        )
        second = self.create_item(
            album="Failsafe Album",
            albumartist="Failsafe Artist",
            artist="Failsafe Artist",
            title="Second",
            genres=["Second Genre"],
        )
        return self.lib.add_album([first, second])

    def test_album_failsafe_preserves_distinct_track_genres(self):
        album = self._add_album_with_distinct_genres()
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "album"

        with patch.object(self.plugin.client, "fetch", return_value=[]):
            self.plugin._process(album, write=False)

        album.load()
        assert album.genres == ["First Genre"]
        assert {item.title: item.genres for item in album.items()} == {
            "First": ["First Genre"],
            "Second": ["Second Genre"],
        }

    def test_album_cleanup_failsafe_preserves_distinct_track_genres(self):
        album = self._add_album_with_distinct_genres()
        self.config["lastgenre"]["force"] = False
        self.config["lastgenre"]["source"] = "album"
        self.config["lastgenre"]["cleanup_existing"] = True

        with patch.object(self.plugin.client, "fetch") as fetch:
            self.plugin._process(album, write=False)

        fetch.assert_not_called()
        assert {item.title: item.genres for item in album.items()} == {
            "First": ["First Genre"],
            "Second": ["Second Genre"],
        }

    def test_empty_album_failsafe_preserves_track_genres_without_fallback(self):
        album = self._add_album_with_distinct_genres(first_genres=[])
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "album"

        with patch.object(self.plugin.client, "fetch", return_value=[]):
            self.plugin._process(album, write=False)

        album.load()
        assert album.genres == []
        assert {
            item.title: item.get("genres", with_album=False)
            for item in album.items()
        } == {"First": [], "Second": ["Second Genre"]}

    def test_empty_album_failsafe_applies_fallback_only_to_untagged_tracks(
        self,
    ):
        album = self._add_album_with_distinct_genres(first_genres=[])
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "album"
        self.config["lastgenre"]["fallback"] = "Fallback"

        with patch.object(self.plugin.client, "fetch", return_value=[]):
            self.plugin._process(album, write=False)

        album.load()
        assert album.genres == ["Fallback"]
        assert {
            item.title: item.get("genres", with_album=False)
            for item in album.items()
        } == {"First": ["Fallback"], "Second": ["Second Genre"]}

    def test_empty_album_without_failsafe_applies_fallback_to_all_tracks(self):
        album = self._add_album_with_distinct_genres(first_genres=[])
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "album"
        self.config["lastgenre"]["failsafe"] = False
        self.config["lastgenre"]["fallback"] = "Fallback"

        with patch.object(self.plugin.client, "fetch", return_value=[]):
            self.plugin._process(album, write=False)

        assert [
            item.get("genres", with_album=False) for item in album.items()
        ] == [["Fallback"], ["Fallback"]]

    def test_empty_album_with_successful_lookup_updates_all_tracks(self):
        album = self._add_album_with_distinct_genres(first_genres=[])
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "album"
        self.config["lastgenre"]["fallback"] = "Fallback"

        with patch.object(self.plugin.client, "fetch", return_value=["jazz"]):
            self.plugin._process(album, write=False)

        assert [
            item.get("genres", with_album=False) for item in album.items()
        ] == [["Jazz"], ["Jazz"]]

    def test_album_offline_failsafe_preserves_distinct_track_genres(self):
        album = self._add_album_with_distinct_genres()
        self.config["lastgenre"]["offline"] = True
        self.config["lastgenre"]["source"] = "album"

        with patch.object(self.plugin.client, "fetch") as fetch:
            self.plugin._process(album, write=False)

        fetch.assert_not_called()
        assert {item.title: item.genres for item in album.items()} == {
            "First": ["First Genre"],
            "Second": ["Second Genre"],
        }

    def test_album_lookup_still_updates_track_genres(self):
        album = self._add_album_with_distinct_genres()
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "album"

        with patch.object(self.plugin.client, "fetch", return_value=["jazz"]):
            self.plugin._process(album, write=False)

        assert [item.genres for item in album.items()] == [["Jazz"], ["Jazz"]]

    def test_album_fallback_still_updates_track_genres_without_failsafe(self):
        album = self._add_album_with_distinct_genres()
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "album"
        self.config["lastgenre"]["failsafe"] = False
        self.config["lastgenre"]["fallback"] = "Fallback"

        with patch.object(self.plugin.client, "fetch", return_value=[]):
            self.plugin._process(album, write=False)

        assert [item.genres for item in album.items()] == [
            ["Fallback"],
            ["Fallback"],
        ]

    def test_track_lookup_still_falls_back_to_album(self):
        album = self._add_album_with_distinct_genres()
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "track"

        def fetch(kind, obj, *args):
            return ["jazz"] if kind == "album" else []

        with patch.object(
            self.plugin.client, "fetch", side_effect=fetch
        ) as mock:
            self.plugin._process(album, write=False)

        assert sum(call.args[0] == "track" for call in mock.call_args_list) == 2
        assert [item.genres for item in album.items()] == [["Jazz"], ["Jazz"]]

    def test_album_failsafe_does_not_skip_track_lookups(self):
        album = self._add_album_with_distinct_genres()
        self.config["lastgenre"]["force"] = True
        self.config["lastgenre"]["source"] = "track"

        def fetch(kind, obj, *args):
            return ["jazz"] if kind == "track" and obj.title == "First" else []

        with patch.object(self.plugin.client, "fetch", side_effect=fetch):
            self.plugin._process(album, write=False)

        assert {item.title: item.genres for item in album.items()} == {
            "First": ["Jazz"],
            "Second": ["Second Genre"],
        }

    def _add_album_for_import(self) -> Album:
        item = self.create_item(
            album="Import Album",
            albumartist="Import Artist",
            artist="Import Artist",
            title="Import Track",
        )
        return self.lib.add_album([item])

    def _run_import_stage(self, album):
        """Run the import stage as the importer does, return what it printed."""
        task = Mock(is_album=True, album=album)
        self.io.getoutput()

        with patch.object(
            self.plugin,
            "_get_genre",
            return_value=lastgenre.GenresWithLabel(["Rock"], "test"),
        ):
            for stage in self.plugin.get_import_stages():
                stage(Mock(), task)

        return self.io.getoutput()

    def test_import_stage_does_not_print_genre_changes(self):
        """The import stage must not print by default.

        See #6830: the printed genre changes appeared on top of the importer's
        prompt for the next album, which made the import look frozen.
        """
        self.config["verbose"] = 0
        album = self._add_album_for_import()

        assert self._run_import_stage(album) == ""

        album.load()
        assert album.genres == ["Rock"]

    def test_import_stage_prints_genre_changes_when_verbose(self):
        self.config["verbose"] = 1
        album = self._add_album_for_import()

        assert "genres:" in self._run_import_stage(album)

    def test_offline_import_cleans_up_without_fetching(self):
        self.config["lastgenre"].set(
            {"offline": True, "force": True, "whitelist": False}
        )
        self.plugin.setup()
        item = self.create_item(genres=["hip-hop"])
        album = self.lib.add_album([item])

        with patch.object(self.plugin.client, "fetch") as fetch:
            self.plugin.imported(Mock(), Mock(is_album=True, album=album))

        fetch.assert_not_called()
        album.load()
        assert album.genres == ["Hip Hop"]

    def test_offline_command_cleans_up_without_fetching(self):
        self.config["lastgenre"].set({"whitelist": False, "force": True})
        item = self.add_item(genres=["hip-hop"])

        with patch("beetsplug.lastgenre.client.LastFmClient.fetch") as fetch:
            self.run_with_output("lastgenre", "--offline", "--force", "-A")

        fetch.assert_not_called()
        item.load()
        assert item.genres == ["Hip Hop"]

    def test_offline_config_applies_to_command(self):
        self.config["lastgenre"].set({"offline": True, "whitelist": False})
        item = self.add_item(genres=["hip-hop"])

        with patch("beetsplug.lastgenre.client.LastFmClient.fetch") as fetch:
            self.run_with_output("lastgenre", "-A")

        fetch.assert_not_called()
        item.load()
        assert item.genres == ["Hip Hop"]

    def test_no_duplicate(self):
        """Remove duplicated genres."""
        self._setup_config(count=99)
        assert self.plugin._resolve_genres(["blues", "blues"]) == ["blues"]

    def test_fetch_va_genres_picks_most_popular_track_genre(self):
        """Among fetched track genres, the most common one wins."""
        self._setup_config()
        self.config["lastgenre"]["source"] = "track"
        self.plugin.setup()
        item1 = self.add_item(artist="Artist A")
        item2 = self.add_item(artist="Artist B")
        item3 = self.add_item(artist="Artist C")
        album = self.lib.add_album([item1, item2, item3])

        track_genres = {
            "Artist A": ["rock"],
            "Artist B": ["rock"],
            "Artist C": ["jazz"],
        }
        self.plugin.client.fetch = lambda kind, obj, *args: (
            track_genres[obj.artist] if kind == "track" else []
        )

        assert self.plugin._fetch_va_genres(album) == ["rock"]

    def test_fetch_va_genres_falls_back_to_artist_genre(self):
        """When a track has no genre, fall back to its artist's genre."""
        self._setup_config()
        item = self.add_item(artist="Artist A")
        album = self.lib.add_album([item])

        self.plugin.client.fetch = lambda kind, obj, *args: (
            ["jazz"] if kind == "artist" else []
        )

        assert self.plugin._fetch_va_genres(album) == ["jazz"]

    def test_fetch_va_genres_empty_when_nothing_found(self):
        """Return an empty list when neither track nor artist genres exist."""
        self._setup_config()
        item = self.add_item(artist="Artist A")
        album = self.lib.add_album([item])

        self.plugin.client.fetch = lambda kind, obj, *args: []

        assert self.plugin._fetch_va_genres(album) == []

    def _setup_va_album(self, track_genres, **config):
        """Create a VA album whose tracks return the given Last.fm genres."""
        self.config["lastgenre"]["source"] = "track"
        self._setup_config(**config)
        items = [self.add_item(artist=artist) for artist in track_genres]
        self.plugin.client.fetch = lambda kind, obj, *args: (
            track_genres[obj.artist] if kind == "track" else []
        )
        return self.lib.add_album(items)

    def test_fetch_va_genres_one_vote_per_track(self):
        """A track returning several tags still casts a single vote."""
        album = self._setup_va_album(
            {
                "Artist A": ["jazz", "blues"],
                "Artist B": ["jazz", "blues"],
                "Artist C": ["blues"],
            }
        )

        assert self.plugin._fetch_va_genres(album) == ["jazz"]

    def test_fetch_va_genres_keeps_all_tied_genres(self):
        """All genres tied for the most votes are returned."""
        album = self._setup_va_album(
            {"Artist A": ["rock"], "Artist B": ["jazz"]}
        )

        assert self.plugin._fetch_va_genres(album) == ["jazz", "rock"]

    def test_fetch_va_genres_ties_ordered_by_mentions(self):
        """Ties are ordered by how many tracks mention the genre."""
        album = self._setup_va_album(
            {"Artist A": ["rock"], "Artist B": ["jazz", "rock"]}
        )

        assert self.plugin._fetch_va_genres(album) == ["rock", "jazz"]

    def test_fetch_va_genres_votes_for_top_whitelisted_genre(self):
        """A track votes for its first genre that passes the whitelist."""
        album = self._setup_va_album(
            {"Artist A": ["seen live", "rock"], "Artist B": ["jazz"]}
        )
        self.plugin.whitelist = {"rock"}

        assert self.plugin._fetch_va_genres(album) == ["rock"]

    def test_fetch_va_genres_votes_for_whitelisted_c14n_parent(self):
        """A track with only non-whitelisted tags votes for their parent."""
        album = self._setup_va_album(
            {
                "Artist A": ["delta blues"],
                "Artist B": ["country blues"],
                "Artist C": ["jazz"],
            },
            canonical=True,
            whitelist={"blues", "jazz"},
        )

        assert self.plugin._fetch_va_genres(album) == ["blues"]

    def test_fetch_genre(self):
        class MockPylastElem:
            def __init__(self, name):
                self.name = name

            def get_name(self):
                return self.name

        class MockPylastObj:
            def get_top_tags(self):
                tag1 = Mock()
                tag1.weight = 90
                tag1.item = MockPylastElem("Pop")
                tag2 = Mock()
                tag2.weight = 40
                tag2.item = MockPylastElem("Rap")
                return [tag1, tag2]

        plugin = lastgenre.LastGenrePlugin()
        res = plugin.client.fetch_genres(MockPylastObj())
        assert res == ["pop", "rap"]

        plugin.client.min_weight = 50
        res = plugin.client.fetch_genres(MockPylastObj())
        assert res == ["pop"]

    def test_pro_required_error_logged(self):
        logger = Mock()
        client = lastgenre.client.LastFmClient(logger, 0, {}, [])
        pylast_error = lastgenre.client.pylast.WSError(
            None,
            12,
            "Pro Required - The owner of this API key must have an active "
            "Pro subscription to call this method",
        )
        obj = Mock()
        obj.get_top_tags.side_effect = pylast_error

        assert client.fetch_genres(obj) == []
        assert client.fetch_genres(obj) == []

        message = (
            "Last.fm Pro required; genre lookup unavailable. "
            "Consider using the lastgenre.cleanup_existing option "
            "to process pre-existing genre tags."
        )
        assert logger.error.call_count == 2
        logger.error.assert_called_with(message)
        logger.warning.assert_not_called()
        logger.debug.assert_not_called()

    def test_other_lastfm_errors_remain_debug_only(self):
        logger = Mock()
        client = lastgenre.client.LastFmClient(logger, 0, {}, [])
        pylast_error = lastgenre.client.pylast.WSError(
            None, 12, "A different Last.fm error"
        )
        obj = Mock()
        obj.get_top_tags.side_effect = pylast_error

        assert client.fetch_genres(obj) == []

        logger.debug.assert_called_once_with("last.fm error: {}", pylast_error)
        logger.warning.assert_not_called()

    def test_sort_by_depth(self):
        self._setup_config(canonical=True)
        # Normal case.
        tags = ("electronic", "ambient", "post-rock", "downtempo")
        res = lastgenre.sort_by_depth(tags, self.plugin.c14n_branches)
        assert res == ["post-rock", "downtempo", "ambient", "electronic"]
        # Non-canonical tag ('chill out') present.
        tags = ("electronic", "ambient", "chill out")
        res = lastgenre.sort_by_depth(tags, self.plugin.c14n_branches)
        assert res == ["ambient", "electronic", "chill out"]

    def test_cleanup_keeps_whitelisted_genre_outside_tree(self):
        self.config["lastgenre"]["force"] = False
        self.config["lastgenre"]["cleanup_existing"] = True
        self._setup_config(
            whitelist=False, canonical=False, count=10, prefer_specific=True
        )
        self.plugin.whitelist = {"custom genre"}

        item = _common.item()
        item.genres = ["custom genre"]

        assert self.plugin._get_genre(item) == (
            ["Custom Genre"],
            "keep + cleanup, whitelist",
        )

    # Ignorelist tests in resolve_genres and _is_ignored

    def test_ignorelist_filters_genres_in_resolve(self):
        """Ignored genres are stripped by _resolve_genres (no c14n).

        Artist-specific and global patterns are both applied.
        """
        self._setup_config(whitelist=False, canonical=False)
        self.plugin.ignore_patterns = defaultdict(
            list,
            {
                "the artist": [re.compile(r"^metal$", re.IGNORECASE)],
                "*": [re.compile(r"^rock$", re.IGNORECASE)],
            },
        )
        result = self.plugin._resolve_genres(
            ["metal", "rock", "jazz"], artist="the artist"
        )
        assert "metal" not in result, (
            "artist-specific ignored genre must be removed"
        )
        assert "rock" not in result, "globally ignored genre must be removed"
        assert "jazz" in result, "non-ignored genre must survive"

    def test_ignorelist_stops_c14n_ancestry_walk(self):
        """An ignored tag's c14n parents don't bleed into the result.

        Without ignorelist, 'delta blues' canonicalizes to 'blues'.
        With 'delta blues' ignored the tag is skipped entirely in the
        c14n loop, so 'blues' must not appear either.
        """
        self._setup_config(whitelist=False, canonical=True, count=99)
        self.plugin.ignore_patterns = defaultdict(
            list, {"the artist": [re.compile(r"^delta blues$", re.IGNORECASE)]}
        )
        result = self.plugin._resolve_genres(
            ["delta blues"], artist="the artist"
        )
        assert result == [], (
            "ignored tag must not contribute c14n parents to the result"
        )

    def test_ignorelist_c14n_no_whitelist_keeps_oldest_ancestor(self):
        """With c14n on and whitelist off, ignorelist must not change the
        parent-selection rule: only the oldest ancestor is returned.
        """
        self._setup_config(whitelist=False, canonical=True, count=99)
        # ignorelist targets an unrelated genre — must not affect parent walking
        self.plugin.ignore_patterns = defaultdict(
            list, {"*": [re.compile(r"^jazz$", re.IGNORECASE)]}
        )
        result = self.plugin._resolve_genres(["delta blues"])
        assert result == ["blues"], (
            "oldest ancestor only must be returned, not the full parent chain"
        )

    def test_ignorelist_c14n_no_whitelist_drops_ignored_ancestor(self):
        """With c14n on and whitelist off, if the oldest ancestor itself is
        ignored it must be dropped and the tag contributes nothing.
        """
        self._setup_config(whitelist=False, canonical=True, count=99)
        self.plugin.ignore_patterns = defaultdict(
            list, {"*": [re.compile(r"^blues$", re.IGNORECASE)]}
        )
        result = self.plugin._resolve_genres(["delta blues"])
        assert result == [], (
            "ignored oldest ancestor must not appear in the result"
        )

    # _filter_valid tests

    def test_filter_valid_no_whitelist_no_ignorelist_returns_all(self):
        """With neither whitelist nor ignorelist, all non-empty genres pass."""
        self._setup_config(whitelist=False)
        self.plugin.ignore_patterns = defaultdict(list)
        result = self.plugin._filter_valid(["rock", "jazz", "blues"])
        assert result == ["rock", "jazz", "blues"]

    def test_filter_valid_strips_empty_and_whitespace(self):
        """Empty strings and whitespace-only strings are always removed."""
        self._setup_config(whitelist=False)
        self.plugin.ignore_patterns = defaultdict(list)
        result = self.plugin._filter_valid(["rock", "", "  ", "blues"])
        assert result == ["rock", "blues"]

    def test_filter_valid_whitelist_drops_unknown_genres(self):
        """Genres not in the whitelist are removed."""
        self._setup_config(whitelist={"rock", "blues"})
        result = self.plugin._filter_valid(["rock", "jazz", "blues"])
        assert result == ["rock", "blues"]

    def test_filter_valid_whitelist_is_case_insensitive(self):
        """Whitelist lookup is lowercased, so genre case doesn't matter."""
        self._setup_config(whitelist={"rock"})
        result = self.plugin._filter_valid(["Rock", "ROCK", "rock"])
        assert result == ["Rock", "ROCK", "rock"]

    def test_filter_valid_ignorelist_drops_matched_genres(self):
        """Genres matching ignorelist patterns are removed."""
        self._setup_config(whitelist=False)
        self.plugin.ignore_patterns = defaultdict(
            list, {"*": [re.compile(r"^metal$", re.IGNORECASE)]}
        )
        result = self.plugin._filter_valid(["rock", "metal", "jazz"])
        assert result == ["rock", "jazz"]

    def test_filter_valid_ignorelist_artist_specific(self):
        """Artist-specific ignorelist patterns apply only for that artist."""
        self._setup_config(whitelist=False)
        self.plugin.ignore_patterns = defaultdict(
            list, {"the artist": [re.compile(r"^noise$", re.IGNORECASE)]}
        )
        assert self.plugin._filter_valid(
            ["noise", "rock"], artist="the artist"
        ) == ["rock"]
        assert self.plugin._filter_valid(["noise", "rock"], artist="other") == [
            "noise",
            "rock",
        ]

    def test_filter_valid_whitelist_and_ignorelist_combined(self):
        """Whitelist is applied first; ignorelist further filters the remainder."""
        self._setup_config(whitelist={"rock", "metal", "jazz"})
        self.plugin.ignore_patterns = defaultdict(
            list, {"*": [re.compile(r"^metal$", re.IGNORECASE)]}
        )
        result = self.plugin._filter_valid(["rock", "metal", "pop", "jazz"])
        assert result == ["rock", "jazz"]


@pytest.fixture
def mock_lastfm(monkeypatch):
    """Return a function that makes the last.fm client serve `mock_genres`.

    `mock_genres` maps the arguments of a client lookup to the genres it
    returns: the lookup kind, followed by the extra arguments of per-artist
    lookups (used for multi-valued albumartists), e.g.

        {
            ("album",): ["Jazz"],
            ("album", "Artist A", "the album"): ["Rock"],
            ("album_artist", "Artist A"): ["Rock"],
        }

    Spell out empty results (`("album",): []`) to show a lookup found nothing.
    A lookup without a matching entry returns no genres as well.
    """

    def install(mock_genres):
        def fake_fetch(_, kind, __, *args):
            return mock_genres.get((kind, *args), [])

        monkeypatch.setattr(
            "beetsplug.lastgenre.client.LastFmClient.fetch", fake_fetch
        )

    return install


@pytest.mark.parametrize(
    "config_values, item_genre, mock_genres, expected_result",
    [
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",  # means album or artist genre
                "whitelist": True,
                "canonical": False,
                "prefer_specific": False,
                "count": 10,
            },
            ["Blues"],
            {("album",): ["Jazz"]},
            (["Blues", "Jazz"], "keep + album, whitelist"),
            id="force-keep-whitelisted",
        ),
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": True,
                "canonical": False,
                "prefer_specific": False,
                "count": 10,
            },
            ["original unknown", "Blues"],
            {("album",): ["Jazz"]},
            (["Blues", "Jazz"], "keep + album, whitelist"),
            id="force-keep-whitelisted-unknown-original",
        ),
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": True,
                "canonical": False,
                "prefer_specific": False,
            },
            [],
            {("album",): ["Jazz"]},
            (["Jazz"], "album, whitelist"),
            id="force-keep-whitelisted-empty-tag",
        ),
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "artist",  # means artist genre, original or fallback
                "whitelist": True,
                "canonical": False,
                "prefer_specific": False,
                "count": 10,
            },
            ["original unknown", "Blues"],
            {("album",): ["Jazz"], ("artist",): ["Pop"]},
            (["Blues", "Pop"], "keep + artist, whitelist"),
            id="force-keep-artist-configured",
        ),
        _p(
            {
                "force": False,
                "keep_existing": False,
                "source": "album",
                "whitelist": False,
                "canonical": False,
                "prefer_specific": False,
            },
            ["any genre"],
            {("album",): ["Jazz"]},
            (["any genre"], "keep any, no-force"),
            id="no-force-whitelist-disabled",
        ),
        _p(
            {
                "force": False,
                "keep_existing": False,
                "source": "album",
                "whitelist": False,
                "canonical": False,
                "prefer_specific": False,
            },
            [],
            {("album",): ["Jazzin"]},
            (["Jazzin"], "album, any"),
            id="no-force-empty-tag-no-whitelist",
        ),
        # Canonicalize original genre when force is **off** and
        # whitelist, canonical and cleanup_existing are on.
        # A custom whitelist resolves "Cosmic Disco" to "Disco" and "Electronic".
        _p(
            {
                "force": False,
                "keep_existing": False,
                "source": "artist",
                "whitelist": ["disco", "electronic"],
                "canonical": True,
                "cleanup_existing": True,
                "prefer_specific": False,
                "count": 10,
            },
            ["Cosmic Disco"],
            {("artist",): []},
            (["Disco", "Electronic"], "keep + cleanup, whitelist"),
            id="canonicalize-existing-genre-with-cleanup",
        ),
        _p(
            {
                "force": False,
                "cleanup_existing": True,
                "whitelist": True,
                "failsafe": False,
                "fallback": "fallback genre",
            },
            ["not whitelisted"],
            {},
            (["fallback genre"], "fallback"),
            id="failed-cleanup-uses-fallback-without-failsafe",
        ),
        _p(
            {
                "force": False,
                "cleanup_existing": True,
                "whitelist": True,
                "failsafe": False,
            },
            ["not whitelisted"],
            {},
            ([], "fallback unconfigured"),
            id="failed-cleanup-without-fallback-clears-genre",
        ),
        _p(
            {
                "force": False,
                "cleanup_existing": True,
                "whitelist": True,
                "fallback": "fallback genre",
            },
            ["not whitelisted"],
            {},
            (["not whitelisted"], "original failsafe"),
            id="failed-cleanup-default-failsafe-preserves-original",
        ),
        _p(
            {
                "force": False,
                "cleanup_existing": True,
                "whitelist": True,
                "failsafe": True,
            },
            ["not whitelisted"],
            {},
            (["not whitelisted"], "original failsafe"),
            id="failed-cleanup-failsafe-without-fallback",
        ),
        _p(
            {"force": False, "cleanup_existing": True, "whitelist": True},
            ["not whitelisted", "Jazz"],
            {},
            (["Jazz"], "keep + cleanup, whitelist"),
            id="cleanup-failsafe-accepts-partial-result",
        ),
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "track",  # means track,album,artist,...
                "whitelist": False,
                "canonical": False,
                "prefer_specific": False,
                "count": 10,
            },
            ["unknown genre"],
            {("track",): [], ("album",): [], ("artist",): ["Jazz"]},
            (["Unknown Genre", "Jazz"], "keep + artist, any"),
            id="fallback-through-stages-until-found",
        ),
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "track",
                "whitelist": False,
                "fallback": "fallback genre",
                "canonical": False,
                "prefer_specific": False,
            },
            ["any existing"],
            {("track",): [], ("album",): [], ("artist",): []},
            (["any existing"], "original fallback"),
            id="keep-original-with-keep-existing-without-whitelist",
        ),
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "track",
                "whitelist": True,
                "fallback": "fallback genre",
                "canonical": False,
                "prefer_specific": False,
            },
            ["Jazz"],
            {("track",): [], ("album",): [], ("artist",): []},
            (["Jazz"], "original fallback"),
            id="keep-valid-original-with-keep-existing-with-whitelist",
        ),
        _p(
            {
                "force": True,
                "keep_existing": False,
                "source": "track",
                "whitelist": True,
                "failsafe": False,
                "fallback": "fallback genre",
                "canonical": False,
                "prefer_specific": False,
            },
            ["Jazz"],
            {("track",): [], ("album",): [], ("artist",): []},
            (["fallback genre"], "fallback"),
            id="fallback-without-keep-existing",
        ),
        _p(
            {
                "force": True,
                "keep_existing": False,
                "source": "track",
                "whitelist": True,
                "fallback": "fallback genre",
                "canonical": False,
                "prefer_specific": False,
            },
            ["not whitelisted"],
            {("track",): [], ("album",): [], ("artist",): []},
            (["not whitelisted"], "original failsafe"),
            id="default-failsafe-preserves-original-on-empty-lookup",
        ),
        _p(
            {
                "force": True,
                "keep_existing": False,
                "source": "track",
                "whitelist": True,
                "failsafe": True,
                "fallback": "fallback genre",
                "canonical": False,
                "prefer_specific": False,
            },
            ["not whitelisted"],
            {("track",): [], ("album",): [], ("artist",): []},
            (["not whitelisted"], "original failsafe"),
            id="failsafe-keeps-unusable-original-over-fallback",
        ),
        _p(
            {
                "force": True,
                "keep_existing": False,
                "source": "track",
                "whitelist": True,
                "failsafe": True,
                "fallback": "fallback genre",
                "canonical": False,
                "prefer_specific": False,
            },
            [],
            {("track",): [], ("album",): [], ("artist",): []},
            (["fallback genre"], "fallback"),
            id="failsafe-without-original-uses-fallback",
        ),
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "track",
                "whitelist": True,
                "fallback": "fallback genre",
                "canonical": False,
                "prefer_specific": False,
            },
            [],
            {("track",): [], ("album",): [], ("artist",): []},
            (["fallback genre"], "fallback"),
            id="fallback-when-no-original-genre",
        ),
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": True,
                "count": 5,
                "canonical": False,
                "prefer_specific": False,
            },
            ["original unknown", "Blues", "Rock", "Folk", "Metal"],
            {("album",): ["Jazz", "Bebop", "Hardbop"]},
            (
                ["Blues", "Rock", "Folk", "Metal", "Jazz"],
                "keep + album, whitelist",
            ),
            id="limit-many-results",
        ),
        # fallback to next stage (artist) if no allowed original present
        # and no album genre were fetched.
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": True,
                "fallback": "fallback genre",
                "canonical": False,
                "prefer_specific": False,
            },
            ["not whitelisted original"],
            {("album",): [], ("artist",): ["Jazz"]},
            (["Jazz"], "keep + artist, whitelist"),
            id="fallback-to-artist-when-original-and-album-invalid",
        ),
        # canonicalization transforms non-whitelisted genres to canonical forms
        #
        # A custom whitelist resolves "Acid Techno" to "Techno" and "Electronic".
        _p(
            {
                "force": True,
                "keep_existing": False,
                "source": "album",
                "whitelist": ["techno", "electronic"],
                "canonical": True,
                "prefer_specific": False,
                "count": 10,
            },
            [],
            {("album",): ["acid techno"]},
            (["Techno", "Electronic"], "album, whitelist"),
            id="canonicalize-non-whitelisted-fetched-genre",
        ),
        # canonicalization transforms whitelisted genres to canonical forms and
        # includes originals
        #
        # "Detroit Techno" is in the default whitelist, thus it stays and and also gets
        # resolved "up" in the tree to "Techno" and "Electronic". The same happens for
        # newly fetched genre "Acid House".
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": True,
                "canonical": True,
                "prefer_specific": False,
                "count": 10,
                "extended_debug": True,
            },
            ["detroit techno"],
            {("album",): ["acid house"]},
            (
                [
                    "Detroit Techno",
                    "Techno",
                    "Electronic",
                    "Acid House",
                    "House",
                ],
                "keep + album, whitelist",
            ),
            id="canonicalize-whitelisted-original-and-fetched-genres",
        ),
        # canonicalization transforms non-whitelisted original genres to canonical
        # forms and deduplication works.
        #
        # A custom whitelist resolves "Cosmic Disco" to "Disco" and "Electronic".
        # "Detroit Techno" resolves to "Techno" and "Electronic", which is deduplicated.
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": [
                    "disco",
                    "electronic",
                    "detroit techno",
                    "techno",
                ],
                "canonical": True,
                "prefer_specific": False,
                "count": 10,
            },
            ["Cosmic Disco"],
            {("album",): ["Detroit Techno"]},
            (
                ["Disco", "Electronic", "Detroit Techno", "Techno"],
                "keep + album, whitelist",
            ),
            id="canonicalize-and-deduplicate-original-and-fetched-genres",
        ),
        # canonicalization transforms non-whitelisted original genres to canonical
        # forms and deduplication works, **even** when no new genres are found online.
        #
        # A custom whitelist resolves "Cosmic Disco" to "Disco" and "Electronic".
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": ["disco", "electronic"],
                "canonical": True,
                "prefer_specific": False,
                "count": 10,
            },
            ["Cosmic Disco"],
            {("album",): [], ("artist",): []},
            (["Disco", "Electronic"], "keep + original fallback, whitelist"),
            id="canonicalize-and-deduplicate-without-new-genres",
        ),
        # Semicolon-delimited genre tag from an external mediafile
        # ("Jazz; Funk; Soul" as a single element) is split by
        # DelimitedString.normalize() on assignment and returned as three
        # individual genres via the "original fallback" path when all Last.fm
        # stages return empty.
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": False,
                "canonical": False,
                "prefer_specific": False,
                "count": 10,
            },
            ["Jazz; Funk; Soul"],
            {("album",): [], ("artist",): []},
            (["Jazz", "Funk", "Soul"], "original fallback"),
            id="split-semicolon-delimited-original-genres",
        ),
        # Multiple whitelisted genres in the multi-valued `genres` field must
        # NOT be wiped when Last.fm returns no tags — whether the album is not
        # found at all or exists but has no tags. Both scenarios produce an
        # empty list from the fetcher and must be preserved via "original
        # fallback".
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": True,
                "canonical": False,
                "prefer_specific": False,
            },
            ["Baroque", "Classical"],
            {("album",): [], ("artist",): []},
            (["Baroque", "Classical"], "original fallback"),
            id="preserve-multiple-whitelisted-genres-on-empty-fetch",
        ),
        # 'hip-hop' and 'hiphop' both normalize to 'hip hop' via aliases, so
        # the original fallback path must deduplicate them.
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": True,
                "canonical": False,
                "prefer_specific": False,
                "aliases": {"hip hop": ["hip-hop", "hiphop"]},
            },
            ["hip-hop", "hiphop"],
            {("album",): [], ("artist",): []},
            (["hip hop"], "original fallback"),
            id="deduplicate-alias-normalized-original-genres",
        ),
        # The album lookup and both per-artist album lookups (the entries for
        # "Artist A" and "Artist B" are missing) find nothing, so the artist
        # stage provides the genres.
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": False,
                "canonical": False,
                "prefer_specific": False,
                "count": 10,
            },
            [],
            {("album",): [], ("artist",): ["Jazz"]},
            (["Jazz"], "artist, any"),
            id="empty-multi-valued-album-lookups-fall-through-to-artist",
        ),
        # The per-artist album lookups are only answered for the exact
        # (artist, album) arguments listed here, so passing wrong arguments
        # finds no genres and the test fails.
        _p(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": False,
                "canonical": False,
                "prefer_specific": False,
                "count": 10,
            },
            [],
            {
                ("album",): [],
                ("artist",): ["Pop"],
                ("album", "Artist A", "the album"): ["Rock"],
                ("album", "Artist B", "the album"): ["Jazz"],
            },
            (["Rock", "Jazz"], "multi-valued albumartist album, any"),
            id="multi-valued-albumartist-album-lookups",
        ),
    ],
)
def test_get_genre(
    mock_lastfm,
    config,
    config_values,
    item_genre,
    mock_genres,
    expected_result,
    tmp_path,
):
    """Test _get_genre with various configurations."""
    mock_lastfm(mock_genres)
    config_values = config_values.copy()
    if isinstance(config_values.get("whitelist"), list):
        whitelist_path = tmp_path / "whitelist.txt"
        whitelist_path.write_text(
            "\n".join(config_values["whitelist"]), encoding="utf-8"
        )
        config_values["whitelist"] = str(whitelist_path)
    config["lastgenre"].set(config_values)
    plugin = lastgenre.LastGenrePlugin()
    # Loads the configured whitelist and canonicalization tree. With the
    # whitelist enabled the plugin filters the results itself, so the mocked
    # genres don't need to be pre-filtered.
    plugin.setup()

    item = _common.item()
    item.genres = item_genre
    # Needed for the per-artist lookups of multi-valued albumartists
    item.albumartists = ["Artist A", "Artist B"]

    # Run
    result = plugin._get_genre(item)
    assert (result.genres, result.label) == expected_result


@pytest.mark.parametrize(
    "mock_genres, expected_result",
    [
        _p(
            {("album",): [], ("album_artist",): ["Jazz"]},
            (["Jazz"], "albumartist, any"),
            id="albumartist-genres",
        ),
        _p(
            {
                ("album",): [],
                ("album_artist",): [],
                ("album_artist", "Artist A"): ["Rock"],
                ("album_artist", "Artist B"): ["Jazz"],
            },
            (["Rock", "Jazz"], "multi-valued albumartist, any"),
            id="multi-valued-albumartist-genres",
        ),
        _p(
            {("album",): [], ("album_artist",): []},
            ([], "fallback unconfigured"),
            id="no-albumartist-genres",
        ),
    ],
)
def test_get_genre_album(mock_lastfm, config, mock_genres, expected_result):
    """Test the artist stage that only exists for albums.

    Items fetch a single "artist" genre. Albums fetch "album_artist" genres
    and fall back to one lookup per entry of the multi-valued `albumartists`.
    `test_get_genre` only passes Items, so it cannot reach this stage.
    """
    mock_lastfm(mock_genres)
    config["lastgenre"].set(
        {"source": "artist", "whitelist": False, "count": 10, "force": True}
    )
    plugin = lastgenre.LastGenrePlugin()
    plugin.setup()

    album = Album()
    album.albumartist = "Artist Group"
    album.albumartists = ["Artist A", "Artist B"]
    album.album = "the album"
    album.genres = []

    result = plugin._get_genre(album)
    assert (result.genres, result.label) == expected_result


@pytest.mark.parametrize(
    "genres, failsafe, fallback, expected",
    [
        ([], True, "Fallback", (["Fallback"], "fallback")),
        ([], True, None, ([], "fallback unconfigured")),
        (
            ["not a genre"],
            True,
            "Fallback",
            (["not a genre"], "original failsafe"),
        ),
        (["not a genre"], False, "Fallback", (["Fallback"], "fallback")),
        (["not a genre"], False, None, ([], "fallback unconfigured")),
        (
            ["hip-hop"],
            False,
            "Fallback",
            (["Hip Hop"], "keep + cleanup, whitelist"),
        ),
    ],
)
def test_offline_mode_preserves_or_cleans_existing_genres(
    config, genres, failsafe, fallback, expected
):
    config["lastgenre"].set(
        {
            "offline": True,
            "force": True,
            "failsafe": failsafe,
            "fallback": fallback,
        }
    )
    plugin = lastgenre.LastGenrePlugin()
    album = Album(album="Test", albumartist="Artist", genres=genres)

    with patch.object(plugin.client, "fetch") as fetch:
        assert plugin._get_genre(album) == expected
    fetch.assert_not_called()


def test_offline_mode_canonicalizes_existing_genre(config):
    config["lastgenre"].set(
        {"offline": True, "canonical": True, "whitelist": False}
    )
    plugin = lastgenre.LastGenrePlugin()
    item = _common.item()
    item.genres = ["viking metal"]

    with patch.object(plugin.client, "fetch") as fetch:
        assert plugin._get_genre(item)[0] == ["Rock"]
    fetch.assert_not_called()


class TestIgnorelist(PluginTestHelper):
    """Ignorelist pattern matching tests independent of resolve_genres."""

    plugin = "lastgenre"

    @pytest.mark.parametrize(
        "ignorelist_dict, artist, genre, expected_forbidden",
        [
            # Global ignorelist - simple word
            ({"*": ["spoken word"]}, "Any Artist", "spoken word", True),
            ({"*": ["spoken word"]}, "Any Artist", "jazz", False),
            # Global ignorelist - regex pattern
            (
                {"*": [".*electronic.*"]},
                "Any Artist",
                "ambient electronic",
                True,
            ),
            ({"*": [".*electronic.*"]}, "Any Artist", "jazz", False),
            # Artist-specific ignorelist
            ({"metallica": ["metal"]}, "Metallica", "metal", True),
            ({"metallica": ["metal"]}, "Iron Maiden", "metal", False),
            # Case insensitive matching
            ({"metallica": ["metal"]}, "METALLICA", "METAL", True),
            # Full-match behavior: plain "metal" must not match "heavy metal"
            ({"metallica": ["metal"]}, "Metallica", "heavy metal", False),
            # Regex behavior: explicit pattern ".*metal.*" may match "heavy metal"
            ({"metallica": [".*metal.*"]}, "Metallica", "heavy metal", True),
            # Artist-specific ignorelist - exact match
            (
                {"metallica": ["^Heavy Metal$"]},
                "Metallica",
                "classic metal",
                False,
            ),
            # Combined global and artist-specific
            (
                {"*": ["spoken word"], "metallica": ["metal"]},
                "Metallica",
                "spoken word",
                True,
            ),
            (
                {"*": ["spoken word"], "metallica": ["metal"]},
                "Metallica",
                "metal",
                True,
            ),
            # Complex regex pattern with multiple features (raw string)
            (
                {
                    "fracture": [
                        r"^(heavy|black|power|death)?\s?(metal|rock)$|\w+-metal\d*$"
                    ]
                },
                "Fracture",
                "power metal",
                True,
            ),
            # Complex regex pattern with multiple features (regular string)
            (
                {"amon tobin": ["d(rum)?[ n/]*b(ass)?"]},
                "Amon Tobin",
                "dnb",
                True,
            ),
            # Empty ignorelist
            ({}, "Any Artist", "any genre", False),
        ],
    )
    def test_ignorelist_patterns(
        self, ignorelist_dict, artist, genre, expected_forbidden
    ):
        """Test ignorelist pattern matching logic directly."""

        with self.configure_plugin({"ignorelist": ignorelist_dict}):
            plugin = lastgenre.LastGenrePlugin()
            result = is_ignored(
                plugin._log, plugin.ignore_patterns, genre, artist
            )

        assert result == expected_forbidden

    @pytest.mark.parametrize(
        "ignorelist_config, expected_ignorelist",
        [
            # Basic artist with single pattern
            ({"metallica": ["metal"]}, {"metallica": ["metal"]}),
            # Global ignorelist with '*' key
            ({"*": ["spoken word"]}, {"*": ["spoken word"]}),
            # Multiple patterns per artist
            (
                {"metallica": ["metal", ".*rock.*"]},
                {"metallica": ["metal", ".*rock.*"]},
            ),
            # Combined global and artist-specific
            (
                {"*": ["spoken word"], "metallica": ["metal"]},
                {"*": ["spoken word"], "metallica": ["metal"]},
            ),
            # Invalid regex pattern that gets escaped (full-match literal fallback)
            (
                {"artist": ["[invalid(regex"]},
                {"artist": ["\\[invalid\\(regex"]},
            ),
            # Disabled via False / empty dict — both produce empty dict
            (False, {}),
            ({}, {}),
        ],
    )
    def test_ignorelist_config_format(
        self, ignorelist_config, expected_ignorelist
    ):
        """Test ignorelist parsing/compilation with isolated config state."""

        with self.configure_plugin({"ignorelist": ignorelist_config}):
            plugin = lastgenre.LastGenrePlugin()
            ignore_patterns = {
                artist: [pattern.pattern for pattern in patterns]
                for artist, patterns in plugin.ignore_patterns.items()
            }

        assert ignore_patterns == expected_ignorelist

    @pytest.mark.parametrize(
        "invalid_config, expected_error_message",
        [
            # A plain string (e.g. accidental file path) instead of a mapping
            ("/path/to/ignorelist.txt", "must be a dict"),
            # An integer instead of a mapping
            (42, "must be a dict"),
            # A list of strings instead of a mapping
            (["spoken word", "comedy"], "must be a dict"),
            # A mapping with a non-list value
            ({"metallica": "metal"}, "must be a list"),
        ],
    )
    def test_ignorelist_config_format_errors(
        self, invalid_config, expected_error_message
    ):
        """Test ignorelist config validation errors in isolated config."""
        with (
            pytest.raises(confuse.ConfigTypeError) as exc_info,
            self.configure_plugin({"ignorelist": invalid_config}),
        ):
            lastgenre.LastGenrePlugin()

        assert expected_error_message in str(exc_info.value)

    def test_ignorelist_multivalued_albumartist_fallback(
        self, monkeypatch, config
    ):
        """`stage_artist=None` fallback must not re-drop per-artist results."""
        config["lastgenre"]["ignorelist"] = {
            "Artist A": ["Metal"],
            "Artist Group": ["Metal"],
        }
        config["lastgenre"]["whitelist"] = False
        config["lastgenre"]["count"] = 10

        plugin = lastgenre.LastGenrePlugin()
        plugin.setup()

        def fake_fetch(_, kind, obj, *args):
            if kind == "album_artist" and args:
                album_artist = args[0]
                return {"Artist A": ["Rock"], "Artist B": ["Metal", "Jazz"]}[
                    album_artist
                ]
            return []

        monkeypatch.setattr(
            "beetsplug.lastgenre.client.LastFmClient.fetch", fake_fetch
        )

        obj = Album()
        obj.albumartist = "Artist Group"
        obj.album = "Album Title"
        obj.albumartists = ["Artist A", "Artist B"]

        result = plugin._get_genre(obj)

        assert "multi-valued albumartist" in result.label
        assert "Metal" in result.genres


class TestAliases(PluginTestHelper):
    """Alias pattern matching and loading tests."""

    plugin = "lastgenre"

    @pytest.mark.parametrize(
        "aliases_dict, genre, expected",
        [
            # Static replacement
            ({"foo bar": ["foobar"]}, "foobar", "foo bar"),
            # Template with back-reference
            ({r"\1 music": [r"(fake)[ /-]*music"]}, "fake-music", "fake music"),
            # Template with multiple back-references
            ({r"\1-\2": [r"(x)[ /-]*(y)"]}, "x y", "x-y"),
            # Case-insensitive matching
            ({"foo bar": ["foobar"]}, "FOOBAR", "foo bar"),
            # No match — genre returned as-is (lowercased)
            ({"foo bar": ["foobar"]}, "jazz", "jazz"),
            # Empty alias list → no-op
            ({}, "something", "something"),
        ],
    )
    def test_normalize_genre(
        self, aliases_dict: dict[str, list[str]], genre: str, expected: str
    ) -> None:
        """Test normalize_genre() with static and template canonical names."""
        alias_patterns = [
            (re.compile(pat, re.IGNORECASE), template.lower())
            for template, patterns in aliases_dict.items()
            for pat in patterns
        ]
        assert normalize_genre(Mock(), alias_patterns, genre) == expected

    def test_normalize_genre_invalid_template_does_not_crash(self) -> None:
        """Invalid replacement templates are skipped instead of crashing."""
        logger = Mock()
        alias_patterns = [
            (re.compile(r"(hip)[ /-]*hop", re.IGNORECASE), r"\g<2> hop")
        ]

        assert normalize_genre(logger, alias_patterns, "hip-hop") == "hip-hop"
        logger.warning.assert_called_once()

    def test_aliases_config_format(self):
        """Test _load_aliases() loading from inline config dict."""
        # Multi-pattern list: proves all patterns are loaded, not just the first
        with self.configure_plugin(
            {"aliases": {"hip hop": ["hip-hop", "hiphop"]}}
        ):
            plugin = lastgenre.LastGenrePlugin()
            assert (
                normalize_genre(plugin._log, plugin.alias_patterns, "hip-hop")
                == "hip hop"
            )
            assert (
                normalize_genre(plugin._log, plugin.alias_patterns, "hiphop")
                == "hip hop"
            )

    @pytest.mark.parametrize(
        "invalid_config, expected_error",
        [
            # Plain string instead of mapping
            ("/path/to/aliases.txt", "must be a dict"),
            # Integer
            (42, "must be a dict"),
            # Mapping with non-list value
            ({"hip hop": "hip-hop"}, "must be a list"),
        ],
    )
    def test_aliases_config_format_errors(self, invalid_config, expected_error):
        """Test that invalid aliases config values raise confuse.ConfigTypeError."""
        with (
            pytest.raises(confuse.ConfigTypeError) as exc_info,
            self.configure_plugin({"aliases": invalid_config}),
        ):
            lastgenre.LastGenrePlugin()
        assert expected_error in str(exc_info.value)

    def test_normalize_before_whitelist(self):
        """Aliases normalize BEFORE whitelist filtering.

        'hip-hop' is not on the whitelist but 'hip hop' is.  With aliases
        enabled the tag must survive whitelist filtering.
        """
        with self.configure_plugin(
            {"aliases": {"hip hop": ["hip-hop", "hiphop"]}}
        ):
            plugin = lastgenre.LastGenrePlugin()
            # Inject only 'hip hop' into the whitelist to prove the alias fired.
            plugin.whitelist = {"hip hop"}

            result = plugin._resolve_genres(["hip-hop"])
        assert result == ["hip hop"], (
            "alias must normalize 'hip-hop' → 'hip hop' before whitelist check"
        )

    def test_original_fallback_keeps_all_alias_normalized_genres(self, config):
        """Original-fallback path alias-normalizes without truncating to count.

        Covers force + keep_existing + whitelist + aliases with an empty
        Last.fm response, so ``_get_genre`` falls back to the item's own
        (alias-normalized) genres.

        With ``count`` set to 1, both 'hip-hop' (whitelisted only after
        normalizing to 'hip hop') and the already-whitelisted 'Jazz' must
        survive, proving the count limit isn't applied early.
        """
        with self.configure_plugin(
            {
                "force": True,
                "keep_existing": True,
                "source": "album",
                "whitelist": True,
                "count": 1,
                "aliases": {"hip hop": ["hip-hop", "hiphop"]},
            }
        ):
            plugin = lastgenre.LastGenrePlugin()
            plugin.whitelist = {"hip hop", "jazz"}

            item = _common.item()
            item.genres = ["hip-hop", "Jazz"]

            with patch(
                "beetsplug.lastgenre.client.LastFmClient.fetch", return_value=[]
            ):
                assert plugin._get_genre(item) == lastgenre.GenresWithLabel(
                    ["hip hop", "Jazz"], "original fallback"
                )

    def test_normalize_before_ignorelist(self):
        """Aliases normalize BEFORE ignorelist filtering.

        If 'hip hop' is ignored but 'hip-hop' is fed in, the alias fires first
        so the result is empty (correctly ignored).
        """
        with self.configure_plugin({"aliases": {"hip hop": ["hip-hop"]}}):
            plugin = lastgenre.LastGenrePlugin()
            plugin.ignore_patterns = {
                "*": [re.compile("hip hop", re.IGNORECASE)]
            }

            result = plugin._resolve_genres(["hip-hop"])
        assert result == [], (
            "alias must normalize 'hip-hop' before ignorelist check drops it"
        )

    def test_disabled(self):
        """With aliases: false, no normalization is performed."""
        with self.configure_plugin({"aliases": False}):
            plugin = lastgenre.LastGenrePlugin()
            assert plugin.alias_patterns == []
            # normalize_genre with an empty list must return the genre unchanged.
            assert (
                normalize_genre(plugin._log, plugin.alias_patterns, "hip-hop")
                == "hip-hop"
            )

    @pytest.mark.parametrize(
        "input_genre, expected_genre",
        [
            ("dnb", "drum and bass"),
            ("drum n bass", "drum and bass"),
            ("r&b", "r&b"),
            ("rnb", "r&b"),
            ("rock & roll", "rock and roll"),
            ("rock'n'roll", "rock and roll"),
            ("kpop", "k-pop"),
            ("k -pop", "k-pop"),
            ("j rock", "j-rock"),
            ("post rock", "post-rock"),
            ("lofi", "lo-fi"),
            ("lo fi", "lo-fi"),
            ("p funk", "p-funk"),
            ("synth funk", "synth funk"),
            ("synth pop", "synth-pop"),
            ("synth-wave", "synthwave"),
            ("avantgarde", "avant-garde"),
            ("avant gard", "avant-garde"),
            ("nu-jazz", "nu jazz"),
            ("nu-metal", "nu metal"),
            ("nu-soul", "nu soul"),
            ("nu-disco", "nu disco"),
            ("nu - disco", "nu disco"),
            ("electronic music", "electronic"),
            ("world", "world music"),
            ("chill", "chill"),
            ("chill out", "chillout"),
            ("chill-out", "chillout"),
            ("dark wave", "dark wave"),
            ("dark-wave", "dark wave"),
            ("blues rock", "blues rock"),
            ("blues-rock", "blues rock"),
            ("folk-rock", "folk rock"),
            ("downbeat", "downtempo"),
            ("shoegazer", "shoegaze"),
            ("shoegazing", "shoegaze"),
            ("hip-hop", "hip hop"),
            ("doo wop", "doo wop"),
            ("doo-wop", "doo wop"),
            ("doowop", "doo wop"),
            ("spoken word", "spoken word"),
            ("instrumental jazz", "instrumental jazz"),
            ("trance", "trance"),
            ("ragga hip hop", "ragga hip hop"),
            ("ragga hip-hop", "ragga hip hop"),
            ("country rock", "country rock"),
            ("leftfield", "leftfield"),
            ("underground hip hop", "underground hip hop"),
            ("drill and bass", "drill and bass"),
            ("future jazz", "future jazz"),
            ("reggae pop", "reggae-pop"),
            ("reggae-pop", "reggae-pop"),
            ("reggaepop", "reggae-pop"),
            ("balearic", "balearic beat"),
            ("balearic beat", "balearic beat"),
            ("triphop", "trip hop"),
            ("punk", "punk rock"),
            ("alt", "alt"),
            ("alt rock", "alternative rock"),
            ("alternative", "alternative"),
            ("goth", "gothic rock"),
            ("goth rock", "gothic rock"),
            ("gothic rock", "gothic rock"),
            ("prog", "progressive rock"),
            ("prog rock", "progressive rock"),
            ("progressive rock", "progressive rock"),
            ("trad", "trad"),
            ("traditional", "traditional"),
            ("indie", "indie"),
            ("indie rock", "indie rock"),
            ("juke/footwork", "juke/footwork"),
            ("Funk / Soul", "funk / soul"),
            ("psy-trance", "psytrance"),
            ("psy rock", "psychedelic rock"),
            ("psych-pop", "psychedelic pop"),
            ("disney", "disney"),
            ("old-school death-metal", "old school death metal"),
            ("old-skool-hip-hop", "old school hip hop"),
            ("old school-jungle", "old school jungle"),
        ],
    )
    def test_default_alias_patterns(self, input_genre, expected_genre):
        """Verify that bundled aliases.yaml correctly handles common variants."""
        with self.configure_plugin({}):
            plugin = lastgenre.LastGenrePlugin()
            result = normalize_genre(
                plugin._log, plugin.alias_patterns, input_genre
            )
        assert result == expected_genre

    def test_client_normalizes_in_last_lookup(self):
        """LastFmClient._last_lookup applies alias normalization then ignorelist."""
        alias_patterns = [(re.compile(r"hip-hop", re.IGNORECASE), "hip hop")]
        ignore_patterns = {"*": [re.compile("hip hop", re.IGNORECASE)]}
        client = lastgenre.client.LastFmClient(
            Mock(), 0, ignore_patterns, alias_patterns
        )

        mock_lastfm_obj = Mock()
        mock_lastfm_obj.get_top_tags.return_value = []
        # Seed the cache directly to avoid a real network call.
        client.genre_cache["track.artist-title"] = ["hip-hop"]

        result = client._last_lookup("track", Mock(), "artist", "title")
        assert result == [], (
            "'hip-hop' must be normalized to 'hip hop' then filtered by ignorelist"
        )


class TestLastfmApiKey(PluginTestHelper):
    plugin = "lastgenre"

    def test_default_api_key(self):
        """Without a configured key the shared beets key is used."""
        with self.configure_plugin({}):
            plugin = lastgenre.LastGenrePlugin()
        assert plugin.client.network.api_key == plugins.LASTFM_KEY

    def test_configured_api_key(self):
        """A key set in the top-level lastfm section is used."""
        self.config["lastfm"]["api_key"] = "my-test-key"
        with self.configure_plugin({}):
            plugin = lastgenre.LastGenrePlugin()
        assert plugin.client.network.api_key == "my-test-key"

    @pytest.mark.parametrize(
        "kind, method_name, args",
        [
            ("track", "get_track", ("artist", "title")),
            ("album", "get_album", ("albumartist", "album")),
            ("artist", "get_artist", ("artist",)),
            ("album_artist", "get_artist", ("albumartist",)),
        ],
    )
    def test_fetch_uses_instance_network(self, kind, method_name, args):
        """fetch() dispatches to the matching method of the instance network."""
        client = lastgenre.client.LastFmClient(Mock(), 0, {}, [])
        client.network = Mock()
        client.fetch_genres = Mock(return_value=["rock"])
        obj = Mock(
            artist="artist",
            title="title",
            albumartist="albumartist",
            album="album",
        )

        assert client.fetch(kind, obj) == ["rock"]

        getattr(client.network, method_name).assert_called_once_with(*args)
