"""Tests for the mpdupdate plugin."""

from unittest import mock

from beets.test.helper import PluginTestCase
from beetsplug.mpdupdate import MPDUpdatePlugin


class MPDUpdateTest(PluginTestCase):
    plugin = "mpdupdate"

    def test_closes_socket_on_invalid_greeting(self):
        fake_sock = mock.Mock()
        fake_sock.readline.return_value = b"NOT MPD\n"

        with mock.patch("beetsplug.mpdupdate.BufferedSocket", return_value=fake_sock):
            plugin = MPDUpdatePlugin()
            plugin.update_mpd("localhost", 6600)

        fake_sock.close.assert_called_once()
        fake_sock.send.assert_not_called()
