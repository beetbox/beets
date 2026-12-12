from __future__ import annotations

import re
from contextlib import suppress
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from beets.util import unique_list

if TYPE_CHECKING:
    from collections.abc import Iterable

    from beets.library import Item

INSTRUMENTAL_LYRICS = "[Instrumental]"
BACKEND_NAMES = {"genius", "musixmatch", "lrclib", "tekstowo"}


def sylt_to_lrc(sylt: Iterable[tuple[str, int]]) -> str:
    """Format SYLT ``(text, milliseconds)`` pairs as LRC lines.

    Preserve millisecond precision when hundredths are not sufficient, and
    turn line breaks inside an entry into spaces.
    """
    lines = []
    for text, milliseconds in sylt:
        minutes, remainder = divmod(milliseconds, 60_000)
        seconds, milliseconds = divmod(remainder, 1000)
        fraction = (
            f"{milliseconds:03d}"
            if milliseconds % 10
            else f"{milliseconds // 10:02d}"
        )
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
        lines.append(f"[{minutes:02d}:{seconds:02d}.{fraction}] {text}")

    return "\n".join(lines)


@dataclass
class Lyrics:
    """Represent lyrics text together with structured source metadata.

    This value object keeps the canonical lyrics body, optional provenance, and
    optional instrumental and translation metadata synchronized across fetching,
    translation, and persistence.
    """

    ORIGINAL_PAT = re.compile(r"[^\n]+ / ")
    TRANSLATION_PAT = re.compile(r" / [^\n]+")
    #: LRC timestamps, whose minutes may run past two digits, and their text.
    LINE_PARTS_PAT = re.compile(r"^(\[\d{2,}:\d{2}\.\d{2,3}\]|) *(.*)$")
    LRC_TIMESTAMP_PAT = re.compile(r"\[(\d{2,}):(\d{2})\.(\d{2,3})\]")

    text: str
    backend: str | None = None
    url: str | None = None
    instrumental: bool = False
    language: str | None = None
    translation_language: str | None = None
    translations: list[str] = field(default_factory=list)

    def handle_instrumental(self) -> None:
        """Track instrumental matches without storing marker text as lyrics."""
        if self.text == INSTRUMENTAL_LYRICS:
            self.instrumental = True
            self.text = ""

    def __post_init__(self) -> None:
        """Normalize lyrics metadata and infer missing language information."""
        self.handle_instrumental()

        try:
            import langdetect
        except ImportError:
            return

        # Set seed to 0 for deterministic results
        langdetect.DetectorFactory.seed = 0

        if not self.text:
            return

        if not self.language:
            with suppress(langdetect.LangDetectException):
                self.language = langdetect.detect(self.original_text).upper()

        if not self.translation_language:
            all_lines = self.text.splitlines()
            lines_with_delimiter_count = sum(
                1 for ln in all_lines if " / " in ln
            )
            if lines_with_delimiter_count >= len(all_lines) / 2:
                # we are confident we are dealing with translations
                with suppress(langdetect.LangDetectException):
                    self.translation_language = langdetect.detect(
                        self.ORIGINAL_PAT.sub("", self.text)
                    ).upper()

    @classmethod
    def from_legacy_text(cls, text: str) -> Lyrics:
        """Build lyrics from legacy text that may include an inline source."""
        data: dict[str, Any] = {}
        data["text"], *suffix = text.split("\n\nSource: ")
        if suffix:
            url = suffix[0].strip()
            url_root = urlparse(url).netloc.removeprefix("www.").split(".")[0]
            data.update(
                url=url,
                backend=url_root if url_root in BACKEND_NAMES else "google",
            )

        return cls(**data)

    @classmethod
    def from_item(cls, item: Item) -> Lyrics:
        """Build lyrics from an item's canonical text and flexible metadata."""
        data: dict[str, Any] = {}
        for key in (
            "backend",
            "url",
            "instrumental",
            "language",
            "translation_language",
        ):
            data[key] = item.get(f"lyrics_{key}", with_album=False)

        # ``item.lyrics`` is ``None`` for a track without stored lyrics.
        return cls(text=item.lyrics or "", **data)

    @cached_property
    def original_text(self) -> str:
        """Return the original text without translations."""
        # Remove translations from the lyrics text.
        return self.TRANSLATION_PAT.sub("", self.text).strip()

    @cached_property
    def _split_lines(self) -> list[tuple[str, str]]:
        """Split lyrics into timestamp/text pairs for line-wise processing.

        Timestamps, when present, are kept separate so callers can translate or
        normalize text without losing synced timing information.
        """
        return [
            (m[1], m[2]) if (m := self.LINE_PARTS_PAT.match(line)) else ("", "")
            for line in self.text.splitlines()
        ]

    @cached_property
    def timestamps(self) -> list[str]:
        """Return per-line timestamp prefixes from the lyrics text."""
        return [ts for ts, _ in self._split_lines]

    @cached_property
    def text_lines(self) -> list[str]:
        """Return per-line lyric text with timestamps removed."""
        return [ln for _, ln in self._split_lines]

    @cached_property
    def sylt(self) -> list[tuple[str, int]]:
        """Return SYLT-format (text, milliseconds) pairs from LRC timestamps.

        Converts each LRC-timestamped line into a ``(text, milliseconds)``
        tuple as expected by the ID3v2 SYLT frame.  Lines without a timestamp
        (e.g. blank separator lines) are omitted.
        """
        result: list[tuple[str, int]] = []
        for ts, text in self._split_lines:
            if not ts:
                continue
            ts_m = self.LRC_TIMESTAMP_PAT.match(ts)
            if ts_m:
                m, s = map(int, ts_m.groups()[:2])
                frac = ts_m.group(3)
                ms = (m * 60 + s) * 1000 + int(frac.ljust(3, "0"))
                result.append((text, ms))
        return result

    @property
    def synced(self) -> bool:
        """Return whether the lyrics contain synced timestamp markers."""
        return any(self.timestamps)

    @property
    def translated(self) -> bool:
        """Return whether translation metadata is available."""
        return bool(self.translation_language)

    @property
    def full_text(self) -> str:
        """Return canonical text with translations merged when available."""
        if not self.translations:
            return self.text

        text_pairs = list(zip(self.text_lines, self.translations))

        # only add the separator for non-empty and differing translations
        texts = [" / ".join(unique_list(filter(None, p))) for p in text_pairs]
        # only add the space between non-empty timestamps and texts
        return "\n".join(
            " ".join(filter(None, p)) for p in zip(self.timestamps, texts)
        )
