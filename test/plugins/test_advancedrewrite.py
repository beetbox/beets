"""Test the advancedrewrite plugin for various configurations."""

import pytest

from beets.test.helper import PluginTestHelper
from beets.ui import UserError


class TestAdvancedRewritePlugin(PluginTestHelper):
    plugin = "advancedrewrite"
    preload_plugin = False

    def test_simple_rewrite_example(self):
        with self.configure_plugin(
            [{"artist ODD EYE CIRCLE": "이달의 소녀 오드아이써클"}]
        ):
            item = self.add_item(
                artist="ODD EYE CIRCLE", albumartist="ODD EYE CIRCLE"
            )

            assert item.artist == "이달의 소녀 오드아이써클"

    def test_simple_rewrite_keeps_case_of_regex_escapes(self):
        with self.configure_plugin([{r"artist \D+$": "No digits"}]):
            matching_item = self.add_item(artist="ABBA")
            other_item = self.add_item(artist="1975")

            assert matching_item.artist == "No digits"
            assert other_item.artist == "1975"

    def test_list_field(self):
        with self.configure_plugin([{"genres rock": "techno"}]):
            item = self.add_item(genres=["rock", "pop"])

            assert item.genres == ["techno", "pop"]

    def test_advanced_rewrite_example(self):
        with self.configure_plugin(
            [
                {
                    "match": "mb_artistid:dec0f331-cb08-4c8e-9c9f-aeb1f0f6d88c year:..2022",  # noqa: E501
                    "replacements": {
                        "artist": "이달의 소녀 오드아이써클",
                        "artist_sort": "LOONA / ODD EYE CIRCLE",
                    },
                }
            ]
        ):
            item_a = self.add_item(
                artist="ODD EYE CIRCLE",
                artist_sort="ODD EYE CIRCLE",
                mb_artistid="dec0f331-cb08-4c8e-9c9f-aeb1f0f6d88c",
                year=2017,
            )
            item_b = self.add_item(
                artist="ODD EYE CIRCLE",
                artist_sort="ODD EYE CIRCLE",
                mb_artistid="dec0f331-cb08-4c8e-9c9f-aeb1f0f6d88c",
                year=2023,
            )

            # Assert that all replacements were applied to item_a
            assert item_a.artist == "이달의 소녀 오드아이써클"
            assert item_a.artist_sort == "LOONA / ODD EYE CIRCLE"
            assert item_a.albumartist_sort == "LOONA / ODD EYE CIRCLE"

            # Assert that no replacements were applied to item_b
            assert item_b.artist == "ODD EYE CIRCLE"

    def test_advanced_rewrite_example_with_multi_valued_field(self):
        with self.configure_plugin(
            [
                {
                    "match": "artist:배유빈 feat. 김미현",
                    "replacements": {"artists": ["유빈", "미미"]},
                }
            ]
        ):
            item = self.add_item(
                artist="배유빈 feat. 김미현", artists=["배유빈", "김미현"]
            )

            assert item.artists == ["유빈", "미미"]

    def test_fail_when_replacements_empty(self):
        with (
            pytest.raises(
                UserError,
                match="Advanced rewrites must have at least one replacement",
            ),
            self.configure_plugin([{"match": "artist:A", "replacements": {}}]),
        ):
            pass

    def test_fail_when_rewriting_single_valued_field_with_list(self):
        with (
            pytest.raises(
                UserError,
                match="Field artist is not a multi-valued field but a list was given: C, D",  # noqa: E501
            ),
            self.configure_plugin(
                [
                    {
                        "match": "artist:'A & B'",
                        "replacements": {"artist": ["C", "D"]},
                    }
                ]
            ),
        ):
            pass

    def test_combined_rewrite_example(self):
        with self.configure_plugin(
            [
                {"artist A": "B"},
                {"match": "album:'C'", "replacements": {"artist": "D"}},
            ]
        ):
            item = self.add_item(artist="A", albumartist="A")
            assert item.artist == "B"

            item = self.add_item(artist="C", albumartist="C", album="C")
            assert item.artist == "D"
