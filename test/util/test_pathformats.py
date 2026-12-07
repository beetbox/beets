import pytest
from confuse import ConfigTypeError

from beets.util.pathformats import get_path_formats

DEFAULT = "$albumartist/$album%aunique{}/$track $title"
SINGLETON = "Non-Album/$artist/$title"
COMP = "Compilations/$album%aunique{}/$track $title"


def test_get_path_formats(config):
    """Ensure the function prepends custom and preserves defaults."""
    # override the default 'singleton' path and add a new one
    config["paths"].set({"singleton": "bar", "new": "hello"})

    assert get_path_formats(config["paths"]) == [
        ("singleton:true", "bar"),
        ("new", "hello"),
        # defaults
        ("default", DEFAULT),
        ("comp:true", COMP),
    ]


def test_get_path_formats_list_keeps_order(config):
    """A list of path formats is used in list order, before the defaults."""
    config["paths"].set(
        [
            {"query": "genre:jazz label:blue", "template": "blue"},
            {"query": "genre:jazz", "template": "jazz"},
        ]
    )

    assert get_path_formats(config["paths"]) == [
        ("genre:jazz label:blue", "blue"),
        ("genre:jazz", "jazz"),
        # defaults
        ("default", DEFAULT),
        ("singleton:true", SINGLETON),
        ("comp:true", COMP),
    ]


def test_get_path_formats_list_overrides_defaults(config):
    """Special keys in a list replace the corresponding defaults."""
    config["paths"].set(
        [
            {"query": "singleton", "template": "singles"},
            {"query": "default", "template": "albums"},
        ]
    )

    assert get_path_formats(config["paths"]) == [
        ("singleton:true", "singles"),
        ("default", "albums"),
        ("comp:true", COMP),
    ]


@pytest.mark.parametrize(
    "paths",
    [
        ["genre:jazz"],
        [{"query": "genre:jazz"}],
        [{"query": "genre:jazz", "template": "jazz", "extra": "x"}],
        "genre:jazz",
    ],
)
def test_get_path_formats_invalid(config, paths):
    config["paths"].set(paths)

    with pytest.raises(ConfigTypeError):
        get_path_formats(config["paths"])
