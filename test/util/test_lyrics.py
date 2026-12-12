import textwrap

import pytest

from beets.library import Item
from beets.util.lyrics import Lyrics, sylt_to_lrc


class TestLyrics:
    def test_instrumental_lyrics(self):
        lyrics = Lyrics(
            "[Instrumental]", "lrclib", url="https://lrclib.net/api/1"
        )

        assert lyrics.full_text == ""
        assert lyrics.instrumental
        assert lyrics.backend == "lrclib"
        assert lyrics.url == "https://lrclib.net/api/1"
        assert lyrics.language is None
        assert lyrics.translation_language is None

    def test_from_item_without_lyrics(self):
        item = Item(lyrics=None)

        lyrics = Lyrics.from_item(item)

        assert lyrics.text == ""
        assert not lyrics.synced
        assert lyrics.full_text == ""
        assert lyrics.sylt == []
        assert lyrics.text_lines == []

    def test_from_legacy_text(self, is_importable):
        text = textwrap.dedent("""
        [00:00.00] Some synced lyrics / Quelques paroles synchronisées
        [00:00.50]
        [00:01.00] Some more synced lyrics / Quelques paroles plus synchronisées

        Source: https://lrclib.net/api/1/""")

        lyrics = Lyrics.from_legacy_text(text)

        assert lyrics.full_text == textwrap.dedent(
            """
            [00:00.00] Some synced lyrics / Quelques paroles synchronisées
            [00:00.50]
            [00:01.00] Some more synced lyrics / Quelques paroles plus synchronisées"""
        )
        assert lyrics.backend == "lrclib"
        assert lyrics.url == "https://lrclib.net/api/1/"
        langdetect_available = is_importable("langdetect")
        assert lyrics.language == ("EN" if langdetect_available else None)
        assert lyrics.translation_language == (
            "FR" if langdetect_available else None
        )
        assert not lyrics.instrumental

    def test_timestamp_precision_and_sylt(self):
        text = textwrap.dedent("""
        [00:00.05] Centisecond line
        [00:01.50] Two decimals
        [00:02.123] Three decimals
        [01:00.005] Five milliseconds
        """).strip()
        lyrics = Lyrics(text)

        assert lyrics.synced
        assert lyrics.timestamps == [
            "[00:00.05]",
            "[00:01.50]",
            "[00:02.123]",
            "[01:00.005]",
        ]
        assert lyrics.text_lines == [
            "Centisecond line",
            "Two decimals",
            "Three decimals",
            "Five milliseconds",
        ]
        assert lyrics.sylt == [
            ("Centisecond line", 50),
            ("Two decimals", 1500),
            ("Three decimals", 2123),
            ("Five milliseconds", 60005),
        ]


class TestSyltToLrc:
    """Unit tests for the SYLT to LRC timestamp formatter."""

    @pytest.mark.parametrize(
        "sylt, expected",
        [
            pytest.param([], "", id="no-sylt"),
            pytest.param(
                [("hello", 1000), ("world", 2000)],
                "[00:01.00] hello\n[00:02.00] world",
                id="basic-sylt-to-lrc",
            ),
            pytest.param(
                [("past a minute", 60_000)],
                "[01:00.00] past a minute",
                id="over-one-minute",
            ),
            pytest.param(
                [("centiseconds", 50)],
                "[00:00.05] centiseconds",
                id="centiseconds",
            ),
            pytest.param(
                [("millisecond precision is preserved", 2123)],
                "[00:02.123] millisecond precision is preserved",
                id="preserves-milliseconds",
            ),
            pytest.param(
                [("past ninety-nine minutes", 6_000_000)],
                "[100:00.00] past ninety-nine minutes",
                id="three-digit-minutes",
            ),
            pytest.param(
                [("two\nlines", 1000)],
                "[00:01.00] two lines",
                id="line-break-becomes-a-space",
            ),
            pytest.param(
                [("first", 1000), ("", 2000)],
                "[00:01.00] first\n[00:02.00] ",
                id="timed-blank-is-kept",
            ),
        ],
    )
    def test_sylt_to_lrc(self, sylt, expected):
        assert sylt_to_lrc(sylt) == expected

    def test_roundtrip_from_lrc(self):
        """LRC timestamps survive a ``sylt`` / ``sylt_to_lrc`` roundtrip."""
        lrc = "[00:00.05] first\n[01:30.50] second"

        assert sylt_to_lrc(Lyrics(lrc).sylt) == lrc

    def test_roundtrip_three_digit_minutes(self):
        """Timestamps past 99 minutes stay synced instead of turning plain."""
        lrc = "[100:00.00] very long track\n[100:01.50] second line"
        lyrics = Lyrics(lrc)

        assert lyrics.synced
        assert lyrics.sylt == [
            ("very long track", 6_000_000),
            ("second line", 6_001_500),
        ]
        assert sylt_to_lrc(lyrics.sylt) == lrc
