"""Tests for the 'lyrics' plugin."""

from __future__ import annotations

import os
import re
import sys
import textwrap
from functools import partial
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from beets.library import Item
from beets.test.helper import PluginMixin, PluginTestHelper
from beets.util.lyrics import Lyrics
from beetsplug import lyrics

from .lyrics_pages import lyrics_pages

if TYPE_CHECKING:
    from .lyrics_pages import LyricsPage

PHRASE_BY_TITLE = {
    "Lady Madonna": "friday night arrives without a suitcase",
    "Jazz'n'blues": "as i check my balance i kiss the screen",
    "Beets song": "via plugins, beets becomes a panacea",
}


@pytest.fixture(scope="module")
def helper(module_helper):
    """Reuse one module helper for explicit item and media-write checks.

    Helper-backed tests mutate known items and write an MP3 fixture, but they do
    not assert against the full library shared with other tests in this module.
    """
    return module_helper


class TestLyricsUtils:
    @pytest.mark.parametrize(
        "artist, title",
        [
            ("Various Artists", "Title"),
            ("Artist", ""),
            ("", "Title"),
            (" ", ""),
            ("", " "),
            ("", ""),
        ],
    )
    def test_search_empty(self, artist, title):
        actual_pairs = lyrics.search_pairs(Item(artist=artist, title=title))

        assert not list(actual_pairs)

    @pytest.mark.parametrize(
        "artist, artist_sort, expected_extra_artists",
        [
            ("Alice ft. Bob", "", ["Alice"]),
            ("Alice feat Bob", "", ["Alice"]),
            ("Alice feat. Bob", "", ["Alice"]),
            ("Alice feats Bob", "", []),
            ("Alice featuring Bob", "", ["Alice"]),
            ("Alice & Bob", "", ["Alice"]),
            ("Alice and Bob", "", ["Alice"]),
            ("Alice", "", []),
            ("Alice", "Alice", []),
            ("Alice", "alice", []),
            ("Alice", "alice ", []),
            ("Alice", "Alice A", ["Alice A"]),
            ("CHVRCHΞS", "CHVRCHES", ["CHVRCHES"]),
            ("横山克", "Masaru Yokoyama", ["Masaru Yokoyama"]),
        ],
    )
    def test_search_pairs_artists(
        self, artist, artist_sort, expected_extra_artists
    ):
        item = Item(artist=artist, artist_sort=artist_sort, title="song")

        actual_artists = [a for a, _ in lyrics.search_pairs(item)]

        # Make sure that the original artist name is still the first entry
        assert actual_artists == [artist, *expected_extra_artists]

    @pytest.mark.parametrize(
        "title, expected_extra_titles",
        [
            ("1/2", []),
            ("1 / 2", ["1", "2"]),
            ("Song (live)", ["Song"]),
            ("Song (live) (new)", ["Song"]),
            ("Song (live (new))", ["Song"]),
            ("Song ft. B", ["Song"]),
            ("Song featuring B", ["Song"]),
            ("Song and B", []),
            ("Song: B", ["Song"]),
        ],
    )
    def test_search_pairs_titles(self, title, expected_extra_titles):
        item = Item(title=title, artist="A")

        actual_titles = {
            t: None for _, tit in lyrics.search_pairs(item) for t in tit
        }

        assert list(actual_titles) == [title, *expected_extra_titles]

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("test", "test"),
            ("Mørdag", "mordag"),
            ("l'été c'est fait pour jouer", "l-ete-c-est-fait-pour-jouer"),
            ("\xe7afe au lait (boisson)", "cafe-au-lait-boisson"),
            ("Multiple  spaces -- and symbols! -- merged", "multiple-spaces-and-symbols-merged"),  # noqa: E501
            ("\u200bno-width-space", "no-width-space"),
            ("El\u002dp", "el-p"),
            ("\u200bblackbear", "blackbear"),
            ("\u200d", ""),
            ("\u2010", ""),
        ],
    )  # fmt: skip
    def test_slug(self, text, expected):
        assert lyrics.slug(text) == expected

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("If They’re Shooting at You", "If-They-re-Shooting-at-You"),
            ("‘Round Midnight", "-Round-Midnight"),
            ("Don't Stop", "Don-t-Stop"),
        ],
    )
    def test_musixmatch_encode(self, text, expected):
        assert lyrics.MusiXmatch.encode(text) == expected


class TestHtml:
    def test_scrape_strip_cruft(self):
        initial = """<!--lyrics below-->
                  &nbsp;one
                  <br class='myclass'>
                  two  !
                  <br><br \\>
                  <blink>four</blink>"""
        expected = "<!--lyrics below-->\none\ntwo !\n\n<blink>four</blink>"

        assert lyrics.Html.normalize_space(initial) == expected

    def test_scrape_merge_paragraphs(self):
        text = 'one</p><p class="myclass"></p><p>two</p><p>three'
        expected = "one\n\ntwo\n\nthree"

        assert lyrics.Html.merge_paragraphs(text) == expected


class TestSearchBackend:
    @pytest.fixture
    def backend(self, config, dist_thresh):
        config["lyrics"]["dist_thresh"] = dist_thresh
        plugin = lyrics.LyricsPlugin()
        return lyrics.SearchBackend(plugin.config, plugin._log)

    @pytest.mark.parametrize(
        "dist_thresh, target_artist, artist, should_match",
        [
            (0.11, "Target Artist", "Target Artist", True),
            (0.11, "Target Artist", "Target Artis", True),
            (0.11, "Target Artist", "Target Arti", False),
            (0.11, "Psychonaut", "Psychonaut (BEL)", True),
            (0.11, "beets song", "beats song", True),
            (0.10, "beets song", "beats song", False),
            (
                0.11,
                "Lucid Dreams (Forget Me)",
                "Lucid Dreams (Remix) ft. Lil Uzi Vert",
                False,
            ),
            (
                0.12,
                "Lucid Dreams (Forget Me)",
                "Lucid Dreams (Remix) ft. Lil Uzi Vert",
                True,
            ),
        ],
    )
    def test_check_match(self, backend, target_artist, artist, should_match):
        result = lyrics.SearchResult(artist, "", "")

        assert backend.check_match(target_artist, "", result) == should_match


@pytest.fixture(scope="module")
def lyrics_root_dir(pytestconfig: pytest.Config):
    return pytestconfig.rootpath / "test" / "rsrc" / "lyrics"


class LyricsPluginMixin(PluginMixin):
    plugin = "lyrics"

    @pytest.fixture
    def plugin_config(self):
        """Return lyrics configuration to test."""
        return {}

    @pytest.fixture
    def lyrics_plugin(self, backend_name, plugin_config):
        """Set configuration and returns the plugin's instance."""
        plugin_config["sources"] = [backend_name]
        self.config[self.plugin].set(plugin_config)

        return lyrics.LyricsPlugin()


class TestLyricsPlugin(LyricsPluginMixin):
    @pytest.fixture
    def backend_name(self):
        """Return lyrics configuration to test."""
        return "lrclib"

    @pytest.mark.parametrize(
        "request_kwargs, expected_log_match",
        [
            (
                {"status_code": HTTPStatus.BAD_GATEWAY},
                r"LRCLib: Request error: 502",
            ),
            ({"text": "invalid"}, r"LRCLib: Could not decode.*JSON"),
        ],
    )
    def test_error_handling(
        self,
        requests_mock,
        lyrics_plugin,
        caplog,
        request_kwargs,
        expected_log_match,
    ):
        """Errors are logged with the backend name."""
        requests_mock.get(
            lyrics_plugin.backends[0].search_url, **request_kwargs
        )

        assert lyrics_plugin.get_lyrics("", "", "", 0.0) is None
        assert caplog.messages
        last_log = caplog.messages[-1]
        assert last_log
        assert re.search(expected_log_match, last_log, re.I)

    @pytest.mark.parametrize(
        "plugin_config, old_lyrics, found, expected",
        [
            pytest.param({}, "old", "new", "old", id="no_force_keeps_old"),
            pytest.param(
                {"force": True},
                "old",
                "new",
                "new",
                id="force_overwrites_with_new",
            ),
            pytest.param(
                {"force": True, "local": True},
                "old",
                "new",
                "old",
                id="force_local_keeps_old",
            ),
            pytest.param(
                {"force": True, "fallback": None},
                "old",
                None,
                "old",
                id="force_fallback_none_keeps_old",
            ),
            pytest.param(
                {"force": True, "fallback": ""},
                "old",
                None,
                "",
                id="force_fallback_empty_uses_empty",
            ),
            pytest.param(
                {"force": True, "fallback": "default"},
                "old",
                None,
                "default",
                id="force_fallback_default_uses_default",
            ),
            pytest.param(
                {"force": True, "synced": True},
                "[00:00.00] old synced",
                "new plain",
                "[00:00.00] old synced",
                id="keep-existing-synced-lyrics",
            ),
            pytest.param(
                {"force": True, "synced": True},
                "[00:00.00] old synced",
                "[00:00.00] new synced",
                "[00:00.00] new synced",
                id="replace-with-new-synced-lyrics",
            ),
            pytest.param(
                {"force": True, "synced": False},
                "[00:00.00] old synced",
                "new plain",
                "new plain",
                id="replace-with-unsynced-lyrics-when-disabled",
            ),
            pytest.param(
                {"force": True, "keep_synced": True},
                "[00:00.00] old synced",
                "new",
                "[00:00.00] old synced",
                id="keep_synced_keeps_old_synced",
            ),
        ],
    )
    def test_overwrite_config(
        self, monkeypatch, helper, lyrics_plugin, old_lyrics, found, expected
    ):
        monkeypatch.setattr(
            lyrics_plugin,
            "find_lyrics",
            lambda _: Lyrics(found) if found is not None else None,
        )
        item = helper.create_item(id=1, lyrics=old_lyrics)

        lyrics_plugin.add_item_lyrics(item, False)

        assert item.lyrics == expected

    def test_set_additional_lyrics_info(
        self, monkeypatch, helper, lyrics_plugin, is_importable
    ):
        lyrics = Lyrics(
            "sing in the rain every hour of the day",
            "lrclib",
            url="https://lrclib.net/api/1",
        )
        monkeypatch.setattr(lyrics_plugin, "find_lyrics", lambda _: lyrics)
        item = helper.add_item(
            id=1, lyrics="", lyrics_translation_language="EN"
        )

        lyrics_plugin.add_item_lyrics(item, False)

        item = helper.lib.get_item(item.id)

        assert item.lyrics_url == lyrics.url
        assert item.lyrics_instrumental == "0"
        assert item.lyrics_backend == lyrics.backend
        if is_importable("langdetect"):
            assert item.lyrics_language == "EN"
        else:
            with pytest.raises(AttributeError):
                item.lyrics_language
        # make sure translation language is cleared
        with pytest.raises(AttributeError):
            item.lyrics_translation_language

    def test_store_instrumental_lyrics_info(
        self, monkeypatch, helper, lyrics_plugin
    ):
        lyrics = Lyrics(
            "[Instrumental]", "lrclib", url="https://lrclib.net/api/1"
        )
        monkeypatch.setattr(lyrics_plugin, "find_lyrics", lambda _: lyrics)
        item = helper.add_item(id=1, lyrics="")

        lyrics_plugin.add_item_lyrics(item, False)

        item = helper.lib.get_item(item.id)

        assert item.lyrics == ""
        assert item.lyrics_instrumental == "1"
        assert item.lyrics_backend == lyrics.backend
        assert item.lyrics_url == lyrics.url

    def test_imported_skips_auto_ignored_items(
        self, lyrics_plugin, monkeypatch
    ):
        lyrics_plugin.config["auto_ignore"].set("album:Greatest Hits")
        items = [
            Item(title="Old Song", album="Greatest Hits", genre="Rock"),
            Item(title="Come Together", album="Abbey Road", genre="Rock"),
        ]

        calls = []
        monkeypatch.setattr(
            lyrics_plugin,
            "fetch_item_lyrics",
            lambda current_item, write: calls.append(
                (current_item.title, write)
            ),
        )

        task = SimpleNamespace(imported_items=lambda: items)
        lyrics_plugin.imported(None, task)

        assert calls == [("Come Together", False)]


class LyricsBackendTest(LyricsPluginMixin):
    @pytest.fixture
    def backend(self, lyrics_plugin):
        """Return a lyrics backend instance."""
        return lyrics_plugin.backends[0]

    @pytest.fixture
    def lyrics_html(self, lyrics_root_dir, file_name):
        return (lyrics_root_dir / f"{file_name}.txt").read_text(
            encoding="utf-8"
        )


@pytest.mark.on_lyrics_update
class TestLyricsSources(LyricsBackendTest):
    @pytest.fixture(scope="class")
    @classmethod
    def plugin_config(cls):
        return {"google_API_key": "test", "synced": True}

    @pytest.fixture(
        params=[pytest.param(lp, marks=lp.marks) for lp in lyrics_pages],
        ids=str,
    )
    def lyrics_page(self, request):
        return request.param

    @pytest.fixture
    def backend_name(self, lyrics_page):
        return lyrics_page.backend

    @pytest.fixture(autouse=True)
    def _patch_google_search(self, requests_mock, lyrics_page):
        """Mock the Google Search API to return the lyrics page under test."""
        requests_mock.real_http = True

        data = {
            "items": [
                {
                    "title": lyrics_page.url_title,
                    "link": lyrics_page.url,
                    "displayLink": lyrics_page.root_url,
                }
            ]
        }
        requests_mock.get(lyrics.Google.SEARCH_URL, json=data)

    @pytest.fixture(autouse=True)
    def _set_lrcmux_sources(self, lyrics_plugin, backend_name):
        if backend_name == "lrcmux":
            lyrics_plugin.config["lrcmux"]["sources"] = ["ytmusic"]

    def test_backend_source(
        self, monkeypatch, lyrics_plugin, lyrics_page: LyricsPage
    ):
        """Test parsed lyrics from each of the configured lyrics pages."""
        monkeypatch.setattr(
            "beetsplug.lyrics.TimeoutAndRetrySession.setup_adapter",
            lambda _: None,
        )
        expected_lyrics = Lyrics(
            lyrics_page.lyrics,
            lyrics_page.backend,
            url=lyrics_page.url,
            language=lyrics_page.language,
        )

        actual_lyrics = lyrics_plugin.find_lyrics(
            Item(
                artist=lyrics_page.artist,
                title=lyrics_page.track_title,
                album="",
                length=186.0,
            )
        )
        assert actual_lyrics
        assert actual_lyrics.text == expected_lyrics.text
        assert actual_lyrics == expected_lyrics


class TestGoogleLyrics(LyricsBackendTest):
    """Test scraping heuristics on a fake html page."""

    @pytest.fixture(scope="class")
    @classmethod
    def backend_name(cls):
        return "google"

    @pytest.fixture
    def plugin_config(self):
        return {"google_API_key": "test"}

    @pytest.fixture(scope="class")
    @classmethod
    def file_name(cls):
        return "examplecom/beetssong"

    @pytest.fixture
    def search_item(self, url_title, url):
        return {"title": url_title, "link": url}

    @pytest.mark.parametrize("plugin_config", [{}])
    def test_disabled_without_api_key(self, lyrics_plugin):
        assert not lyrics_plugin.backends

    @pytest.mark.parametrize("status_code", [400, 403])
    def test_search_refused_by_google(
        self, backend, requests_mock, caplog, status_code
    ):
        """Show a clear message when Google refuses the search request.

        See #6761: the Custom Search JSON API is closed to new customers.
        """
        requests_mock.get(lyrics.Google.SEARCH_URL, status_code=status_code)

        assert list(backend.search("Artist", "Title")) == []
        assert "Custom Search JSON API is closed to new customers" in (
            caplog.text
        )

    def test_mocked_source_ok(self, backend, lyrics_html):
        """Test that lyrics of the mocked page are correctly scraped"""
        result = backend.scrape(lyrics_html).lower()

        assert result
        assert PHRASE_BY_TITLE["Beets song"] in result

    @pytest.mark.parametrize(
        "url_title, expected_artist, expected_title",
        [
            ("Artist - beets song Lyrics", "Artist", "beets song"),
            ("www.azlyrics.com | Beats song by Artist", "Artist", "Beats song"),
            ("lyric.com | seets bong lyrics by Artist", "Artist", "seets bong"),
            ("foo", "", "foo"),
            ("Artist - Beets Song lyrics | AZLyrics", "Artist", "Beets Song"),
            ("Letra de Artist - Beets Song", "Artist", "Beets Song"),
            ("Letra de Artist - Beets ...", "Artist", "Beets"),
            ("Artist Beets Song", "Artist", "Beets Song"),
            ("BeetsSong - Artist", "Artist", "BeetsSong"),
            ("Artist - BeetsSong", "Artist", "BeetsSong"),
            ("Beets Song", "", "Beets Song"),
            ("Beets Song Artist", "Artist", "Beets Song"),
            (
                "BeetsSong (feat. Other & Another) - Artist",
                "Artist",
                "BeetsSong (feat. Other & Another)",
            ),
            (
                (
                    "Beets song lyrics by Artist - original song full text. "
                    "Official Beets song lyrics, 2024 version | LyricsMode.com"
                ),
                "Artist",
                "Beets song",
            ),
        ],
    )
    @pytest.mark.parametrize("url", ["http://doesntmatter.com"])
    def test_make_search_result(
        self, backend, search_item, expected_artist, expected_title
    ):
        result = backend.make_search_result("Artist", "Beets song", search_item)

        assert result.artist == expected_artist
        assert result.title == expected_title


class TestGeniusLyrics(LyricsBackendTest):
    @pytest.fixture(scope="class")
    @classmethod
    def backend_name(cls):
        return "genius"

    @pytest.mark.parametrize(
        "file_name, expected_line_count",
        [
            ("geniuscom/2pacalleyezonmelyrics", 131),
            ("geniuscom/Ttngchinchillalyrics", 29),
            ("geniuscom/sample", 0),  # see https://github.com/beetbox/beets/issues/3535
        ],
    )  # fmt: skip
    def test_scrape(self, backend, lyrics_html, expected_line_count):
        result = backend.scrape(lyrics_html) or ""

        assert len(result.splitlines()) == expected_line_count


class TestTekstowoLyrics(LyricsBackendTest):
    @pytest.fixture(scope="class")
    @classmethod
    def backend_name(cls):
        return "tekstowo"

    @pytest.mark.parametrize(
        "file_name, expecting_lyrics",
        [
            ("tekstowopl/piosenka24kgoldncityofangels1", True),
            (
                "tekstowopl/piosenkabeethovenbeethovenpianosonata17tempestthe3rdmovement",
                False,
            ),
        ],
    )
    def test_scrape(self, backend, lyrics_html, expecting_lyrics):
        assert bool(backend.scrape(lyrics_html)) == expecting_lyrics


LYRICS_DURATION = 950


def lyrics_match(**overrides):
    return {
        "id": 1,
        "instrumental": False,
        "duration": LYRICS_DURATION,
        "syncedLyrics": "[00:00.00] synced",
        "plainLyrics": "plain",
        **overrides,
    }


class TestLRCLibLyrics(LyricsBackendTest):
    ITEM_DURATION = 999
    SYNCED = "[00:00.00] synced"

    @pytest.fixture(scope="class")
    @classmethod
    def backend_name(cls):
        return "lrclib"

    @pytest.fixture
    def fetch_lyrics(self, backend, requests_mock, response_data):
        requests_mock.get(backend.get_url, status_code=HTTPStatus.NOT_FOUND)
        requests_mock.get(backend.search_url, json=response_data)

        return partial(backend.fetch, "la", "la", "la", self.ITEM_DURATION)

    @pytest.mark.parametrize(
        "plugin_config",
        [
            pytest.param(
                {"lrclib": {"url": "http://localhost:3000/api"}}, id="localhost"
            ),
            pytest.param(
                {"lrclib": {"url": "http://localhost:3000/api/"}},
                id="with-slash",
            ),
        ],
    )
    def test_custom_url(self, backend):
        assert backend.get_url == "http://localhost:3000/api/get"
        assert backend.search_url == "http://localhost:3000/api/search"

    @pytest.mark.parametrize("response_data", [[lyrics_match()]])
    @pytest.mark.parametrize(
        "plugin_config, expected_lyrics",
        [
            pytest.param({"synced": True}, SYNCED, id="pick-synced"),
            pytest.param({"synced": False}, "plain", id="pick-plain"),
        ],
    )
    def test_synced_config_option(
        self, backend_name, fetch_lyrics, expected_lyrics
    ):
        lyrics = fetch_lyrics()

        assert lyrics
        assert lyrics.text == expected_lyrics
        assert lyrics.backend == backend_name

    @pytest.mark.parametrize(
        "response_data", [[lyrics_match(plainLyrics=None)]]
    )
    @pytest.mark.parametrize("plugin_config", [{"synced": False}])
    def test_null_plain_lyrics_falls_back_to_synced(self, fetch_lyrics):
        """Use synced lyrics when 'plainLyrics' is null.

        LRCLib may return a null 'plainLyrics' while still providing synced
        lyrics, so preferring plain text must not discard the data we have.
        The timestamps are dropped, since this is standing in for plain text.
        """
        lyrics = fetch_lyrics()

        assert lyrics
        assert lyrics.text == "synced"

    @pytest.mark.parametrize(
        "response_data, expected_lyrics",
        [
            pytest.param([], None, id="handle non-matching lyrics"),
            pytest.param([lyrics_match()], SYNCED, id="synced when available"),
            pytest.param(
                [
                    lyrics_match(
                        syncedLyrics="[00:01.234] 3-decimal synced lyrics"
                    )
                ],
                "[00:01.234] 3-decimal synced lyrics",
                id="synced with 3-decimal millisecond timestamp",
            ),
            pytest.param(
                [lyrics_match(syncedLyrics=f"{SYNCED}\r\n\r\n")],
                f"{SYNCED}\n",
                id="synced with trailing blank line",
            ),
            pytest.param(
                [lyrics_match(duration=1)], None, id="none: duration too short"
            ),
            pytest.param(
                [lyrics_match(instrumental=True)], "", id="instrumental track"
            ),
            pytest.param(
                [lyrics_match(syncedLyrics=None)],
                "plain",
                id="plain by default",
            ),
            pytest.param(
                [lyrics_match(plainLyrics=None, syncedLyrics=None)],
                None,
                id="none: no lyrics text despite instrumental being False",
            ),
            pytest.param(
                [
                    lyrics_match(
                        duration=ITEM_DURATION,
                        syncedLyrics=None,
                        plainLyrics="plain with closer duration",
                    ),
                    lyrics_match(syncedLyrics=SYNCED, plainLyrics="plain 2"),
                ],
                SYNCED,
                id="prefer synced lyrics even if plain duration is closer",
            ),
            pytest.param(
                [
                    lyrics_match(
                        duration=ITEM_DURATION,
                        syncedLyrics=None,
                        plainLyrics="valid plain",
                    ),
                    lyrics_match(
                        duration=1, syncedLyrics="synced with invalid duration"
                    ),
                ],
                "valid plain",
                id="ignore synced with invalid duration",
            ),
            pytest.param(
                [
                    lyrics_match(
                        duration=59, syncedLyrics="[01:00.00] invalid synced"
                    )
                ],
                None,
                id="ignore synced with a timestamp longer than duration",
            ),
            pytest.param(
                [lyrics_match(syncedLyrics=None), lyrics_match()],
                SYNCED,
                id="prefer match with synced lyrics",
            ),
        ],
    )
    @pytest.mark.parametrize("plugin_config", [{"synced": True}])
    def test_fetch_lyrics(self, fetch_lyrics, expected_lyrics):
        lyrics = fetch_lyrics()
        if expected_lyrics is None:
            assert not lyrics
        else:
            assert lyrics
            assert lyrics.text == expected_lyrics


class TestLRCMuxLyrics(LyricsBackendTest):
    SYNCED = "[00:00.00] synced"
    PLAIN = "plain"

    @pytest.fixture(scope="class")
    @classmethod
    def backend_name(cls):
        return "lrcmux"

    @pytest.mark.parametrize(
        "plugin_config, mocked_text, expected_format, expected_level",
        [
            pytest.param({"synced": True}, SYNCED, "lrc", "line", id="synced"),
            pytest.param({"synced": False}, PLAIN, "txt", "none", id="plain"),
            pytest.param(
                {"synced": True, "lrcmux": {"sources": ["ytmusic"]}},
                SYNCED,
                "lrc",
                "line",
                id="synced-sources",
            ),
        ],
    )
    def test_fetch_lyrics(
        self,
        backend,
        requests_mock,
        mocked_text,
        expected_format,
        expected_level,
        plugin_config,
    ):
        requests_mock.get(backend.url, text=mocked_text)
        result = backend.fetch("la", "la", "la", 0)
        assert result
        assert result.text == mocked_text
        assert result.backend == "lrcmux"
        assert f"format={expected_format}" in result.url
        assert f"level={expected_level}" in result.url
        if sources := (plugin_config.get("lrcmux") or {}).get("sources"):
            assert f"sources={','.join(sources)}" in result.url

    @pytest.mark.parametrize("plugin_config", [{}])
    def test_not_found(self, backend, requests_mock):
        requests_mock.get(backend.url, status_code=HTTPStatus.NOT_FOUND)
        assert backend.fetch("la", "la", "", 0) is None

    @pytest.mark.parametrize("plugin_config", [{}])
    def test_empty_response(self, backend, requests_mock):
        requests_mock.get(backend.url, text="")
        assert backend.fetch("la", "la", "", 0) is None


@pytest.mark.requires_import("langdetect")
class TestTranslation:
    @pytest.fixture(autouse=True)
    def _patch_bing(self, requests_mock):
        def callback(request, _):
            if b"Refrain" in request.body:
                translations = (
                    ""
                    " | [Refrain : Doja Cat]"
                    " | Difficile pour moi de te laisser partir (Te laisser partir, te laisser partir)"  # noqa: E501
                    " | Mon corps ne me laissait pas le cacher (Cachez-le)"
                    " | [Chorus]"
                    " | Quoi qu’il arrive, je ne plierais pas (Ne plierait pas, ne plierais pas)"  # noqa: E501
                    " | Chevauchant à travers le tonnerre, la foudre"
                )
            elif b"00:00.00" in request.body:
                translations = (
                    ""
                    " | [00:00.00] Quelques paroles synchronisées"
                    " | [00:01.00] Quelques paroles plus synchronisées"
                )
            else:
                translations = (
                    ""
                    " | Quelques paroles synchronisées"
                    " | Quelques paroles plus synchronisées"
                )

            return [
                {
                    "detectedLanguage": {"language": "en", "score": 1.0},
                    "translations": [{"text": translations, "to": "fr"}],
                }
            ]

        requests_mock.post(lyrics.Translator.TRANSLATE_URL, json=callback)

    @pytest.mark.parametrize(
        "new_lyrics, old_lyrics, expected",
        [
            pytest.param(
                """
                [Refrain: Doja Cat]
                Hard for me to let you go (Let you go, let you go)
                My body wouldn't let me hide it (Hide it)
                [Chorus]
                No matter what, I wouldn't fold (Wouldn't fold, wouldn't fold)
                Ridin' through the thunder, lightnin'""",
                Lyrics(""),
                """
                [Refrain: Doja Cat] / [Refrain : Doja Cat]
                Hard for me to let you go (Let you go, let you go) / Difficile pour moi de te laisser partir (Te laisser partir, te laisser partir)
                My body wouldn't let me hide it (Hide it) / Mon corps ne me laissait pas le cacher (Cachez-le)
                [Chorus]
                No matter what, I wouldn't fold (Wouldn't fold, wouldn't fold) / Quoi qu’il arrive, je ne plierais pas (Ne plierait pas, ne plierais pas)
                Ridin' through the thunder, lightnin' / Chevauchant à travers le tonnerre, la foudre""",  # noqa: E501
                id="plain",
            ),
            pytest.param(
                """
                [00:00.00] Some synced lyrics
                [00:00.50]
                [00:01.00] Some more synced lyrics
                """,
                Lyrics(""),
                """
                [00:00.00] Some synced lyrics / Quelques paroles synchronisées
                [00:00.50]
                [00:01.00] Some more synced lyrics / Quelques paroles plus synchronisées""",  # noqa: E501
                id="synced",
            ),
            pytest.param(
                "Quelques paroles",
                Lyrics(""),
                "Quelques paroles",
                id="already in the target language",
            ),
            pytest.param(
                "Some lyrics",
                Lyrics(
                    "Some lyrics / Some translation",
                    language="EN",
                    translation_language="FR",
                ),
                "Some lyrics / Some translation",
                id="already translated",
            ),
        ],
    )
    def test_translate(self, new_lyrics, old_lyrics, expected):
        plugin = lyrics.LyricsPlugin()
        bing = lyrics.Translator(plugin._log, "123", "FR", ["EN"])

        assert bing.translate(
            Lyrics(textwrap.dedent(new_lyrics)), old_lyrics
        ).full_text == textwrap.dedent(expected)


class TestRestFiles:
    @pytest.fixture
    def rest_dir(self, tmp_path):
        return tmp_path

    @pytest.fixture
    def rest_files(self, rest_dir):
        return lyrics.RestFiles(rest_dir)

    def test_write(self, rest_dir: Path, rest_files):
        items = [
            Item(albumartist=aa, album=a, title=t, lyrics=lyr)
            for aa, a, t, lyr in [
                ("Artist One", "Album One", "Song One", "Lyrics One"),
                ("Artist One", "Album One", "Song Two", "Lyrics Two"),
                ("Artist Two", "Album Two", "Song Three", "Lyrics Three"),
            ]
        ]

        rest_files.write(items)

        assert (rest_dir / "index.rst").exists()
        assert (rest_dir / "conf.py").exists()

        artist_one_file = rest_dir / "artists" / "artist-one.rst"
        artist_two_file = rest_dir / "artists" / "artist-two.rst"
        assert artist_one_file.exists()
        assert artist_two_file.exists()

        c = artist_one_file.read_text()
        assert (
            c.index("Artist One")
            < c.index("Album One")
            < c.index("Song One")
            < c.index("Lyrics One")
            < c.index("Song Two")
            < c.index("Lyrics Two")
        )

        c = artist_two_file.read_text()
        assert (
            c.index("Artist Two")
            < c.index("Album Two")
            < c.index("Song Three")
            < c.index("Lyrics Three")
        )


class TestLyricsRestDirectory(PluginTestHelper):
    plugin = "lyrics"

    @pytest.mark.parametrize(
        "config_path, arg_path, output_path",
        [
            pytest.param(
                "test/config", "test/cmd", "test/cmd", id="config and cmd arg"
            ),
            pytest.param("test/config", None, "test/config", id="config only"),
            pytest.param(None, "test/cmd", "test/cmd", id="cmd arg only"),
            pytest.param(
                "~/test/config", None, "~/test/config", id="user home path"
            ),
        ],
    )
    def test_rest_config(self, monkeypatch, config_path, arg_path, output_path):
        test_capture = {}

        class MockRestFiles:
            def __init__(self, directory):
                test_capture["directory"] = directory

            def write(self, items):
                test_capture["items"] = items

        monkeypatch.setattr(lyrics, "RestFiles", MockRestFiles)
        self.add_item(lyrics="hello")

        cmd_args = [] if arg_path is None else ["-r", arg_path]
        with self.configure_plugin({"rest_directory": config_path}):
            self.run_command("lyrics", *cmd_args)

        assert test_capture.get("directory") == Path(output_path).expanduser()


class TestLyricsKeepSyncedCommand(PluginTestHelper):
    plugin = "lyrics"

    @pytest.mark.parametrize(
        "config_keep_synced, cmd_args, expected_keep_synced",
        [
            pytest.param(False, (), False, id="disabled-by-default"),
            pytest.param(True, (), True, id="enabled-by-config"),
            pytest.param(False, ("--keep-synced",), True, id="cli-enables"),
            pytest.param(
                True, ("--no-keep-synced",), False, id="cli-disables-config"
            ),
        ],
    )
    def test_keep_synced_cli_option(
        self, monkeypatch, config_keep_synced, cmd_args, expected_keep_synced
    ):
        self.config["lyrics"]["keep_synced"] = config_keep_synced
        self.add_item(lyrics="[00:00.00] old synced")
        observed_keep_synced = []

        def capture_keep_synced(plugin, *_):
            observed_keep_synced.append(plugin.config["keep_synced"].get(bool))

        monkeypatch.setattr(
            lyrics.LyricsPlugin, "add_item_lyrics", capture_keep_synced
        )

        self.run_command("lyrics", *cmd_args)

        assert observed_keep_synced.pop(0) is expected_keep_synced


class TestLyricsSyltProperty:
    """Unit tests for the Lyrics.sylt timestamp-to-millisecond converter."""

    @pytest.mark.parametrize(
        "lrc_text, expected_sylt",
        [
            pytest.param(
                "[00:01.00] line one\n[00:02.50] line two",
                [("line one", 1000), ("line two", 2500)],
                id="basic-lrc-to-ms",
            ),
            pytest.param(
                "[01:30.50] one and a half minutes",
                [("one and a half minutes", 90500)],
                id="over-one-minute",
            ),
            pytest.param(
                "[100:00.00] past ninety-nine minutes",
                [("past ninety-nine minutes", 6_000_000)],
                id="over-hundred-minutes",
            ),
            pytest.param(
                "plain lyrics without timestamps",
                [],
                id="plain-lyrics-have-no-sylt",
            ),
            pytest.param(
                "[00:00.00] timed\nuntimed line\n[00:05.00] timed again",
                [("timed", 0), ("timed again", 5000)],
                id="untimed-lines-omitted",
            ),
            pytest.param(
                "[00:00.00] \n[00:01.00] second",
                [("", 0), ("second", 1000)],
                id="empty-text-line-included",
            ),
        ],
    )
    def test_sylt(self, lrc_text, expected_sylt):
        assert Lyrics(lrc_text).sylt == expected_sylt


class TestSyncedLyricsWrite(LyricsPluginMixin):
    """Tests that add_item_lyrics passes the correct synced_lyrics tag."""

    SYNCED_LRC = "[00:01.00] hello\n[00:02.00] world"

    @pytest.fixture
    def backend_name(self):
        return "lrclib"

    def test_sylt_data_passed_for_synced_lyrics(
        self, monkeypatch, helper, lyrics_plugin
    ):
        monkeypatch.setattr(
            lyrics_plugin, "find_lyrics", lambda _: Lyrics(self.SYNCED_LRC)
        )
        item = helper.create_item(id=1, lyrics="")
        calls = []
        monkeypatch.setattr(
            type(item), "try_write", lambda self, **kw: calls.append(kw) or True
        )

        lyrics_plugin.add_item_lyrics(item, write=True)

        assert calls == [
            {"tags": {"synced_lyrics": [("hello", 1000), ("world", 2000)]}}
        ]

    def test_lrc_text_kept_in_db_for_synced(
        self, monkeypatch, helper, lyrics_plugin
    ):
        """LRC text is stored in the DB so keep_synced detection still works."""
        monkeypatch.setattr(
            lyrics_plugin, "find_lyrics", lambda _: Lyrics(self.SYNCED_LRC)
        )
        item = helper.create_item(id=1, lyrics="")
        monkeypatch.setattr(type(item), "try_write", lambda self, **kw: True)

        lyrics_plugin.add_item_lyrics(item, write=True)

        assert item.lyrics == self.SYNCED_LRC

    def test_sylt_cleared_for_plain_lyrics(
        self, monkeypatch, helper, lyrics_plugin
    ):
        monkeypatch.setattr(
            lyrics_plugin, "find_lyrics", lambda _: Lyrics("plain lyrics")
        )
        item = helper.create_item(id=1, lyrics="")
        calls = []
        monkeypatch.setattr(
            type(item), "try_write", lambda self, **kw: calls.append(kw) or True
        )

        lyrics_plugin.add_item_lyrics(item, write=True)

        assert calls == [{"tags": {"synced_lyrics": None}}]

    def test_sylt_and_uslt_written_to_mp3(
        self, monkeypatch, helper, lyrics_plugin
    ):
        """Integration: SYLT + plain USLT are written to a real MP3 file."""
        import mutagen

        monkeypatch.setattr(
            lyrics_plugin, "find_lyrics", lambda _: Lyrics(self.SYNCED_LRC)
        )
        item = helper.add_item_fixture(format="MP3", lyrics="")

        lyrics_plugin.add_item_lyrics(item, write=True)

        f = mutagen.File(item.path)
        assert f.tags.getall("SYLT"), "SYLT frame should be present"
        assert f.tags["SYLT::XXX"].text == [("hello", 1000), ("world", 2000)]
        assert f.tags.getall("USLT"), "USLT frame should be present"
        # USLT retains the full LRC text (with timestamps) so players that
        # parse LRC in USLT, and non-ID3 formats, continue to work.
        assert f.tags["USLT::XXX"].text == self.SYNCED_LRC


NOT_POSIX_OR_ROOT = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="requires a POSIX filesystem and an unprivileged user",
)


class TestLyricsFiles(LyricsPluginMixin):
    """Tests for writing lyrics to files next to the tracks."""

    SYNCED = "[00:01.00] synced\n[00:02.00] lyrics"
    PLAIN = "plain lyrics"

    @pytest.fixture
    def backend_name(self):
        """Return the lyrics backend to configure."""
        return "lrclib"

    @staticmethod
    def add_track(helper, path: Path, **values) -> Item:
        """Add an item together with the audio file it points at."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return helper.add_item(path=str(path), **values)

    def test_disabled_by_default(
        self, monkeypatch, helper, lyrics_plugin, tmp_path
    ):
        """A plain run leaves the music directory untouched."""
        monkeypatch.setattr(
            lyrics_plugin, "find_lyrics", lambda _: Lyrics(self.SYNCED)
        )
        item = helper.add_item(path=str(tmp_path / "song.mp3"), lyrics="")

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert item.lyrics == self.SYNCED
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("plugin_config", [{"write_files": True}])
    @pytest.mark.parametrize(
        "lyrics_text, extension",
        [
            pytest.param(PLAIN, ".txt", id="plain"),
            pytest.param(SYNCED, ".lrc", id="synced"),
            pytest.param(
                "[100:00.00] a very long track", ".lrc", id="synced-long-track"
            ),
        ],
    )
    def test_fetched_lyrics_are_written_to_a_file(
        self,
        monkeypatch,
        helper,
        lyrics_plugin,
        lyrics_text,
        extension,
        tmp_path,
    ):
        monkeypatch.setattr(
            lyrics_plugin, "find_lyrics", lambda _: Lyrics(lyrics_text)
        )
        item = self.add_track(helper, tmp_path / "song.mp3", lyrics="")

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert (tmp_path / f"song{extension}").read_text(
            encoding="utf-8"
        ) == lyrics_text + "\n"

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_local_mode_writes_stored_lyrics(
        self, helper, lyrics_plugin, requests_mock, tmp_path
    ):
        """Lyrics which are already stored need no network request."""
        item = self.add_track(helper, tmp_path / "song.mp3", lyrics=self.SYNCED)

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert not requests_mock.request_history
        assert (tmp_path / "song.lrc").read_text(
            encoding="utf-8"
        ) == self.SYNCED + "\n"

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_filename_follows_the_audio_file(
        self, helper, lyrics_plugin, tmp_path
    ):
        """Players look for a file named like the track, so keep the stem."""
        name = "01. Ünïcode – Song.flac"
        item = self.add_track(helper, tmp_path / name, lyrics=self.SYNCED)

        lyrics_plugin.add_item_lyrics(item, write=True)

        assert (tmp_path / "01. Ünïcode – Song.lrc").exists()

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_lyrics_without_text_write_no_file(
        self, helper, lyrics_plugin, tmp_path
    ):
        """Neither an empty nor an instrumental match creates a file."""
        item = helper.add_item(
            path=str(tmp_path / "song.mp3"), lyrics="", lyrics_instrumental=True
        )

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_embedded_instrumental_marker_writes_no_file(
        self, helper, lyrics_plugin
    ):
        """An embedded marker alone is no lyrics, so it gets no text file."""
        item = helper.add_item_fixture(format="MP3", lyrics=self.PLAIN)
        assert item.try_write(tags={"lyrics": "[Instrumental]"})
        item.lyrics = ""
        item.store()

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert not item.filepath.with_suffix(".txt").exists()
        assert not item.filepath.with_suffix(".lrc").exists()

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_unchanged_file_keeps_its_modification_time(
        self, helper, lyrics_plugin, tmp_path
    ):
        """Rewriting identical files would make players rescan the library."""
        item = self.add_track(helper, tmp_path / "song.mp3", lyrics=self.PLAIN)
        file = tmp_path / "song.txt"
        file.write_text(self.PLAIN + "\n", encoding="utf-8", newline="\n")
        modified = 1_600_000_000
        os.utime(file, (modified, modified))

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert file.stat().st_mtime == modified

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_lyrics_with_crlf_are_written_as_lf_and_then_unchanged(
        self, helper, lyrics_plugin, tmp_path
    ):
        """Storing CRLF would rewrite identical bytes and make players rescan."""
        text = "line one\r\nline two"
        item = self.add_track(helper, tmp_path / "song.mp3", lyrics=text)

        lyrics_plugin.add_item_lyrics(item, write=False)

        file = tmp_path / "song.txt"
        assert file.read_bytes() == b"line one\nline two\n"
        modified = 1_600_000_000
        os.utime(file, (modified, modified))

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert file.stat().st_mtime == modified

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_outdated_file_is_replaced(self, helper, lyrics_plugin, tmp_path):
        item = self.add_track(helper, tmp_path / "song.mp3", lyrics=self.PLAIN)
        file = tmp_path / "song.txt"
        file.write_text("outdated\n", encoding="utf-8")

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert file.read_text(encoding="utf-8") == self.PLAIN + "\n"

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_carriage_returns_are_written_as_line_feeds(
        self, helper, lyrics_plugin, tmp_path
    ):
        """A lone ``\r`` reads back as a line feed, so it is written as one."""
        item = self.add_track(
            helper, tmp_path / "song.mp3", lyrics="first\rsecond\r\nthird"
        )

        lyrics_plugin.add_item_lyrics(item, write=False)

        file = tmp_path / "song.txt"
        assert file.read_bytes() == b"first\nsecond\nthird\n"
        os.utime(file, (1, 1))
        lyrics_plugin.add_item_lyrics(item, write=False)
        assert file.stat().st_mtime == 1.0, "the file was rewritten"

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    @NOT_POSIX_OR_ROOT
    def test_unwritable_target_is_not_fatal(
        self, helper, lyrics_plugin, tmp_path, caplog
    ):
        readonly = tmp_path / "readonly"
        readonly.mkdir()
        item = self.add_track(helper, readonly / "song.mp3", lyrics=self.PLAIN)
        os.chmod(readonly, 0o500)

        try:
            lyrics_plugin.add_item_lyrics(item, write=False)
        finally:
            os.chmod(readonly, 0o700)

        assert not (readonly / "song.txt").exists()
        assert "Could not write lyrics file" in caplog.text

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    @pytest.mark.parametrize("existing_sidecar", [False, True])
    @pytest.mark.parametrize("stored_in_db", [False, True])
    @pytest.mark.parametrize(
        "text", [SYNCED, "[00:01.123] synced\n[00:02.005] lyrics"]
    )
    def test_embedded_lyrics_are_moved_to_the_file(
        self, helper, lyrics_plugin, existing_sidecar, stored_in_db, text
    ):
        """Tags are emptied once the lyrics file holds the same lyrics."""
        import mutagen

        item = helper.add_item_fixture(format="MP3", lyrics=text)
        assert item.try_write(tags={"synced_lyrics": Lyrics(text).sylt})
        if not stored_in_db:
            item.lyrics = ""
            item.store()
        sidecar = item.filepath.with_suffix(".lrc")
        if existing_sidecar:
            sidecar.write_text(text + "\n", encoding="utf-8")
            os.utime(sidecar, (1_600_000_000, 1_600_000_000))

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert sidecar.read_text(encoding="utf-8") == text + "\n"
        if existing_sidecar:
            assert sidecar.stat().st_mtime == 1_600_000_000
        tags = mutagen.File(item.path).tags
        assert not tags.getall("USLT"), "USLT frame should be gone"
        assert not tags.getall("SYLT"), "SYLT frame should be gone"
        item.load()
        assert item.lyrics == text, "the database keeps the lyrics"

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    def test_embedded_lyrics_which_differ_are_kept(
        self, helper, lyrics_plugin, caplog
    ):
        """Lyrics which exist only in the file must not be deleted."""
        import mutagen

        item = helper.add_item_fixture(format="MP3", lyrics=self.PLAIN)
        assert item.try_write(tags={"lyrics": "lyrics from elsewhere"})

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert (
            item.filepath.with_suffix(".txt").read_text(encoding="utf-8")
            == self.PLAIN + "\n"
        )
        assert mutagen.File(item.path).tags["USLT::XXX"].text == (
            "lyrics from elsewhere"
        )
        assert "Kept embedded lyrics" in caplog.text

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    @pytest.mark.parametrize("extra", [None, "another translation"])
    def test_multiple_plain_lyrics(self, helper, lyrics_plugin, caplog, extra):
        """Keep the entire tag if another value differs."""
        import mutagen

        item = helper.add_item_fixture(format="FLAC", lyrics=self.PLAIN)
        audio = mutagen.File(item.path)
        values = [self.PLAIN, extra] if extra else [self.PLAIN]
        audio["LYRICS"] = values
        audio.save()

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert (
            item.filepath.with_suffix(".txt").read_text(encoding="utf-8")
            == self.PLAIN + "\n"
        )
        audio = mutagen.File(item.path)
        if extra:
            assert audio["LYRICS"] == values
            assert "Kept embedded lyrics" in caplog.text
        else:
            assert "LYRICS" not in audio

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    def test_different_uslt_translation_blocks_removal(
        self, helper, lyrics_plugin, caplog
    ):
        import mutagen.id3

        item = helper.add_item_fixture(format="MP3", lyrics=self.PLAIN)
        assert item.try_write()
        audio = mutagen.File(item.path)
        audio.tags.add(
            mutagen.id3.USLT(encoding=3, lang="fra", desc="fr", text="paroles")
        )
        audio.save()

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert len(mutagen.File(item.path).tags.getall("USLT")) == 2
        assert "Kept embedded lyrics" in caplog.text

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    @pytest.mark.parametrize("all_frames_match", [False, True])
    def test_extra_sylt_frames_are_kept_or_removed(
        self, helper, lyrics_plugin, all_frames_match, caplog
    ):
        """Clearing SYLT deletes all frames, so all of them must match."""
        import mutagen.id3
        from mediafile import MediaFile

        hidden = [("lyrics held nowhere else", 1000)]
        item = helper.add_item_fixture(format="MP3", lyrics=self.SYNCED)
        assert item.try_write(
            tags={
                "synced_lyrics": (
                    Lyrics(self.SYNCED).sylt if all_frames_match else hidden
                )
            }
        )
        audio = mutagen.File(item.path)
        audio.tags.add(
            mutagen.id3.SYLT(
                encoding=3,
                lang="eng",
                format=2,
                type=1,
                text=Lyrics(self.SYNCED).sylt,
            )
        )
        audio.save()
        # Only the first frame is visible to mediafile, and it does match.
        assert MediaFile(item.path).synced_lyrics == Lyrics(self.SYNCED).sylt

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert (
            item.filepath.with_suffix(".lrc").read_text(encoding="utf-8")
            == self.SYNCED + "\n"
        )
        frames = mutagen.File(item.path).tags.getall("SYLT")
        if all_frames_match:
            assert not frames
            assert "Kept embedded lyrics" not in caplog.text
        else:
            assert len(frames) == 2, "lyrics never copied must survive"
            assert "Kept embedded lyrics" in caplog.text

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    def test_sylt_frames_written_from_the_database_are_removed(
        self, helper, lyrics_plugin, caplog
    ):
        """``[00:01.100]`` comes back as ``[00:01.10]``, which still matches."""
        import mutagen.id3

        text = "[00:01.100] synced\n[00:02.00] lyrics"
        item = helper.add_item_fixture(format="MP3", lyrics=text)
        assert item.try_write(tags={"synced_lyrics": Lyrics(text).sylt})

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert not mutagen.File(item.path).tags.getall("SYLT"), (
            "the frames hold the written lyrics"
        )
        assert "Kept embedded lyrics" not in caplog.text

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    @pytest.mark.parametrize(
        "sylt_kwargs",
        [
            pytest.param({"format": 1, "type": 1}, id="mpeg-frame-timing"),
            pytest.param({"format": 2, "type": 4}, id="not-lyrics"),
        ],
    )
    def test_inconvertible_sylt_frame_blocks_removal(
        self, helper, lyrics_plugin, sylt_kwargs, caplog
    ):
        """Clearing deletes every frame, so an unreadable one has to stay."""
        import mutagen.id3

        item = helper.add_item_fixture(format="MP3", lyrics=self.SYNCED)
        assert item.try_write()
        audio = mutagen.File(item.path)
        audio.tags.setall(
            "SYLT",
            [
                mutagen.id3.SYLT(
                    encoding=3,
                    lang="eng",
                    desc="",
                    text=[("held nowhere else", 1000)],
                    **sylt_kwargs,
                )
            ],
        )
        audio.save()

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert (
            item.filepath.with_suffix(".lrc").read_text(encoding="utf-8")
            == self.SYNCED + "\n"
        )
        frames = mutagen.File(item.path).tags.getall("SYLT")
        assert len(frames) == 1, "the frame must not be deleted"
        assert "cannot be written to a lyrics file" in caplog.text

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    @pytest.mark.parametrize(
        "entries, publishes",
        [
            pytest.param([("two\nlines", 1000)], False, id="line-break"),
            pytest.param([("one line", 1000)], True, id="plain-entry"),
        ],
    )
    def test_only_convertible_sylt_frames_are_published(
        self, helper, lyrics_plugin, entries, publishes
    ):
        """Frames without a faithful LRC spelling are not written out."""
        import mutagen.id3

        item = helper.add_item_fixture(format="MP3", lyrics="")
        assert item.try_write()
        audio = mutagen.File(item.path)
        audio.tags.delall("USLT")
        audio.tags.setall(
            "SYLT",
            [
                mutagen.id3.SYLT(
                    encoding=3,
                    lang="eng",
                    desc="",
                    format=2,
                    type=1,
                    text=entries,
                )
            ],
        )
        audio.save()

        lyrics_plugin.add_item_lyrics(item, write=False)

        sidecar = item.filepath.with_suffix(".lrc")
        assert sidecar.exists() is publishes
        if publishes:
            assert (
                sidecar.read_text(encoding="utf-8") == "[00:01.00] one line\n"
            )

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_timestamped_uslt_without_database_lyrics(
        self, helper, lyrics_plugin
    ):
        item = helper.add_item_fixture(format="MP3", lyrics=self.SYNCED)
        assert item.try_write(tags={"synced_lyrics": []})
        item.lyrics = ""
        item.store()

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert (
            item.filepath.with_suffix(".lrc").read_text(encoding="utf-8")
            == self.SYNCED + "\n"
        )
        assert not item.filepath.with_suffix(".txt").exists()

    @pytest.mark.parametrize(
        "plugin_config", [{"write_files": True, "remove_embedded": True}]
    )
    def test_import_does_not_publish_sidecars(
        self, helper, lyrics_plugin, monkeypatch, tmp_path
    ):
        item = helper.add_item(path=str(tmp_path / "song.mp3"), lyrics="")
        monkeypatch.setattr(
            lyrics_plugin, "find_lyrics", lambda _: Lyrics(self.SYNCED)
        )
        task = SimpleNamespace(imported_items=lambda: [item])

        lyrics_plugin.imported(None, task)

        assert item.lyrics == self.SYNCED
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    def test_failed_replace_preserves_sidecar_and_tags(
        self, helper, lyrics_plugin, monkeypatch, caplog
    ):
        from mediafile import MediaFile

        item = helper.add_item_fixture(format="MP3", lyrics=self.PLAIN)
        assert item.try_write()
        sidecar = item.filepath.with_suffix(".txt")
        sidecar.write_text("previous lyrics", encoding="utf-8")
        before = set(sidecar.parent.iterdir())

        def fail_replace(*args):
            raise OSError("replacement failed")

        monkeypatch.setattr(os, "replace", fail_replace)
        lyrics_plugin.add_item_lyrics(item, write=False)

        assert sidecar.read_text(encoding="utf-8") == "previous lyrics"
        assert MediaFile(item.path).lyrics == self.PLAIN
        assert set(sidecar.parent.iterdir()) == before
        assert "Could not write lyrics file" in caplog.text

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    def test_other_tags_are_left_untouched(self, helper, lyrics_plugin):
        """Moving lyrics out of a file must not rewrite unrelated tags."""
        import mutagen

        item = helper.add_item_fixture(format="MP3", lyrics=self.SYNCED)
        assert item.try_write(tags={"title": "Title on disk"})

        lyrics_plugin.add_item_lyrics(item, write=False)

        tags = mutagen.File(item.path).tags
        assert tags["TIT2"].text[0] == "Title on disk"
        assert not tags.getall("USLT"), "USLT frame should be gone"
        assert item.lyrics == self.SYNCED

    @pytest.mark.parametrize(
        "plugin_config",
        [{"local": True, "write_files": True, "remove_embedded": True}],
    )
    @pytest.mark.parametrize("directory_exists", [False, True])
    def test_missing_audio_file_writes_nothing(
        self, helper, lyrics_plugin, caplog, tmp_path, directory_exists
    ):
        """A track whose file is gone must not recreate its directories."""
        directory = tmp_path / "deleted album"
        if directory_exists:
            directory.mkdir()
        item = helper.add_item(
            path=str(directory / "song.mp3"), lyrics=self.PLAIN
        )
        sidecar = directory / "song.txt"
        if directory_exists:
            sidecar.write_text("untouched\n", encoding="utf-8")
            os.utime(sidecar, (1_600_000_000, 1_600_000_000))

        lyrics_plugin.add_item_lyrics(item, write=False)

        assert "audio file is missing" in caplog.text
        # The tags are not touched either: there is no file to read them from.
        assert "Could not read lyrics tags" not in caplog.text
        if directory_exists:
            assert sidecar.read_text(encoding="utf-8") == "untouched\n"
            assert sidecar.stat().st_mtime == 1_600_000_000
        else:
            assert not directory.exists()

    @pytest.mark.parametrize(
        "plugin_config", [{"local": True, "write_files": True}]
    )
    def test_missing_audio_file_does_not_stop_other_tracks(
        self, helper, lyrics_plugin, tmp_path
    ):
        """One track without a file must not stop the ones which have it."""
        gone = helper.add_item(
            path=str(tmp_path / "gone.mp3"), lyrics=self.PLAIN
        )
        present = self.add_track(
            helper, tmp_path / "present.mp3", lyrics=self.PLAIN
        )

        lyrics_plugin.add_item_lyrics(gone, write=False)
        lyrics_plugin.add_item_lyrics(present, write=False)

        assert (tmp_path / "present.txt").read_text(encoding="utf-8") == (
            self.PLAIN + "\n"
        )


class TestLyricsFilesCommand(PluginTestHelper):
    """The ``--write-files`` option of the ``lyrics`` command."""

    plugin = "lyrics"

    PLAIN = "plain lyrics"

    @pytest.mark.parametrize(
        "config_write_files, cmd_args, expects_file",
        [
            pytest.param(False, (), False, id="disabled-by-default"),
            pytest.param(False, ("--write-files",), True, id="cli-enables"),
            pytest.param(True, (), True, id="config-enables"),
        ],
    )
    def test_write_files_option(
        self, config_write_files, cmd_args, expects_file
    ):
        item = self.add_item(lyrics=self.PLAIN)
        item.filepath.parent.mkdir(parents=True, exist_ok=True)
        item.filepath.touch()  # the lyrics file goes next to the track

        with self.configure_plugin(
            {"local": True, "write_files": config_write_files}
        ):
            self.run_command("lyrics", *cmd_args)

        assert item.filepath.with_suffix(".txt").exists() is expects_file

    def test_remove_embedded_requires_write_files(self, helper, caplog):
        """``--remove-embedded`` alone would delete lyrics going nowhere."""
        from mediafile import MediaFile

        item = helper.add_item_fixture(lyrics=self.PLAIN)
        assert item.try_write()
        assert MediaFile(item.path).lyrics == self.PLAIN

        with self.configure_plugin({"local": True}):
            self.run_command("lyrics", "--remove-embedded")

        assert "Ignoring remove_embedded" in caplog.text
        assert not item.filepath.with_suffix(".txt").exists()
        assert MediaFile(item.path).lyrics == self.PLAIN


class TestRemoveEmbeddedMtime(PluginTestHelper):
    """``remove_embedded`` only writes the lyrics tags it rewrites."""

    plugin = "lyrics"

    SYNCED = "[00:01.00] synced\n[00:02.00] lyrics"

    def _add_item_with_matching_tags(self) -> Item:
        """Return an item whose embedded lyrics match the database ones."""
        item = self.add_item_fixture(format="MP3", lyrics=self.SYNCED)
        assert item.try_write(tags={"synced_lyrics": Lyrics(self.SYNCED).sylt})
        item.store()
        item.load()
        return item

    @pytest.mark.parametrize("stored_in_db", [False, True])
    def test_mtime_advances_for_an_up_to_date_file(self, stored_in_db):
        """A file which was in sync stays in sync, so it needs no rescan."""
        item = self._add_item_with_matching_tags()
        if not stored_in_db:
            item.lyrics = ""
            item.mtime = item.current_mtime()
            item.store()
        assert item.current_mtime() == item.mtime

        self.run_command(
            "lyrics", "--local", "--write-files", "--remove-embedded"
        )

        item.load()
        assert item.filepath.with_suffix(".lrc").exists()
        assert item.mtime == item.current_mtime()

        self.run_command("update", "--nomove")
        item.load()
        assert item.lyrics == self.SYNCED

    def test_tag_changes_on_disk_are_still_detected(self):
        """Removing lyrics tags must not hide other changes from ``update``."""
        from mediafile import MediaFile

        item = self._add_item_with_matching_tags()

        # Somebody edits another tag outside beets: the file is now newer
        # than the database knows about.
        mediafile = MediaFile(item.path)
        mediafile.update({"title": "changed on disk"})
        mediafile.save()
        item.mtime = int(item.current_mtime()) - 100
        item.store()
        item.load()
        stored_mtime = int(item.mtime)

        self.run_command(
            "lyrics", "--local", "--write-files", "--remove-embedded"
        )

        item.load()
        assert item.mtime == stored_mtime, "the file must stay newer"

        self.run_command("update", "--nomove")

        item.load()
        assert item.title == "changed on disk"


class TestRemoveEmbeddedDatabaseCopy(PluginTestHelper):
    """The database copy of lyrics which left the file is not permanent."""

    plugin = "lyrics"

    SYNCED = "[00:01.00] synced\n[00:02.00] lyrics"

    def _moved_lyrics(self) -> Item:
        """Move the lyrics to a file, then edit the file outside beets."""
        from mediafile import MediaFile

        item = self.add_item_fixture(format="MP3", lyrics=self.SYNCED)
        assert item.try_write(tags={"synced_lyrics": Lyrics(self.SYNCED).sylt})
        item.store()

        self.run_command(
            "lyrics", "--local", "--write-files", "--remove-embedded"
        )

        item.load()
        assert not MediaFile(item.path).lyrics
        assert item.lyrics == self.SYNCED

        mediafile = MediaFile(item.path)
        mediafile.update({"title": "changed on disk"})
        mediafile.save()
        item.mtime = int(item.current_mtime()) - 100
        item.store()
        item.load()
        return item

    def test_rescanning_the_file_clears_the_lyrics(self):
        """Reading an item takes its lyrics from the file again."""
        item = self._moved_lyrics()

        self.run_command("update", "--nomove")

        item.load()
        assert not item.lyrics

    def test_excluding_the_lyrics_field_keeps_the_copy(self):
        """``update -e lyrics`` does not read the lyrics field back."""
        item = self._moved_lyrics()

        self.run_command("update", "--nomove", "--exclude-field", "lyrics")

        item.load()
        assert item.title == "changed on disk"
        assert item.lyrics == self.SYNCED
