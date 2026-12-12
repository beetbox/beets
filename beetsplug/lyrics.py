"""Fetches, embeds, and displays lyrics."""

from __future__ import annotations

import itertools
import math
import os
import re
import tempfile
import textwrap
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import cached_property, partial, total_ordering
from html import unescape
from http import HTTPStatus
from itertools import filterfalse, groupby
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple, Protocol
from urllib.parse import quote, quote_plus, urlencode, urlparse

import requests
from bs4 import BeautifulSoup
from confuse import Optional
from mediafile import MediaFile, UnreadableFileError
from unidecode import unidecode

from beets import config, plugins, ui
from beets.autotag import string_dist
from beets.dbcore import types
from beets.dbcore.query import FalseQuery
from beets.library import Item, parse_query_string
from beets.util import FilesystemError, displayable_path, syspath
from beets.util.config import sanitize_choices
from beets.util.lyrics import INSTRUMENTAL_LYRICS, Lyrics, sylt_to_lrc

from ._utils.requests import (
    BeetsHTTPError,
    HTTPNotFoundError,
    RequestHandler,
    TimeoutAndRetrySession,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    import confuse

    from beets.importer import ImportTask
    from beets.library import Library
    from beets.logging import BeetsLogger as Logger

    from ._typing import (
        GeniusAPI,
        GoogleCustomSearchAPI,
        JSONDict,
        LRCLibAPI,
        TranslatorAPI,
    )

    HtmlTransformer = Callable[[str], str]


class LyricsCLIOpts(Protocol):
    limit: int | None
    print: bool
    remove_embedded: bool
    rest_directory: str | None
    write_files: bool


class CaptchaError(requests.exceptions.HTTPError):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__("Captcha is required", *args, **kwargs)


class TooManyRequestsHTTPError(BeetsHTTPError):
    STATUS = HTTPStatus.TOO_MANY_REQUESTS


class GeniusHTTPError(requests.exceptions.HTTPError):
    pass


# Utilities.


def search_pairs(item: Item) -> Iterable[tuple[str, list[str]]]:
    """Yield a pairs of artists and titles to search for.

    The first item in the pair is the name of the artist, the second
    item is a list of song names.

    In addition to the artist and title obtained from the `item` the
    method tries to strip extra information like paranthesized suffixes
    and featured artists from the strings and add them as candidates.
    The artist sort name is added as a fallback candidate to help in
    cases where artist name includes special characters or is in a
    non-latin script.
    The method also tries to split multiple titles separated with `/`.
    """

    def generate_alternatives(
        string: str, patterns: Iterable[str]
    ) -> list[str]:
        """Generate string alternatives by extracting first matching group for
        each given pattern.
        """
        alternatives = [string]
        for pattern in patterns:
            match = re.search(pattern, string, re.IGNORECASE)
            if match:
                alternatives.append(match.group(1))
        return alternatives

    title, artist, artist_sort = (
        item.title.strip(),
        item.artist.strip(),
        item.artist_sort.strip(),
    )
    if not title or not artist:
        return ()

    patterns = [
        # Remove any featuring artists from the artists name
        rf"(.*?) {plugins.feat_tokens()}"
    ]

    # Skip various artists
    artists = []
    lower_artist = artist.lower()
    if "various" not in lower_artist:
        artists.extend(generate_alternatives(artist, patterns))
    # Use the artist_sort as fallback only if it differs from artist to avoid
    # repeated remote requests with the same search terms
    artist_sort_lower = artist_sort.lower()
    if (
        artist_sort
        and lower_artist != artist_sort_lower
        and "various" not in artist_sort_lower
    ):
        artists.append(artist_sort)

    patterns = [
        # Remove a parenthesized suffix from a title string. Common
        # examples include (live), (remix), and (acoustic).
        r"(.+?)\s+[(].*[)]$",
        # Remove any featuring artists from the title
        rf"(.*?) {plugins.feat_tokens(for_artist=False)}",
        # Remove part of title after colon ':' for songs with subtitles
        r"(.+?)\s*:.*",
    ]
    titles = generate_alternatives(title, patterns)

    # Check for a dual song (e.g. Pink Floyd - Speak to Me / Breathe)
    # and each of them.
    multi_titles = []
    for title in titles:
        multi_titles.append([title])
        if " / " in title:
            multi_titles.append([x.strip() for x in title.split(" / ")])

    return itertools.product(artists, multi_titles)


def slug(text: str) -> str:
    """Make a URL-safe, human-readable version of the given text

    This will do the following:

    1. decode unicode characters into ASCII
    2. shift everything to lowercase
    3. strip whitespace
    4. replace other non-word characters with dashes
    5. strip extra dashes
    """
    return re.sub(r"\W+", "-", unidecode(text).lower().strip()).strip("-")


class LyricsRequestHandler(RequestHandler):
    _log: Logger

    def create_session(self) -> requests.Session:
        """Return a rate-limited session for lyrics HTTP requests."""
        return TimeoutAndRetrySession()

    def status_to_error(self, code: int) -> type[requests.HTTPError] | None:
        if err := super().status_to_error(code):
            return err

        if 300 <= code < 400:
            return CaptchaError

        return None

    def debug(self, message: str, *args) -> None:
        """Log a debug message with the class name."""
        self._log.debug(f"{self.__class__.__name__}: {message}", *args)

    def info(self, message: str, *args) -> None:
        """Log an info message with the class name."""
        self._log.info(f"{self.__class__.__name__}: {message}", *args)

    def warn(self, message: str, *args) -> None:
        """Log warning with the class name."""
        self._log.error(f"{self.__class__.__name__}: {message}", *args)

    @staticmethod
    def format_url(url: str, params: JSONDict | None) -> str:
        if not params:
            return url

        return f"{url}?{urlencode(params)}"

    def get_text(
        self,
        url: str,
        params: JSONDict | None = None,
        force_utf8: bool = False,
        **kwargs,
    ) -> str:
        """Return text / HTML data from the given URL.

        Set encoding to None to let requests auto-detect (works for most sites).
        For Genius, force UTF-8 to avoid MacRoman misdetection.
        """
        url = self.format_url(url, params)
        self.debug("Fetching HTML from {}", url)
        r = self.get(url, **kwargs)
        if force_utf8:
            r.encoding = r.encoding or "utf-8"
        else:
            r.encoding = None
        return r.text

    def get_json(
        self, url: str, params: JSONDict | None = None, **kwargs
    ) -> Any:
        """Return JSON data from the given URL."""
        url = self.format_url(url, params)
        self.debug("Fetching JSON from {}", url)
        return super().get_json(url, **kwargs)

    def post_json(
        self, url: str, params: JSONDict | None = None, **kwargs
    ) -> Any:
        """Send POST request and return JSON response."""
        url = self.format_url(url, params)
        self.debug("Posting JSON to {}", url)
        return self.request("post", url, **kwargs).json()

    @contextmanager
    def handle_request(self) -> Iterator[None]:
        try:
            yield
        except requests.JSONDecodeError:
            self.warn("Could not decode response JSON data")
        except requests.RequestException as exc:
            self.warn("Request error: {}", exc)


class BackendClass(type):
    @property
    def name(cls) -> str:
        """Return lowercase name of the backend class."""
        return cls.__name__.lower()


class Backend(LyricsRequestHandler, metaclass=BackendClass):
    config: confuse.Subview

    def __init__(self, config: confuse.Subview, log: Logger) -> None:
        self._log = log
        self.config = config

    def fetch(
        self, artist: str, title: str, album: str, length: int
    ) -> Lyrics | None:
        """Return lyrics for a song, or ``None`` when no match is found."""
        raise NotImplementedError


@dataclass
@total_ordering
class LRCLyrics:
    """Hold LRCLib candidate data and ranking helpers for matching."""

    #: Percentage tolerance for max duration difference between lyrics and item.
    DURATION_DIFF_TOLERANCE = 0.05

    target_duration: float
    id: int
    duration: float
    instrumental: bool
    plain: str | None
    synced: str | None

    def __le__(self, other: LRCLyrics) -> bool:
        """Compare two lyrics items by their score."""
        return self.dist < other.dist

    @classmethod
    def verify_synced_lyrics(
        cls, duration: float, lyrics: str | None
    ) -> str | None:
        """Accept synced lyrics only when the final timestamp fits duration."""
        # LRCLib entries may end with blank lines: check the last line with text
        lines = lyrics.rstrip().splitlines() if lyrics else []
        if lines and (m := Lyrics.LINE_PARTS_PAT.match(lines[-1])):
            ts, _ = m.groups()
            if ts:
                mm, ss = map(float, ts.strip("[]").split(":"))
                if 60 * mm + ss <= duration:
                    return lyrics

        return None

    @classmethod
    def make(
        cls, candidate: LRCLibAPI.Item, target_duration: float
    ) -> LRCLyrics:
        """Build a scored candidate from LRCLib payload data."""
        duration = candidate["duration"] or 0.0
        return cls(
            target_duration,
            candidate["id"],
            duration,
            candidate["instrumental"],
            candidate["plainLyrics"],
            cls.verify_synced_lyrics(
                target_duration, candidate["syncedLyrics"]
            ),
        )

    @cached_property
    def duration_dist(self) -> float:
        """Return the absolute difference between lyrics and target duration."""
        return abs(self.duration - self.target_duration)

    @cached_property
    def has_text(self) -> bool:
        """Return whether this candidate can supply any lyrics.

        LRCLib entries carry track metadata independently of the lyrics
        themselves, so a record may have neither ``plainLyrics`` nor
        ``syncedLyrics`` while ``instrumental`` is still False: the lyrics
        simply have not been contributed. Such a candidate has nothing to
        offer, in contrast to an instrumental track, for which "no lyrics" is
        itself the answer.
        """
        return bool(self.instrumental or self.plain or self.synced)

    @cached_property
    def is_valid(self) -> bool:
        """Return whether the lyrics item is valid.
        Lyrics duration must be within the tolerance defined by
        :attr:`DURATION_DIFF_TOLERANCE`, and the item must be able to supply
        lyrics at all.
        """
        return (
            self.has_text
            and self.duration_dist
            <= self.target_duration * self.DURATION_DIFF_TOLERANCE
        )

    @cached_property
    def dist(self) -> tuple[bool, float]:
        """Distance/score of the given lyrics item.

        Return a tuple with the following values:
        1. Absolute difference between lyrics and target duration
        2. Boolean telling whether synced lyrics are available.

        Best lyrics match is the one that has the closest duration to
        ``target_duration`` and has synced lyrics available.
        """
        return not self.synced, self.duration_dist

    @staticmethod
    def _format_synced(synced: str) -> str:
        """Return synced lyrics with surrounding whitespace trimmed."""
        return "\n".join(map(str.strip, synced.splitlines()))

    @staticmethod
    def _synced_as_plain(synced: str) -> str:
        """Return synced lyrics as plain text, without the LRC timestamps."""
        return "\n".join(
            m[2]
            for line in synced.splitlines()
            if (m := Lyrics.LINE_PARTS_PAT.match(line))
        )

    def get_text(self, want_synced: bool) -> str:
        """Return the preferred text form for this candidate."""
        if self.instrumental:
            return INSTRUMENTAL_LYRICS

        if want_synced and self.synced:
            return self._format_synced(self.synced)

        if self.plain:
            return self.plain

        # 'plainLyrics' may be null while synced lyrics are available. Use the
        # latter as the plain text, dropping the timestamps.
        if self.synced:
            return self._synced_as_plain(self.synced)

        # Unreachable for a candidate that passed :attr:`is_valid`, which
        # requires some lyrics to be available. Kept so that this method always
        # returns a string.
        return ""


class LRCLib(Backend):
    """Fetch lyrics from the LRCLib API."""

    DEFAULT_URL = "https://lrclib.net/api"

    @cached_property
    def base_url(self) -> str:
        return self.config["lrclib"]["url"].get(str).rstrip("/")

    @cached_property
    def get_url(self) -> str:
        return f"{self.base_url}/get"

    @cached_property
    def search_url(self) -> str:
        return f"{self.base_url}/search"

    def fetch_candidates(
        self, artist: str, title: str, album: str, length: int
    ) -> Iterator[list[LRCLibAPI.Item]]:
        """Yield lyrics candidates for the given song data.

        I found that the ``/get`` endpoint sometimes returns inaccurate or
        unsynced lyrics, while ``search`` yields more suitable candidates.
        Therefore, we prioritize the latter and rank the results using our own
        algorithm. If the search does not give suitable lyrics, we fall back to
        the ``/get`` endpoint.

        Return an iterator over lists of candidates.
        """
        base_params = {"artist_name": artist, "track_name": title}
        get_params = {**base_params, "duration": length}
        if album:
            get_params["album_name"] = album

        yield self.get_json(self.search_url, params=base_params)

        with suppress(HTTPNotFoundError):
            yield [self.get_json(self.get_url, params=get_params)]

    @classmethod
    def pick_best_match(cls, lyrics: Iterable[LRCLyrics]) -> LRCLyrics | None:
        """Return best matching lyrics item from the given list."""
        return min((li for li in lyrics if li.is_valid), default=None)

    def fetch(
        self, artist: str, title: str, album: str, length: int
    ) -> Lyrics | None:
        """Fetch lyrics text for the given song data."""
        evaluate_item = partial(LRCLyrics.make, target_duration=length)

        for group in self.fetch_candidates(artist, title, album, length):
            candidates = [evaluate_item(item) for item in group]
            if item := self.pick_best_match(candidates):
                lyrics = item.get_text(self.config["synced"].get(bool))
                return Lyrics(
                    lyrics, self.__class__.name, f"{self.get_url}/{item.id}"
                )

        return None


class MusiXmatch(Backend):
    URL_TEMPLATE = "https://www.musixmatch.com/lyrics/{}/{}"

    REPLACEMENTS: ClassVar[dict[str, str]] = {
        "['\u2018\u2019]": "-",
        r"\s+": "-",
        "<": "Less_Than",
        ">": "Greater_Than",
        "#": "Number_",
        r"[\[\{]": "(",
        r"[\]\}]": ")",
    }

    @classmethod
    def encode(cls, text: str) -> str:
        for old, new in cls.REPLACEMENTS.items():
            text = re.sub(old, new, text)

        return quote(unidecode(text))

    @classmethod
    def build_url(cls, *args: str) -> str:
        return cls.URL_TEMPLATE.format(*map(cls.encode, args))

    def fetch(self, artist: str, title: str, *_) -> Lyrics | None:
        url = self.build_url(artist, title)

        html = self.get_text(url)
        if "We detected that your IP is blocked" in html:
            self.warn("Failed: Blocked IP address")
            return None
        html_parts = html.split('<p class="mxm-lyrics__content')
        # Sometimes lyrics come in 2 or more parts
        lyrics_parts = []
        for html_part in html_parts:
            lyrics_parts.append(re.sub(r"^[^>]+>|</p>.*", "", html_part))
        lyrics = "\n".join(lyrics_parts)
        lyrics = lyrics.strip(',"').replace("\\n", "\n")
        # another odd case: sometimes only that string remains, for
        # missing songs. this seems to happen after being blocked
        # above, when filling in the CAPTCHA.
        if "Instant lyrics for all your music." in lyrics:
            return None
        # sometimes there are non-existent lyrics with some content
        if "Lyrics | Musixmatch" in lyrics:
            return None
        return Lyrics(lyrics, self.__class__.name, url)


def apply_transforms(html: str, methods: Iterable[HtmlTransformer]) -> str:
    for method in methods:
        html = method(html)

    return html


class Html:
    collapse_space = partial(re.compile(r"(^| ) +", re.M).sub, r"\1")
    expand_br = partial(re.compile(r"\s*<br[^>]*>\s*", re.I).sub, "\n")
    #: two newlines between paragraphs on the same line (musica, letras.mus.br)
    merge_blocks = partial(
        re.compile(r"(?<!>)(</p><p[^>]*>)+", re.S).sub, "\n\n"
    )
    #: a single new line between paragraphs on separate lines
    #: (paroles.net, sweetslyrics.com, lacoccinelle.net)
    merge_lines = partial(re.compile(r"</p>\s+<p[^>]*>(?!___)").sub, "\n")
    #: remove empty divs (lacoccinelle.net)
    remove_empty_tags = partial(
        re.compile(r"(<(div|span)[^>]*>\s*</\2>)").sub, ""
    )
    #: remove Google Ads tags (musica.com)
    remove_aside = partial(re.compile("<aside .+?</aside>").sub, "")
    #: remove inline script blocks that split lyrics paragraphs
    remove_scripts = partial(
        re.compile(r"<script\b[^>]*>.*?</script\b[^>]*>", re.I | re.S).sub, ""
    )
    #: remove comments that split lyrics paragraphs
    remove_comments = partial(re.compile(r"<!--.*?-->", re.S).sub, "")
    #: remove title-only paragraph from the musica.com lyrics block
    remove_musica_title = partial(
        re.compile(
            r"(<div\s+id=['\"]letra['\"][^>]*>.*?)"
            r"<p>\s*<strong>[^<]+</strong>\s*</p>",
            re.I | re.S,
        ).sub,
        r"\1",
    )
    #: remove non-lyrics explanation blocks (musica.com)
    remove_significado = partial(
        re.compile(r"<div\s+id=['\"]significado['\"][^>]*>.*", re.I | re.S).sub,
        "",
    )
    #: remove adslot-Content_1 div from the lyrics text (paroles.net)
    remove_adslot = partial(
        re.compile(r"\n</div>[^\n]+-- Content_\d+ --.*?\n<div>", re.S).sub, "\n"
    )
    #: remove text formatting (azlyrics.com, lacocinelle.net)
    remove_formatting = partial(
        re.compile(r" *</?(i|em|pre|strong)[^>]*>").sub, ""
    )

    @classmethod
    def normalize_space(cls, text: str) -> str:
        text = unescape(text).replace("\r", "").replace("\xa0", " ")
        return apply_transforms(text, [cls.collapse_space, cls.expand_br])

    @classmethod
    def remove_ads(cls, text: str) -> str:
        return apply_transforms(text, [cls.remove_aside, cls.remove_adslot])

    @classmethod
    def merge_paragraphs(cls, text: str) -> str:
        return apply_transforms(
            text, [cls.remove_empty_tags, cls.merge_lines, cls.merge_blocks]
        )


class SoupMixin:
    @classmethod
    def pre_process_html(cls, html: str) -> str:
        """Pre-process the HTML content before scraping."""
        return apply_transforms(
            html,
            [
                Html.normalize_space,
                Html.remove_significado,
                Html.remove_scripts,
                Html.remove_musica_title,
            ],
        )

    @classmethod
    def get_soup(cls, html: str) -> BeautifulSoup:
        return BeautifulSoup(cls.pre_process_html(html), "html.parser")


class SearchResult(NamedTuple):
    artist: str
    title: str
    url: str

    @property
    def source(self) -> str:
        return urlparse(self.url).netloc


class SearchBackend(SoupMixin, Backend):
    @cached_property
    def dist_thresh(self) -> float:
        return self.config["dist_thresh"].get(float)

    def check_match(
        self, target_artist: str, target_title: str, result: SearchResult
    ) -> bool:
        """Check if the given search result is a 'good enough' match."""
        max_dist = max(
            string_dist(target_artist, result.artist),
            string_dist(target_title, result.title),
        )

        if (max_dist := round(max_dist, 2)) <= self.dist_thresh:
            return True

        if math.isclose(max_dist, self.dist_thresh, abs_tol=0.4):
            # log out the candidate that did not make it but was close.
            # This may show a matching candidate with some noise in the name
            self.debug(
                "({0.artist}, {0.title}) does not match ({1}, {2}) but dist"
                " was close: {3:.2f}",
                result,
                target_artist,
                target_title,
                max_dist,
            )

        return False

    def search(self, artist: str, title: str) -> Iterable[SearchResult]:
        """Search for the given query and yield search results."""
        raise NotImplementedError

    def get_results(self, artist: str, title: str) -> Iterable[SearchResult]:
        check_match = partial(self.check_match, artist, title)
        for candidate in self.search(artist, title):
            if check_match(candidate):
                yield candidate

    def fetch(self, artist: str, title: str, *_) -> Lyrics | None:
        """Fetch lyrics for the given artist and title."""
        for result in self.get_results(artist, title):
            if (html := self.get_text(result.url)) and (
                lyrics := self.scrape(html)
            ):
                return Lyrics(lyrics, self.__class__.name, result.url)

        return None

    @classmethod
    def scrape(cls, html: str) -> str | None:
        """Scrape the lyrics from the given HTML."""
        raise NotImplementedError


class Genius(SearchBackend):
    """Fetch lyrics from Genius via genius-api.

    Because genius doesn't allow accessing lyrics via the api, we first query
    the api for a url matching our artist & title, then scrape the HTML text
    for the JSON data containing the lyrics.
    """

    SEARCH_URL = "https://api.genius.com/search"
    LYRICS_IN_JSON_RE = re.compile(r'(?<=.\\"html\\":\\").*?(?=(?<!\\)\\")')
    remove_backslash = partial(re.compile(r"\\(?=[^\\])").sub, "")

    @cached_property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config['genius_api_key']}"}

    def get_json(self, *args, **kwargs) -> GeniusAPI.Search:
        try:
            response: GeniusAPI.Response = super().get_json(*args, **kwargs)
        except requests.HTTPError as exc:
            response = exc.response.json()

        if "response" in response:
            return response  # type: ignore[return-value]

        meta = response["meta"]
        if meta["status"] == HTTPStatus.TOO_MANY_REQUESTS:
            raise TooManyRequestsHTTPError(
                message=meta["message"], response=kwargs.get("response")
            )

        raise GeniusHTTPError(f"{meta['message']} Status: {meta['status']}")

    def get_text(
        self,
        url: str,
        params: JSONDict | None = None,
        force_utf8: bool = True,
        **kwargs,
    ) -> str:
        """Force UTF-8 encoding for Genius to avoid MacRoman misdetection."""
        return super().get_text(url, params, force_utf8=force_utf8, **kwargs)

    def search(self, artist: str, title: str) -> Iterable[SearchResult]:
        search_data = self.get_json(
            self.SEARCH_URL,
            params={"q": f"{artist} {title}"},
            headers=self.headers,
        )
        for r in (hit["result"] for hit in search_data["response"]["hits"]):
            yield SearchResult(r["artist_names"], r["title"], r["url"])

    @classmethod
    def scrape(cls, html: str) -> str | None:
        if m := cls.LYRICS_IN_JSON_RE.search(html):
            html_text = cls.remove_backslash(m[0]).replace(r"\n", "\n")
            lyrics = cls.get_soup(html_text).get_text().strip()
            # Genius embeds lyrics in JSON; escape sequences remain after parsing
            return re.sub(r'\\+"', '"', lyrics)

        return None


class Tekstowo(SearchBackend):
    """Fetch lyrics from Tekstowo.pl."""

    BASE_URL = "https://www.tekstowo.pl"
    SEARCH_URL = f"{BASE_URL}/szukaj,{{}}.html"

    def build_url(self, artist: str, title: str) -> str:
        artistitle = f"{artist.title()} {title.title()}"

        return self.SEARCH_URL.format(quote_plus(unidecode(artistitle)))

    def search(self, artist: str, title: str) -> Iterable[SearchResult]:
        if html := self.get_text(self.build_url(title, artist)):
            soup = self.get_soup(html)
            for tag in soup.select("div[class=flex-group] > a[title*=' - ']"):
                artist, title = str(tag["title"]).split(" - ", 1)
                yield SearchResult(
                    artist, title, f"{self.BASE_URL}{tag['href']}"
                )

        return None

    @classmethod
    def scrape(cls, html: str) -> str | None:
        soup = cls.get_soup(html)

        if lyrics_div := soup.select_one("div.song-text > div.inner-text"):
            return lyrics_div.get_text()

        return None


class Google(SearchBackend):
    """Fetch lyrics from Google search results."""

    SEARCH_URL = "https://www.googleapis.com/customsearch/v1"

    #: Exclude some letras.mus.br pages which do not contain lyrics.
    EXCLUDE_PAGES: ClassVar[list[str]] = [
        "significado.html",
        "traduccion.html",
        "traducao.html",
        "significados.html",
    ]

    #: Regular expression to match noise in the URL title.
    URL_TITLE_NOISE_RE = re.compile(
        r"""
\b
(
      paroles(\ et\ traduction|\ de\ chanson)?
    | letras?(\ de)?
    | liedtexte
    | dainų\ žodžiai
    | original\ song\ full\ text\.
    | official
    | 20[12]\d\ version
    | (absolute\ |az)?lyrics(\ complete)?
    | www\S+
    | \S+\.(com|net|mus\.br)
)
([^\w.]|$)
""",
        re.IGNORECASE | re.VERBOSE,
    )
    #: Split cleaned up URL title into artist and title parts.
    URL_TITLE_PARTS_RE = re.compile(r" +(?:[ :|-]+|par|by) +|, ")

    SOURCE_DIST_FACTOR: ClassVar[dict[str, float]] = {
        "www.azlyrics.com": 0.5,
        "www.songlyrics.com": 0.6,
    }

    ignored_domains: ClassVar[set[str]] = set()

    @classmethod
    def pre_process_html(cls, html: str) -> str:
        """Pre-process the HTML content before scraping."""
        return apply_transforms(
            html,
            [
                super().pre_process_html,
                Html.remove_ads,
                Html.remove_comments,
                Html.merge_paragraphs,
                Html.remove_formatting,
            ],
        )

    def get_text(self, *args, **kwargs) -> str:
        """Handle an error so that we can continue with the next URL."""
        kwargs.setdefault("allow_redirects", False)
        with self.handle_request():
            try:
                return super().get_text(*args, **kwargs)
            except CaptchaError:
                self.ignored_domains.add(urlparse(args[0]).netloc)
                raise

    @staticmethod
    def get_part_dist(artist: str, title: str, part: str) -> float:
        """Return the distance between the given part and the artist and title.

        A number between -1 and 1 is returned, where -1 means the part is
        closer to the artist and 1 means it is closer to the title.
        """
        return string_dist(artist, part) - string_dist(title, part)

    @classmethod
    def make_search_result(
        cls, artist: str, title: str, item: GoogleCustomSearchAPI.Item
    ) -> SearchResult:
        """Parse artist and title from the URL title and return a search result."""
        url_title = (
            # get full title from metatags if available
            item.get("pagemap", {}).get("metatags", [{}])[0].get("og:title")
            # default to the dispolay title
            or item["title"]
        )
        clean_title = cls.URL_TITLE_NOISE_RE.sub("", url_title).strip(" .-|")
        # split it into parts which may be part of the artist or the title
        # `dict.fromkeys` removes duplicates keeping the order
        parts = list(dict.fromkeys(cls.URL_TITLE_PARTS_RE.split(clean_title)))

        if len(parts) == 1:
            part = parts[0]
            if m := re.search(rf"(?i)\W*({re.escape(title)})\W*", part):
                # artist and title may not have a separator
                result_title = m[1]
                result_artist = part.replace(m[0], "")
            else:
                # assume that this is the title
                result_artist, result_title = "", parts[0]
        else:
            # sort parts by their similarity to the artist
            result_artist = min(parts, key=lambda p: string_dist(artist, p))
            result_title = min(parts, key=lambda p: string_dist(title, p))

        return SearchResult(result_artist, result_title, item["link"])

    def search(self, artist: str, title: str) -> Iterable[SearchResult]:
        params = {
            "key": self.config["google_API_key"].as_str(),
            "cx": self.config["google_engine_ID"].as_str(),
            "q": f"{artist} {title}",
            "siteSearch": "www.musixmatch.com",
            "siteSearchFilter": "e",
            "excludeTerms": ", ".join(self.EXCLUDE_PAGES),
        }

        try:
            data: GoogleCustomSearchAPI.Response = self.get_json(
                self.SEARCH_URL, params=params
            )
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in {
                HTTPStatus.BAD_REQUEST,
                HTTPStatus.FORBIDDEN,
            }:
                self.warn(
                    "Google refused the search request (HTTP {}). Check your"
                    " `google_API_key` and `google_engine_ID`. Note that the"
                    " Google Custom Search JSON API is closed to new customers"
                    " and will be discontinued on January 1, 2027. Consider"
                    " using the other lyrics sources instead.",
                    exc.response.status_code,
                )
                return
            raise

        for item in data.get("items", []):
            yield self.make_search_result(artist, title, item)

    def get_results(self, *args) -> Iterable[SearchResult]:
        """Try results from preferred sources first."""
        for result in sorted(
            super().get_results(*args),
            key=lambda r: self.SOURCE_DIST_FACTOR.get(r.source, 1),
        ):
            if result.source not in self.ignored_domains:
                yield result

    @classmethod
    def scrape(cls, html: str) -> str | None:
        # Get the longest text element (if any).
        if strings := sorted(cls.get_soup(html).stripped_strings, key=len):
            return strings[-1]

        return None


@dataclass
class Translator(LyricsRequestHandler):
    """Translate lyrics text while preserving existing structured metadata."""

    TRANSLATE_URL = "https://api.cognitive.microsofttranslator.com/translate"
    SEPARATOR = " | "

    _log: Logger
    api_key: str
    to_language: str
    from_languages: list[str]

    @classmethod
    def from_config(
        cls,
        log: Logger,
        api_key: str,
        to_language: str,
        from_languages: list[str] | None = None,
    ) -> Translator:
        """Construct a translator with normalized language configuration."""
        return cls(
            log,
            api_key,
            to_language.upper(),
            [x.upper() for x in from_languages or []],
        )

    def get_translations(self, texts: Iterable[str]) -> list[str]:
        """Return translations for the given texts.

        To reduce the translation 'cost', we translate unique texts, and then
        map the translations back to the original texts.
        """
        unique_texts = list(dict.fromkeys(texts))
        text = self.SEPARATOR.join(unique_texts)
        data: list[TranslatorAPI.Response] = self.post_json(
            self.TRANSLATE_URL,
            headers={"Ocp-Apim-Subscription-Key": self.api_key},
            json=[{"text": text}],
            params={"api-version": "3.0", "to": self.to_language},
        )

        translated_text = data[0]["translations"][0]["text"]
        translations = translated_text.split(self.SEPARATOR)
        trans_by_text = dict(zip(unique_texts, translations))
        return [trans_by_text.get(t, "") for t in texts]

    def translate(self, lyrics: Lyrics, old_lyrics: Lyrics) -> Lyrics:
        """Translate the given lyrics to the target language.

        Check old lyrics for existing translations and return them if their
        original text matches the new lyrics. This is to avoid translating
        the same lyrics multiple times.

        If the lyrics are already in the target language or not in any of
        of the source languages (if configured), they are returned as is.
        """
        if (
            lyrics.original_text
        ) == old_lyrics.original_text and old_lyrics.translated:
            self.info("🔵 Translations already exist")
            return old_lyrics

        if (lyrics_language := lyrics.language) == self.to_language:
            self.info(
                "🔵 Lyrics are already in the target language {.to_language}",
                self,
            )
        elif (
            from_lang_config := self.from_languages
        ) and lyrics_language not in from_lang_config:
            self.info(
                "🔵 Configuration {} does not permit translating from {}",
                from_lang_config,
                lyrics_language,
            )
        else:
            with self.handle_request():
                lyrics.translations = self.get_translations(lyrics.text_lines)
                lyrics.translation_language = self.to_language
                self.info("🟢 Translated lyrics to {.to_language}", self)

        return lyrics


class LRCMux(Backend):
    """Fetch lyrics from the lrcmux API."""

    DEFAULT_URL = "https://api.lrcmux.dev"

    @cached_property
    def url(self) -> str:
        base = self.config["lrcmux"]["url"].get(str)
        return f"{base.rstrip('/')}/get"

    def fetch(
        self, artist: str, title: str, album: str, length: int
    ) -> Lyrics | None:
        synced = self.config["synced"].get(bool)
        sources = self.config["lrcmux"]["sources"].as_str_seq()

        params: JSONDict = {
            "artist": artist,
            "title": title,
            "duration": int(length),
            "format": "lrc" if synced else "txt",
            "level": "line" if synced else "none",
        }
        if album:
            params["album"] = album
        if sources:
            params["sources"] = ",".join(sources)

        full_url = self.format_url(self.url, params)
        with suppress(HTTPNotFoundError):
            if text := self.get_text(self.url, params=params).strip():
                return Lyrics(text, self.__class__.name, full_url)

        return None


@dataclass
class RestFiles:
    # The content for the base index.rst generated in ReST mode.
    REST_INDEX_TEMPLATE = textwrap.dedent("""
        Lyrics
        ======

        * :ref:`Song index <genindex>`
        * :ref:`search`

        Artist index:

        .. toctree::
           :maxdepth: 1
           :glob:

           artists/*
        """).strip()

    # The content for the base conf.py generated.
    REST_CONF_TEMPLATE = textwrap.dedent("""
        master_doc = "index"
        project = "Lyrics"
        copyright = "none"
        author = "Various Authors"
        latex_documents = [
            (master_doc, "Lyrics.tex", project, author, "manual"),
        ]
        epub_exclude_files = ["search.html"]
        epub_tocdepth = 1
        epub_tocdup = False
        """).strip()

    directory: Path

    @cached_property
    def artists_dir(self) -> Path:
        dir_ = self.directory / "artists"
        dir_.mkdir(parents=True, exist_ok=True)
        return dir_

    def write_indexes(self) -> None:
        """Write conf.py and index.rst files necessary for Sphinx

        We write minimal configurations that are necessary for Sphinx
        to operate. We do not overwrite existing files so that
        customizations are respected."""
        index_file = self.directory / "index.rst"
        if not index_file.exists():
            index_file.write_text(self.REST_INDEX_TEMPLATE)
        conf_file = self.directory / "conf.py"
        if not conf_file.exists():
            conf_file.write_text(self.REST_CONF_TEMPLATE)

    def write_artist(self, artist: str, items: Iterable[Item]) -> None:
        parts = [f"{artist}\n{'=' * len(artist)}", ".. contents::\n   :local:"]
        for album, items in groupby(items, key=lambda i: i.album):
            parts.append(f"{album}\n{'-' * len(album)}")
            parts.extend(
                part
                for i in items
                if (title := f":index:`{i.title.strip()}`")
                for part in (
                    f"{title}\n{'~' * len(title)}",
                    textwrap.indent(i.lyrics, "| "),
                )
            )
        file = self.artists_dir / f"{slug(artist)}.rst"
        file.write_text("\n\n".join(parts).strip())

    def write(self, items: list[Item]) -> None:
        self.directory.mkdir(exist_ok=True, parents=True)
        self.write_indexes()

        items.sort(key=lambda i: i.albumartist)
        for artist, artist_items in groupby(items, key=lambda i: i.albumartist):
            self.write_artist(artist.strip(), artist_items)

        d = self.directory
        text = f"""
        ReST files generated. to build, use one of:
          sphinx-build -b html  {d} {d / "html"}
          sphinx-build -b epub  {d} {d / "epub"}
          sphinx-build -b latex {d} {d / "latex"} && make -C {d / "latex"} all-pdf
        """
        ui.print_(textwrap.dedent(text))


BACKEND_BY_NAME = {
    b.name: b for b in [LRCLib, Google, Genius, Tekstowo, MusiXmatch, LRCMux]
}


#: SYLT timestamp format which counts milliseconds, not MPEG frames.
SYLT_MILLISECONDS = 2
#: SYLT content type which holds lyrics rather than events or notes.
SYLT_LYRICS = 1


class SyltFrame(NamedTuple):
    """An ID3 ``SYLT`` frame: its entries and the metadata to read them."""

    entries: list[tuple[str, int]]
    format: int
    type: int

    @property
    def convertible(self) -> bool:
        """Whether the frame can be reproduced in a lyrics file."""
        return (
            self.format == SYLT_MILLISECONDS
            and self.type == SYLT_LYRICS
            and not any(
                "\n" in text or "\r" in text for text, _ in self.entries
            )
        )


def sylt_frames(mediafile: MediaFile) -> list[SyltFrame]:
    """Return every SYLT frame of ``mediafile``, which may have none.

    mediafile reads only the first frame, but clearing the tag deletes all.
    """
    tags = getattr(mediafile.mgfile, "tags", None)
    if getall := getattr(tags, "getall", None):
        return [
            SyltFrame(list(frame.text), frame.format, frame.type)
            for frame in getall("SYLT")
        ]

    return []


def plain_lyrics_match(mediafile: MediaFile, text: str) -> bool:
    """Check all lyrics values, not just the first one mediafile reads."""
    if mediafile.lyrics and mediafile.lyrics.strip() != text:
        return False

    tags = mediafile.mgfile.tags
    if getall := getattr(tags, "getall", None):
        return all(frame.text.strip() == text for frame in getall("USLT"))

    # Vorbis, APEv2, MP4 and ASF can store multiple values under one key.
    for key in ("LYRICS", "©lyr", "WM/Lyrics"):
        if key in tags:
            return all(str(value).strip() == text for value in tags[key])
    return True


def sylt_frame_matches(
    frame: SyltFrame, text: str, sylt: list[tuple[str, int]]
) -> bool:
    """Whether ``frame`` holds exactly the lyrics written as ``text``.

    One moment may be spelled with two or three fractional digits.
    """
    return frame.entries == sylt or (
        sylt_to_lrc(frame.entries).strip() == text.strip()
    )


class LyricsPlugin(LyricsRequestHandler, plugins.BeetsPlugin):
    item_types: ClassVar[dict[str, types.Type]] = {
        "lyrics_url": types.STRING,
        "lyrics_instrumental": types.BOOLEAN,
        "lyrics_backend": types.STRING,
        "lyrics_language": types.STRING,
        "lyrics_translation_language": types.STRING,
    }

    @cached_property
    def backends(self) -> list[Backend]:
        user_sources = self.config["sources"].as_str_seq()

        chosen = sanitize_choices(user_sources, BACKEND_BY_NAME)
        if "google" in chosen and not self.config["google_API_key"].get():
            self.warn("Disabling Google source: no API key configured.")
            chosen.remove("google")

        return [BACKEND_BY_NAME[c](self.config, self._log) for c in chosen]

    @cached_property
    def translator(self) -> Translator | None:
        config = self.config["translate"]
        if config["api_key"].get() and config["to_language"].get():
            return Translator.from_config(self._log, **config.flatten())
        return None

    def __init__(self) -> None:
        super().__init__()
        self.config.add(
            {
                "auto": True,
                "auto_ignore": None,
                "translate": {
                    "api_key": None,
                    "from_languages": [],
                    "to_language": None,
                },
                "dist_thresh": 0.11,
                "google_API_key": None,
                "google_engine_ID": "009217259823014548361:lndtuqkycfu",
                "genius_api_key": (
                    "Ryq93pUGm8bM6eUWwD_M3NOFFDAtp2yEE7W"
                    "76V-uFL5jks5dNvcGCdarqFjDhP9c"
                ),
                "lrclib": {"url": LRCLib.DEFAULT_URL},
                "lrcmux": {"url": LRCMux.DEFAULT_URL, "sources": []},
                "fallback": None,
                "force": False,
                "keep_synced": False,
                "local": False,
                "print": False,
                "remove_embedded": False,
                "rest_directory": None,
                "synced": False,
                "write_files": False,
                # Musixmatch and Tekstowo are disabled by default as they
                # currently block requests with the beets user agent.
                "sources": [
                    n
                    for n in BACKEND_BY_NAME
                    if n not in {"musixmatch", "tekstowo"}
                ],
            }
        )
        self.config["translate"]["api_key"].redact = True
        self.config["google_API_key"].redact = True
        self.config["google_engine_ID"].redact = True
        self.config["genius_api_key"].redact = True

        if self.config["auto"]:
            self.import_stages = [self.imported]

    def commands(self) -> list[ui.Subcommand]:
        cmd = ui.Subcommand("lyrics", help="fetch song lyrics")
        cmd.parser.add_option(
            "-p",
            "--print",
            action="store_true",
            default=self.config["print"].get(),
            help="print lyrics to console",
        )
        cmd.parser.add_option(
            "-r",
            "--write-rest",
            dest="rest_directory",
            action="store",
            default=self.config["rest_directory"].get(Optional(str)),
            metavar="dir",
            help="write lyrics to given directory as ReST files",
        )
        cmd.parser.add_option(
            "-f",
            "--force",
            action="store_true",
            default=self.config["force"].get(),
            help="always re-download lyrics",
        )
        cmd.parser.add_option(
            "--keep-synced",
            action="store_true",
            default=self.config["keep_synced"].get(),
            help="skip items that already have synced lyrics",
        )
        cmd.parser.add_option(
            "--no-keep-synced",
            action="store_false",
            dest="keep_synced",
            default=self.config["keep_synced"].get(),
            help="do not skip items that already have synced lyrics",
        )
        cmd.parser.add_option(
            "-l",
            "--local",
            action="store_true",
            default=self.config["local"].get(),
            help="do not fetch missing lyrics",
        )
        cmd.parser.add_option(
            "--write-files",
            action="store_true",
            default=self.config["write_files"].get(),
            help="write lyrics to .lrc/.txt files next to the tracks",
        )
        cmd.parser.add_option(
            "--remove-embedded",
            action="store_true",
            default=self.config["remove_embedded"].get(),
            help=(
                "remove the lyrics tags of tracks whose lyrics file was"
                " written (requires --write-files)"
            ),
        )

        def func(lib: Library, opts: LyricsCLIOpts, args: list[str]) -> None:
            # The "write to files" option corresponds to the
            # import_write config value.
            self.config.set(vars(opts))
            remove_embedded = self.config["remove_embedded"].get(bool)
            if remove_embedded and not self.config["write_files"].get(bool):
                self.warn(
                    "🔴 Ignoring remove_embedded without write_files:"
                    " the lyrics would be left nowhere"
                )
            items = list(lib.items(args, limit=opts.limit))
            for item in items:
                self.add_item_lyrics(item, ui.should_write())
                if item.lyrics and opts.print:
                    ui.print_(item.lyrics)

            if opts.rest_directory and (
                items := [i for i in items if i.lyrics]
            ):
                RestFiles(Path(opts.rest_directory).expanduser()).write(items)

        cmd.parser.add_limit_option(flags=("--limit",))
        cmd.func = func
        return [cmd]

    def imported(self, _, task: ImportTask) -> None:
        """Import hook for fetching lyrics automatically."""
        if query_str := self.config["auto_ignore"].get():
            query, _ = parse_query_string(query_str, Item)
        else:
            # matches nothing, so all items proceed normally
            query = FalseQuery()

        if not self.config["local"]:
            for item in filterfalse(query.match, task.imported_items()):
                self.fetch_item_lyrics(item, False)

    def find_lyrics(self, item: Item) -> Lyrics | None:
        """Return the first lyrics match from the configured source search."""
        album, length = item.album, round(item.length)
        matches = (
            self.get_lyrics(a, t, album, length)
            for a, titles in search_pairs(item)
            for t in titles
        )

        return next(filter(None, matches), None)

    def add_item_lyrics(self, item: Item, write: bool) -> None:
        """Fetch lyrics for a single item and store them. If ``write``, then
        the lyrics will also be written to the file itself, and if
        ``write_files`` is set, to a sidecar file next to it.
        """
        write_files = self.config["write_files"].get(bool)
        moves_to_file = write_files and self.config["remove_embedded"].get(bool)

        if not self.config["local"]:
            # Lyrics which move to a sidecar file need not be embedded.
            self.fetch_item_lyrics(item, write and not moves_to_file)

        if write_files:
            self.write_lyrics_file(item)

    def fetch_item_lyrics(self, item: Item, write: bool) -> None:
        """Fetch lyrics for a single item and store them in the database. If
        ``write``, then the lyrics will also be written to the file itself.
        """
        if not self.config["force"] and item.lyrics:
            self.info("🔵 Lyrics already present: {}", item)
            return

        existing_lyrics = Lyrics.from_item(item)
        if self.config["keep_synced"] and existing_lyrics.synced:
            self.info("🔵 Keeping synced lyrics: {}", item)
            return

        if new_lyrics := self.find_lyrics(item):
            self.info("🟢 Found lyrics: {}", item)
            if translator := self.translator:
                new_lyrics = translator.translate(new_lyrics, existing_lyrics)

            synced_mode = self.config["synced"].get(bool)
            if synced_mode and existing_lyrics.synced and not new_lyrics.synced:
                self.info(
                    "🔴 Not updating synced lyrics with non-synced ones: {}",
                    item,
                )
                return

            for key in (
                "backend",
                "url",
                "instrumental",
                "language",
                "translation_language",
            ):
                item_key = f"lyrics_{key}"
                if (value := getattr(new_lyrics, key)) is not None:
                    item[item_key] = value
                elif item_key in item:
                    del item[item_key]

            # Keep the canonical LRC text (with timestamps) in both the
            # database and USLT so that Lyrics.from_item() can still detect
            # synced lyrics on the next run and so that players that parse
            # LRC timestamps in USLT continue to work.  Pass SYLT data
            # separately so that players with native SYLT support also work.
            lyrics_text = new_lyrics.full_text
            sylt_data = new_lyrics.sylt if new_lyrics.synced else None
        else:
            self.info("🔴 Lyrics not found: {}", item)
            lyrics_text = self.config["fallback"].get()
            sylt_data = None

        if lyrics_text not in {None, item.lyrics}:
            item.lyrics = lyrics_text
            item.store()
            if write:
                item.try_write(tags={"synced_lyrics": sylt_data})
        elif new_lyrics:
            # Instrumental matches update only the `lyrics_*` fields.
            item.store()

    def write_lyrics_file(self, item: Item) -> None:
        """Write the lyrics of ``item`` to a sidecar file next to it: a
        ``.lrc`` file when synced, a ``.txt`` file otherwise. A file which
        already holds the same text keeps its modification time, and
        ``remove_embedded`` additionally deletes the lyrics tags. Nothing
        is written for an item whose audio file is missing.
        """
        if not os.path.isfile(syspath(item.path)):
            self.warn(
                "🔴 Not writing a lyrics file, audio file is missing: {}",
                displayable_path(item.path),
            )
            return

        if (content := self.lyrics_for_file(item)) is None:
            self.debug("🔵 No lyrics to write: {}", item)
            return
        text, synced = content

        path = os.path.splitext(item.path)[0] + (b".lrc" if synced else b".txt")
        # Write LF: the check below reads text, which folds both CRLF and
        # lone carriage returns, so keeping them would rewrite the file on
        # every run.
        payload = f"{text}\n".replace("\r\n", "\n").replace("\r", "\n")
        try:
            if Path(syspath(path)).read_text(encoding="utf-8") == payload:
                self.debug(
                    "🔵 Lyrics file is up to date: {}", displayable_path(path)
                )
                if self.config["remove_embedded"].get(bool):
                    self.remove_embedded_lyrics(item, text)
                return
        except (OSError, UnicodeDecodeError):
            pass  # Missing or not UTF-8: write it below.

        try:
            # The sidecar directory exists whenever the audio file does.
            with tempfile.TemporaryDirectory(
                dir=syspath(os.path.dirname(path))
            ) as directory:
                temporary = Path(directory) / "lyrics"
                with temporary.open("w", encoding="utf-8", newline="\n") as f:
                    f.write(payload)
                with suppress(FileNotFoundError):
                    temporary.chmod(os.stat(syspath(path)).st_mode)
                os.replace(temporary, syspath(path))
        except (OSError, FilesystemError) as exc:
            self.warn(
                "Could not write lyrics file {}: {}",
                displayable_path(path),
                exc,
            )
            return

        self.info("🟢 Wrote lyrics file {}", displayable_path(path))
        if self.config["remove_embedded"].get(bool):
            self.remove_embedded_lyrics(item, text)

    def lyrics_for_file(self, item: Item) -> tuple[str, bool] | None:
        """Return the ``(text, synced)`` lyrics to write, preferring the ones
        in the database over the ones embedded in the file.
        """
        if (lyrics := Lyrics.from_item(item)).text.strip():
            return lyrics.text.rstrip(), lyrics.synced

        return self.embedded_lyrics(item)

    def embedded_lyrics(self, item: Item) -> tuple[str, bool] | None:
        """Return the ``(text, synced)`` lyrics embedded in the item's file."""
        with suppress(OSError, UnreadableFileError):
            mediafile = MediaFile(syspath(item.path))

            for frame in sylt_frames(mediafile):
                if frame.convertible and (
                    text := sylt_to_lrc(frame.entries).strip()
                ):
                    return text, True

            lyrics = Lyrics((mediafile.lyrics or "").strip())
            if lyrics.text:
                return lyrics.text, lyrics.synced

        return None

    def remove_embedded_lyrics(self, item: Item, text: str) -> None:
        """Delete the lyrics tags of ``item``'s file, keeping them when they
        differ from ``text`` so that lyrics held nowhere else are not lost.
        Unlike :meth:`Item.try_write`, other tags are left as they are on disk.
        """
        try:
            mediafile = MediaFile(
                syspath(item.path), id3v23=config["id3v23"].get(bool)
            )
        except (OSError, UnreadableFileError) as exc:
            self.warn(
                "Could not read lyrics tags from {}: {}",
                displayable_path(item.path),
                exc,
            )
            return

        lyrics = Lyrics(text)
        frames = sylt_frames(mediafile)
        if not (mediafile.lyrics or frames):
            return

        kept = []
        if not plain_lyrics_match(mediafile, text.strip()):
            kept.append("the plain lyrics tag differs")
        # Clearing deletes every SYLT frame, so each one has to be provably
        # copied, not only the first one which mediafile reads.
        for frame in frames:
            if not frame.convertible:
                kept.append("a SYLT frame cannot be written to a lyrics file")
            elif not sylt_frame_matches(frame, text, lyrics.sylt):
                kept.append("a SYLT frame holds different lyrics")

        if kept:
            self.warn(
                "🔴 Kept embedded lyrics in {}: {}",
                displayable_path(item.path),
                " and ".join(kept),
            )
            return

        # Saving changes the file's mtime; assigning item.lyrics resets ours.
        was_up_to_date = item.current_mtime() <= item.mtime

        # `None` deletes a tag, except SYLT, which needs an empty list.
        try:
            mediafile.update({"lyrics": None, "synced_lyrics": []})
            mediafile.save()
        except (OSError, UnreadableFileError) as exc:
            self.warn(
                "Could not remove lyrics tags from {}: {}",
                displayable_path(item.path),
                exc,
            )
            return

        if not (item.lyrics or "").strip():
            item.lyrics = text
        if was_up_to_date:
            item.mtime = item.current_mtime()
        item.store()
        self.info("🟢 Removed embedded lyrics: {}", item)

    def get_lyrics(self, artist: str, title: str, *args) -> Lyrics | None:
        """Get first found lyrics, trying each source in turn."""
        self.info("Fetching lyrics for {} - {}", artist, title)
        for backend in self.backends:
            with backend.handle_request():
                if lyrics_info := backend.fetch(artist, title, *args):
                    return lyrics_info

        return None
