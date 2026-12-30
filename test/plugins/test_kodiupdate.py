"""Tests for the kodiupdate plugin."""

from unittest.mock import Mock, patch

from beets.test.helper import PluginTestCase
from beetsplug.kodiupdate import KodiUpdate


class KodiUpdateTest(PluginTestCase):
    plugin = "kodiupdate"

    def _run_update(self, instances, payloads):
        self.config["kodi"] = instances
        plugin = KodiUpdate()
        responses = []
        for payload in payloads:
            resp = Mock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = payload
            responses.append(resp)

        with (
            patch(
                "beetsplug.kodiupdate.update_kodi", side_effect=responses
            ) as mock_update,
            patch.object(plugin._log, "warning") as mock_warning,
            patch.object(plugin._log, "info") as mock_info,
        ):
            plugin.update(self.lib)

        return mock_update, mock_warning, mock_info

    def test_non_dict_json_logs_warning_and_continues(self):
        instances = [
            {"host": "kodi1", "port": 8080, "user": "u", "pwd": "p"},
            {"host": "kodi2", "port": 8080, "user": "u", "pwd": "p"},
        ]
        for payload in (None, [], "error", 123):
            mock_update, mock_warning, mock_info = self._run_update(
                instances, [payload, {"result": "OK"}]
            )
            assert mock_update.call_count == 2
            mock_warning.assert_called_once_with(
                "Kodi update failed: JSON response was {0!r}", payload
            )
            mock_info.assert_any_call(
                "Kodi update triggered for {}:{}", "kodi2", 8080
            )

    def test_error_dict_json_logs_warning(self):
        instances = [{"host": "kodi1", "port": 8080, "user": "u", "pwd": "p"}]
        payload = {"error": {"code": -32600, "message": "Invalid Request"}}
        _, mock_warning, _ = self._run_update(instances, [payload])
        mock_warning.assert_called_once_with(
            "Kodi update failed: JSON response was {0!r}", payload
        )

    def test_ok_dict_json_logs_success(self):
        instances = [{"host": "kodi1", "port": 8080, "user": "u", "pwd": "p"}]
        _, mock_warning, mock_info = self._run_update(
            instances, [{"result": "OK"}]
        )
        mock_warning.assert_not_called()
        mock_info.assert_any_call(
            "Kodi update triggered for {}:{}", "kodi1", 8080
        )
