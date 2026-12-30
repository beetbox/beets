"""Tests for the 'bpm' plugin."""

from __future__ import annotations

from unittest import mock

from beetsplug.bpm import bpm


def test_bpm_normal_intervals() -> None:
    with (
        mock.patch("builtins.input", side_effect=["", "", ""]),
        mock.patch("time.time", side_effect=[100.0, 100.5, 101.0]),
    ):
        assert bpm(3) == 120.0


def test_bpm_early_exit_returns_zero() -> None:
    with mock.patch("builtins.input", side_effect=["", "q"]):
        assert bpm(3) == 0.0


def test_bpm_zero_interval_ignored() -> None:
    with (
        mock.patch("builtins.input", side_effect=["", "", ""]),
        mock.patch("time.time", side_effect=[100.0, 100.0, 100.5]),
    ):
        assert bpm(3) == 120.0


def test_bpm_all_zero_intervals_returns_zero() -> None:
    with (
        mock.patch("builtins.input", side_effect=["", "", ""]),
        mock.patch("time.time", return_value=100.0),
    ):
        assert bpm(3) == 0.0


def test_bpm_clock_starting_at_zero() -> None:
    with (
        mock.patch("builtins.input", side_effect=["", ""]),
        mock.patch("time.time", side_effect=[0.0, 0.5]),
    ):
        assert bpm(2) == 120.0
