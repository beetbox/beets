"""Miscellaneous utility functions."""

from __future__ import annotations

import contextvars
import errno
import fnmatch
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import traceback
import unicodedata
from collections import Counter
from collections.abc import Sequence
from contextlib import suppress
from copy import deepcopy
from enum import Enum
from functools import cache, cached_property, partial
from importlib import import_module
from multiprocessing.pool import ThreadPool
from pathlib import Path
from re import Pattern
from typing import (
    TYPE_CHECKING,
    Any,
    AnyStr,
    ClassVar,
    Generic,
    Literal,
    NamedTuple,
    Self,
    TypeVar,
    cast,
    overload,
)

import confuse
from confuse import Optional
from unidecode import unidecode

import beets
from beets.exceptions import UserError
from beets.util import hidden
from beets.util.deprecation import deprecate_for_maintainers

if TYPE_CHECKING:
    import optparse
    from collections.abc import Callable, Iterable, Iterator
    from logging import Logger

    from beets.importer import Action, ImportSession, ImportTask
    from beets.library import Item

MAX_FILENAME_LENGTH = 200
WINDOWS_MAGIC_PREFIX = "\\\\?\\"
T = TypeVar("T")
AnyPath = TypeVar("AnyPath", str, bytes, Path)
StrPath = str | Path
PathLike = StrPath | bytes
Replacements = Sequence[tuple[Pattern[str], str]]

# Here for now to allow for a easy replace later on
# once we can move to a PathLike (mainly used in importer)
PathBytes = bytes


class HumanReadableError(Exception):
    """An Exception that can include a human-readable error message to
    be logged without a traceback. Can preserve a traceback for
    debugging purposes as well.

    Has at least two fields: `reason`, the underlying exception or a
    string describing the problem; and `verb`, the action being
    performed during the error.

    If `tb` is provided, it is a string containing a traceback for the
    associated exception. (Note that this is not necessary in Python 3.x
    and should be removed when we make the transition.)
    """

    error_kind = "Error"  # Human-readable description of error type.

    def __init__(
        self, reason: str | Exception, verb: str, tb: str | None = None
    ) -> None:
        self.reason = reason
        self.verb = verb
        self.tb = tb
        super().__init__(self.get_message())

    def _gerund(self) -> str:
        """Generate a (likely) gerund form of the English verb."""
        if " " in self.verb:
            return self.verb
        gerund = self.verb[:-1] if self.verb.endswith("e") else self.verb
        gerund += "ing"
        return gerund

    def _reasonstr(self) -> str:
        """Get the reason as a string."""
        if isinstance(self.reason, str):
            return self.reason
        if isinstance(self.reason, bytes):
            return self.reason.decode("utf-8", "ignore")
        if isinstance(self.reason, OSError):  # i.e., EnvironmentError
            return self.reason.strerror or str(self.reason)
        return f'"{self.reason}"'

    def get_message(self) -> str:
        """Create the human-readable description of the error, sans
        introduction.
        """
        raise NotImplementedError

    def log(self, logger: Logger) -> None:
        """Log to the provided `logger` a human-readable message as an
        error and a verbose traceback as a debug message.
        """
        if self.tb:
            logger.debug(self.tb)
        logger.error("{0.error_kind}: {0.args[0]}", self)


class FilesystemError(HumanReadableError):
    """An error that occurred while performing a filesystem manipulation
    via a function in this module. The `paths` field is a sequence of
    pathnames involved in the operation.
    """

    paths: Sequence[PathLike]

    def __init__(
        self,
        reason: str | Exception,
        verb: str,
        paths: Sequence[PathLike],
        tb: str | None = None,
    ) -> None:
        self.paths = paths
        super().__init__(reason, verb, tb)

    def get_message(self) -> str:
        # Use a nicer English phrasing for some specific verbs.
        if self.verb in ("move", "copy", "rename"):
            clause = (
                f"while {self._gerund()} {displayable_path(self.paths[0])} to"
                f" {displayable_path(self.paths[1])}"
            )
        elif self.verb in ("delete", "write", "create", "read"):
            clause = f"while {self._gerund()} {displayable_path(self.paths[0])}"
        else:
            clause = (
                f"during {self.verb} of paths"
                f" {', '.join(displayable_path(p) for p in self.paths)}"
            )

        return f"{self._reasonstr()} {clause}"


class MoveOperation(Enum):
    """The file operations that e.g. various move functions can carry out."""

    MOVE = 0
    COPY = 1
    LINK = 2
    HARDLINK = 3
    REFLINK = 4
    REFLINK_AUTO = 5


class PromptChoice(NamedTuple):
    short: str
    long: str
    callback: Callable[[ImportSession, ImportTask], Action | None] | None


@overload
def normpath(path: Path) -> Path: ...
@overload
def normpath(path: str | bytes) -> bytes: ...
def normpath(path: PathLike | Path) -> bytes | Path:
    """Provide the canonical form of the path suitable for storing in
    the database.
    """
    # TODO: use path.expanduser().resolve() once beets.util.pathutils are
    # migrated to pathlib. Path.resolve() expands Windows paths like
    # RUNNER~1 -> runneradmin, while os utils do not. We're keeping legacy
    # logic temporarily for consistency with paths stored in the db.
    str_path = os.fsdecode(path)
    str_path = os.path.normpath(os.path.abspath(os.path.expanduser(str_path)))
    if isinstance(path, Path):
        return Path(str_path)
    return bytestring_path(str_path)


def ancestry(path: AnyStr) -> list[AnyStr]:
    """Return a list consisting of path's parent directory, its
    grandparent, and so on. For instance:

       >>> ancestry(b'/a/b/c')
       ['/', '/a', '/a/b']

    The argument should *not* be the result of a call to `syspath`.
    """
    out: list[AnyStr] = []
    last_path = None
    while path:
        path = os.path.dirname(path)

        if path == last_path:
            break
        last_path = path

        if path:
            # don't yield ''
            out.insert(0, path)
    return out


def sorted_walk(
    path: AnyStr,
    ignore: Sequence[AnyStr] = (),
    ignore_hidden: bool = False,
    logger: Logger | None = None,
) -> Iterator[tuple[AnyStr, Sequence[AnyStr], Sequence[AnyStr]]]:
    """Like `os.walk`, but yields things in case-insensitive sorted,
    breadth-first order.  Directory and file names matching any glob
    pattern in `ignore` are skipped. If `logger` is provided, then
    warning messages are logged there when a directory cannot be listed.
    """
    # Get all the directories and files at this level.
    try:
        contents = os.listdir(path)
    except OSError:
        if logger:
            logger.warning(
                "could not list directory {}",
                displayable_path(path),
                exc_info=True,
            )
        return
    dirs = []
    files = []
    for base in contents:
        # Skip ignored filenames.
        skip = False
        for pat in ignore:
            if fnmatch.fnmatch(base, pat):
                if logger:
                    logger.debug(
                        "ignoring '{}' due to ignore rule '{}'", base, pat
                    )
                skip = True
                break
        if skip:
            continue

        # Add to output as either a file or a directory.
        cur = os.path.join(path, base)
        if (ignore_hidden and not hidden.is_hidden(cur)) or not ignore_hidden:
            if os.path.isdir(syspath(cur)):
                dirs.append(base)
            else:
                files.append(base)

    # Sort lists (case-insensitive) and yield the current level.
    sort_key = path.__class__.lower
    dirs.sort(key=sort_key)
    files.sort(key=sort_key)
    yield (path, dirs, files)

    # Recurse into directories.
    for base in dirs:
        cur = os.path.join(path, base)
        yield from sorted_walk(cur, ignore, ignore_hidden, logger)


def path_as_posix(path: bytes) -> bytes:
    """Return the string representation of the path with forward (/)
    slashes.
    """
    return path.replace(os.fsencode(os.path.sep), b"/")


def mkdirall(path: AnyStr | Path) -> None:
    """Make all the enclosing directories of path (like mkdir -p on the
    parent).
    """
    if isinstance(path, Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        return

    for ancestor in ancestry(path):
        if not os.path.isdir(syspath(ancestor)):
            try:
                os.mkdir(syspath(ancestor))
            except OSError as exc:
                raise FilesystemError(
                    exc, "create", (ancestor,), traceback.format_exc()
                )


def fnmatch_all(names: Sequence[bytes], patterns: Sequence[bytes]) -> bool:
    """Determine whether all strings in `names` match at least one of
    the `patterns`, which should be shell glob expressions.
    """
    for name in names:
        matches = False
        for pattern in patterns:
            matches = fnmatch.fnmatch(name, pattern)
            if matches:
                break
        if not matches:
            return False
    return True


def prune_dirs(
    path: PathLike,
    root: PathLike | None = None,
    clutter: Sequence[str] = (".DS_Store", "Thumbs.db"),
) -> None:
    """If path is an empty directory, then remove it. Recursively remove
    path's ancestry up to root (which is never removed) where there are
    empty directories. If path is not contained in root, then nothing is
    removed. Glob patterns in clutter are ignored when determining
    emptiness. If root is not provided, then only path may be removed
    (i.e., no recursive removal).
    """
    path = Path(os.fsdecode(normpath(path)))
    root = Path(os.fsdecode(normpath(root))) if root else None
    ancestors = list(reversed(path.parents))

    if root is None:
        # Only remove the top directory.
        ancestors = []
    elif root in ancestors:
        # Only remove directories below the root_bytes.
        ancestors = ancestors[ancestors.index(root) + 1 :]
    else:
        # Remove nothing.
        return

    bytes_clutter = [bytestring_path(c) for c in clutter]

    # Traverse upward from path.
    ancestors.append(path)
    ancestors.reverse()
    for directory in ancestors:
        str_directory = syspath(directory)
        if not os.path.exists(directory):
            # Directory gone already.
            continue
        match_paths = [bytestring_path(d) for d in os.listdir(str_directory)]
        try:
            if fnmatch_all(match_paths, bytes_clutter):
                # Directory contains only clutter (or nothing).
                shutil.rmtree(str_directory)
            else:
                break
        except OSError:
            break


def components(path: AnyStr) -> list[AnyStr]:
    """Return a list of the path components in path. For instance:

       >>> components(b'/a/b/c')
       ['a', 'b', 'c']

    The argument should *not* be the result of a call to `syspath`.
    """
    comps = []
    ances = ancestry(path)
    for anc in ances:
        comp = os.path.basename(anc)
        if comp:
            comps.append(comp)
        else:  # root
            comps.append(anc)

    last = os.path.basename(path)
    if last:
        comps.append(last)

    return comps


def bytestring_path(path: PathLike) -> bytes:
    """Given a path, which is either a bytes or a unicode, returns a str
    path (ensuring that we never deal with Unicode pathnames). Path should be
    bytes but has safeguards for strings to be converted.
    """
    # Pass through bytestrings.
    if isinstance(path, bytes):
        return path

    str_path = str(path)

    # On Windows, remove the magic prefix added by `syspath`. This makes
    # ``bytestring_path(syspath(X)) == X``, i.e., we can safely
    # round-trip through `syspath`.
    if os.path.__name__ == "ntpath" and str_path.startswith(
        WINDOWS_MAGIC_PREFIX
    ):
        str_path = str_path[len(WINDOWS_MAGIC_PREFIX) :]

    return os.fsencode(str_path)


PATH_SEP: bytes = bytestring_path(os.sep)


def displayable_path(
    path: PathLike | Iterable[PathLike], separator: str = "; "
) -> str:
    """Attempts to decode a bytestring path to a unicode object for the
    purpose of displaying it to the user. If the `path` argument is an
    iterable, the elements are joined with `separator`.
    """

    if isinstance(path, (Path, str, bytes)):
        return os.fsdecode(path)

    return separator.join(displayable_path(p) for p in path)


def syspath(path: PathLike) -> str:
    """Convert a path for use by the operating system. In particular,
    paths on Windows must receive a magic prefix and must be converted
    to Unicode before they are sent to the OS.
    """
    str_path = os.fsdecode(path)
    # Don't do anything if we're not on windows
    if os.path.__name__ != "ntpath":
        return str_path

    # Add the magic prefix if it isn't already there.
    # https://msdn.microsoft.com/en-us/library/windows/desktop/aa365247.aspx
    if not str_path.startswith(WINDOWS_MAGIC_PREFIX):
        if str_path.startswith("\\\\"):
            # UNC path. Final path should look like \\?\UNC\...
            str_path = f"UNC{str_path[1:]}"
        str_path = f"{WINDOWS_MAGIC_PREFIX}{str_path}"

    return str_path


def samefile(p1: PathLike, p2: PathLike) -> bool:
    """Safer equality for paths."""
    if p1 == p2:
        return True
    with suppress(OSError):
        return os.path.samefile(syspath(p1), syspath(p2))

    return False


def remove(path: PathLike, soft: bool = True) -> None:
    """Remove the file. If `soft`, then no error will be raised if the
    file does not exist.
    """
    str_path = syspath(path)
    if not str_path or (soft and not os.path.exists(str_path)):
        return
    try:
        os.remove(str_path)
    except OSError as exc:
        raise FilesystemError(
            exc, "delete", (str_path,), traceback.format_exc()
        )


def copy(path: PathLike, dest: PathLike, replace: bool = False) -> None:
    """Copy a plain file. Permissions are not copied. If `dest` already
    exists, raises a FilesystemError unless `replace` is True. Has no
    effect if `path` is the same as `dest`. Paths are translated to
    system paths before the syscall.
    """
    if samefile(path, dest):
        return
    str_path = syspath(path)
    str_dest = syspath(dest)
    if not replace and os.path.exists(str_dest):
        raise FilesystemError("file exists", "copy", (str_path, str_dest))
    try:
        shutil.copyfile(str_path, str_dest)
    except OSError as exc:
        raise FilesystemError(
            exc, "copy", (str_path, str_dest), traceback.format_exc()
        )


def move(path: PathLike, dest: PathLike, replace: bool = False) -> None:
    """Rename a file. `dest` may not be a directory. If `dest` already
    exists, raises an OSError unless `replace` is True. Has no effect if
    `path` is the same as `dest`. Paths are translated to system paths.
    """
    if os.path.isdir(syspath(path)):
        raise FilesystemError("source is directory", "move", (path, dest))
    if os.path.isdir(syspath(dest)):
        raise FilesystemError("destination is directory", "move", (path, dest))
    if samefile(path, dest):
        return
    if os.path.exists(syspath(dest)) and not replace:
        raise FilesystemError("file exists", "rename", (path, dest))

    # First, try renaming the file.
    try:
        os.replace(syspath(path), syspath(dest))
    except OSError:
        # Copy the file to a temporary destination.
        basename = os.path.basename(bytestring_path(dest))
        dirname = os.path.dirname(bytestring_path(dest))
        tempfile_prefix = beets.config["tempfile_prefix"].get(Optional(str))
        if tempfile_prefix is None:
            tempfile_prefix = "."
        with (
            tempfile.NamedTemporaryFile(
                suffix=".beets",
                prefix=f"{tempfile_prefix}{os.fsdecode(basename)}.",
                dir=syspath(dirname),
                delete=False,
            ) as tmp,
            open(syspath(path), "rb") as f,
        ):
            shutil.copyfileobj(f, tmp)

        # Ignore errors because it doesn't matter too much.  We may be on a
        # filesystem that doesn't support this.
        with suppress(OSError):
            # Copy file metadata
            shutil.copystat(syspath(path), tmp.name)

        # Move the copied file into place.
        tmp_filename = tmp.name
        try:
            os.replace(tmp_filename, syspath(dest))
            tmp_filename = ""
            os.remove(syspath(path))
        except OSError as exc:
            raise FilesystemError(
                exc, "move", (path, dest), traceback.format_exc()
            )
        finally:
            if tmp_filename:
                os.remove(tmp_filename)


def link(path: PathLike, dest: PathLike, replace: bool = False) -> None:
    """Create a symbolic link from path to `dest`. Raises an OSError if
    `dest` already exists, unless `replace` is True. Does nothing if
    `path` == `dest`.
    """
    if samefile(path, dest):
        return

    if os.path.exists(syspath(dest)) and not replace:
        raise FilesystemError("file exists", "rename", (path, dest))
    try:
        os.symlink(syspath(path), syspath(dest))
    except NotImplementedError:
        # raised on python >= 3.2 and Windows versions before Vista
        raise FilesystemError(
            "OS does not support symbolic links.",
            "link",
            (path, dest),
            traceback.format_exc(),
        )
    except OSError as exc:
        raise FilesystemError(exc, "link", (path, dest), traceback.format_exc())


def hardlink(path: PathLike, dest: PathLike, replace: bool = False) -> None:
    """Create a hard link from path to `dest`. Raises an OSError if
    `dest` already exists, unless `replace` is True. Does nothing if
    `path` == `dest`.
    """
    if samefile(path, dest):
        return

    # Dereference symlinks, expand "~", and convert relative paths to absolute
    origin_path = Path(os.fsdecode(path)).expanduser().resolve()
    dest_path = Path(os.fsdecode(dest)).expanduser().resolve()

    if dest_path.exists() and not replace:
        raise FilesystemError("file exists", "rename", (path, dest))
    try:
        dest_path.hardlink_to(origin_path)
    except NotImplementedError:
        raise FilesystemError(
            "OS does not support hard links.",
            "link",
            (path, dest),
            traceback.format_exc(),
        )
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            raise FilesystemError(
                "Cannot hard link across devices.",
                "link",
                (path, dest),
                traceback.format_exc(),
            )
        raise FilesystemError(exc, "link", (path, dest), traceback.format_exc())


def reflink(
    path: PathLike,
    dest: PathLike,
    replace: bool = False,
    fallback: bool = False,
) -> None:
    """Create a reflink from `dest` to `path`.

    Raise an `OSError` if `dest` already exists, unless `replace` is
    True. If `path` == `dest`, then do nothing.

    If `fallback` is enabled, ignore errors and copy the file instead.
    Otherwise, errors are re-raised as FilesystemError with an explanation.
    """
    if samefile(path, dest):
        return None

    if os.path.exists(syspath(dest)) and not replace:
        raise FilesystemError("target exists", "rename", (path, dest))

    if fallback:
        with suppress(Exception):
            return import_module("reflink").reflink(path, dest)
        return copy(path, dest, replace)

    try:
        import_module("reflink").reflink(path, dest)
    except (ImportError, OSError):
        raise
    except Exception as exc:
        msg = {
            "EXDEV": "Cannot reflink across devices",
            "EOPNOTSUPP": "Device does not support reflinks",
        }.get(str(exc), "OS does not support reflinks")

        raise FilesystemError(
            msg, "reflink", (path, dest), traceback.format_exc()
        ) from exc


def unique_path(path: AnyStr) -> AnyStr:
    """Returns a version of ``path`` that does not exist on the
    filesystem. Specifically, if ``path` itself already exists, then
    something unique is appended to the path.
    """
    if not os.path.exists(syspath(path)):
        return path

    byte_path = os.fsencode(path)
    base, ext = os.path.splitext(byte_path)
    match = re.search(rb"\.(\d+)$", base)
    if match:
        num = int(match.group(1))
        base = base[: match.start()]
    else:
        num = 0
    while True:
        num += 1
        suffix = f".{num}".encode() + ext
        new_path = base + suffix
        if not os.path.exists(new_path):
            if not isinstance(path, bytes):
                return os.fsdecode(new_path)
            return new_path


# Note: The Windows "reserved characters" are, of course, allowed on
# Unix. They are forbidden here because they cause problems on Samba
# shares, which are sufficiently common as to cause frequent problems.
# https://msdn.microsoft.com/en-us/library/windows/desktop/aa365247.aspx
CHAR_REPLACE = [
    (re.compile(r"[\\/]"), "_"),  # / and \ -- forbidden everywhere.
    (re.compile(r"^\."), "_"),  # Leading dot (hidden files on Unix).
    (re.compile(r"[\x00-\x1f]"), ""),  # Control characters.
    (re.compile(r'[<>:"\?\*\|]'), "_"),  # Windows "reserved characters".
    (re.compile(r"\.$"), "_"),  # Trailing dots.
    (re.compile(r"\s+$"), ""),  # Trailing whitespace.
]


def get_empty_component_replace() -> Callable[[str], str] | None:
    """Return a callable filling in empty path components, if configured.

    Every empty component is filled, including a leading one and a path that
    is empty altogether. Both the native and the alternative separator are
    recognised, since path templates are written with forward slashes
    regardless of the platform.
    """
    replacement: str | Literal[False] | None = beets.config[
        "empty_component_replace"
    ].get(confuse.OneOf([confuse.Choice([False, None]), confuse.String()]))
    if not replacement:
        return None

    seps = "".join(re.escape(s) for s in (os.sep, os.altsep) if s)

    return partial(
        re.compile(rf"(?:^|(?<=[{seps}]))(?=[{seps}]|$)").sub, replacement
    )


def sanitize_path(path: str, replacements: Replacements | None = None) -> str:
    """Takes a path (as a Unicode string) and makes sure that it is
    legal. Returns a new path. Only works with fragments; won't work
    reliably on Windows when a path begins with a drive letter. Path
    separators (including altsep!) should already be cleaned from the
    path components. If replacements is specified, it is used *instead*
    of the default set of replacements; it must be a list of (compiled
    regex, replacement string) pairs.
    """
    if replace_empty := get_empty_component_replace():
        path = replace_empty(path)

    replacements = replacements or CHAR_REPLACE
    comps = components(path)
    if not comps:
        return ""
    for i, comp in enumerate(comps):
        for regex, repl in replacements:
            comp = regex.sub(repl, comp)
        comps[i] = comp
    return os.path.join(*comps)


def truncate_str(s: str, length: int) -> str:
    """Truncate the string to the given byte length.

    If we end up truncating a unicode character in the middle (rendering it invalid),
    it is removed:

    >>> s = "🎹🎶"  # 8 bytes
    >>> truncate_str(s, 6)
    '🎹'
    """
    return os.fsencode(s)[:length].decode(sys.getfilesystemencoding(), "ignore")


def truncate_path(str_path: str) -> str:
    """Truncate each path part to a legal length preserving the extension."""
    max_length = get_max_filename_length()
    path = Path(str_path)
    parent_parts = [truncate_str(p, max_length) for p in path.parts[:-1]]
    stem = truncate_str(path.stem, max_length - len(path.suffix))
    return f"{Path(*parent_parts, stem)}{path.suffix}"


def _legalize_stage(
    path: str, replacements: Replacements | None, extension: str
) -> tuple[str, bool]:
    """Perform a single round of path legalization steps
    1. sanitation/replacement
    2. appending the extension
    3. truncation.

    Return the path and whether truncation was required.
    """
    # Perform an initial sanitization including user replacements.
    path = sanitize_path(path, replacements)

    # Preserve extension.
    path += extension.lower()

    # Truncate too-long components.
    pre_truncate_path = path
    path = truncate_path(path)

    return path, path != pre_truncate_path


def legalize_path(
    path: str, replacements: Replacements | None, extension: str
) -> tuple[str, bool]:
    """Given a path-like Unicode string, produce a legal path. Return the path
    and a flag indicating whether some replacements had to be ignored (see
    below).

    This function uses `_legalize_stage` function to legalize the path, see its
    documentation for the details of what this involves. It is called up to
    three times in case truncation conflicts with replacements (as can happen
    when truncation creates whitespace at the end of the string, for example).

    The limited number of iterations avoids the possibility of an infinite loop
    of sanitation and truncation operations, which could be caused by
    replacement rules that make the string longer.

    The flag returned from this function indicates that the path has to be
    truncated twice (indicating that replacements made the string longer again
    after it was truncated); the application should probably log some sort of
    warning.
    """
    suffix = as_string(extension)

    first_stage, _ = os.path.splitext(
        _legalize_stage(path, replacements, suffix)[0]
    )

    # Re-sanitize following truncation (including user replacements).
    second_stage, truncated = _legalize_stage(first_stage, replacements, suffix)

    if not truncated:
        return second_stage, False

    # If the path was truncated, discard user replacements
    # and run through one last legalization stage.
    return _legalize_stage(first_stage, None, suffix)[0], True


def str2bool(value: str) -> bool:
    """Returns a boolean reflecting a human-entered string."""
    return value.lower() in ("yes", "1", "true", "t", "y")


def as_string(value: Any) -> str:
    """Convert a value to a Unicode object for matching with a query.
    None becomes the empty string. Bytestrings are silently decoded.
    """
    if value is None:
        return ""
    if isinstance(value, memoryview):
        return bytes(value).decode("utf-8", "ignore")
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore")
    return str(value)


def plurality(objs: Iterable[T]) -> tuple[T, int]:
    """Given a sequence of hashble objects, returns the object that
    is most common in the set and the its number of appearance. The
    sequence must contain at least one object.
    """
    c = Counter(objs)
    if not c:
        raise ValueError("sequence must be non-empty")
    return c.most_common(1)[0]


def get_most_common_tags(items: Sequence[Item]) -> Likelies:
    """Extract the most common value for each field given a list of items."""
    assert items  # Must be nonempty.

    likelies = {}
    fields = [
        "artist",
        "album",
        "albumartist",
        "year",
        "disctotal",
        "mb_albumid",
        "label",
        "barcode",
        "catalognum",
        "country",
        "media",
        "albumdisambig",
        "data_source",
    ]
    for field in fields:
        values = [item.get(field) for item in items if item]
        likelies[field], _ = plurality(values)

    # If there's an album artist consensus, use this for the artist.
    if len({i.albumartist for i in items}) == 1 and likelies["albumartist"]:
        likelies["artist"] = likelies["albumartist"]

    return Likelies(likelies)


# stdout and stderr as bytes
class CommandOutput(NamedTuple):
    stdout: bytes
    stderr: bytes


def command_output(
    cmd: Sequence[str] | Sequence[bytes], shell: bool = False
) -> CommandOutput:
    """Runs the command and returns its output after it has exited.

    Returns a CommandOutput. The attributes ``stdout`` and ``stderr`` contain
    byte strings of the respective output streams.

    ``cmd`` is a list of arguments starting with the command names. The
    arguments are bytes on Unix and strings on Windows.
    If ``shell`` is true, ``cmd`` is assumed to be a string and passed to a
    shell to execute.

    If the process exits with a non-zero return code
    ``subprocess.CalledProcessError`` is raised. May also raise
    ``OSError``.

    This replaces `subprocess.check_output` which can have problems if lots of
    output is sent to stderr.
    """
    devnull = subprocess.DEVNULL

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=devnull,
        close_fds=platform.system() != "Windows",
        shell=shell,
    )
    stdout, stderr = proc.communicate()
    if proc.returncode:
        raise subprocess.CalledProcessError(
            returncode=proc.returncode,
            cmd=" ".join(map(os.fsdecode, cmd)),
            output=stdout + stderr,
        )
    return CommandOutput(stdout, stderr)


@cache
def get_max_filename_length() -> int:
    """Attempt to determine the maximum filename length for the
    filesystem containing `path`. If the value is greater than `limit`,
    then `limit` is used instead (to prevent errors when a filesystem
    misreports its capacity). If it cannot be determined (e.g., on
    Windows), return `limit`.
    """
    if length := beets.config["max_filename_length"].get(int):
        return length

    limit = MAX_FILENAME_LENGTH
    if hasattr(os, "statvfs"):
        try:
            res = os.statvfs(beets.config["directory"].as_str())
        except OSError:
            return limit
        return min(res[9], limit)
    return limit


def open_anything() -> str:
    """Return the system command that dispatches execution to the correct
    program.
    """
    sys_name = platform.system()
    if sys_name == "Darwin":
        base_cmd = "open"
    elif sys_name == "Windows":
        # `start` is a cmd.exe builtin, so invoke it through the shell.
        base_cmd = 'cmd /c start ""'
    else:  # Assume Unix
        base_cmd = "xdg-open"
    return base_cmd


def editor_command() -> str:
    """Get a command for opening a text file.

    First checks the `editor` config option, then tries environment variable
    `VISUAL` followed by `EDITOR`. As last resort fall back to `open_anything()`,
    the platform-specific tool for opening files in general.

    """
    from beets import config

    return (
        (config["editor"].get(str) if config["editor"].exists() else None)
        or os.environ.get("VISUAL")
        or os.environ.get("EDITOR")
        or open_anything()
    )


def interactive_open(
    targets: Sequence[Path | str | bytes], command: str
) -> None:
    """Open the files in `targets` by `exec`ing a new `command`, given
    as a Unicode string. (The new program takes over, and Python
    execution ends: this does not fork a subprocess.)

    Can raise `OSError`.
    """
    assert command

    # Split the command string into its arguments.
    try:
        args = shlex.split(command)
    except ValueError:  # Malformed shell tokens.
        args = [command]

    # 'first' is duplicated because of argv[0]
    first, argv = args[0], [*args, *targets]
    if platform.system() == "Windows":
        # Windows joins the arguments with spaces without quoting them.
        argv = [subprocess.list2cmdline([arg]) for arg in argv]

    os.execlp(first, *argv)


def case_sensitive(path: AnyStr) -> bool:
    """Check whether the filesystem at the given path is case sensitive.

    To work best, the path should point to a file or a directory. If the path
    does not exist, assume a case sensitive file system on every platform
    except Windows.

    Currently only used for absolute paths by beets; may have a trailing
    path separator.
    """
    # Look at parent paths until we find a path that actually exists, or
    # reach the root.
    while True:
        head, tail = os.path.split(path)
        if head == path:
            # We have reached the root of the file system.
            # By default, the case sensitivity depends on the platform.
            return platform.system() != "Windows"

        # Trailing path separator, or path does not exist.
        if not tail or not os.path.exists(path):
            path = head
            continue

        upper_tail = tail.upper()
        lower_tail = tail.lower()

        # In case we can't tell from the given path name, look at the
        # parent directory.
        if upper_tail == lower_tail:
            path = head
            continue

        upper_sys = syspath(os.path.join(head, upper_tail))
        lower_sys = syspath(os.path.join(head, lower_tail))

        # If either the upper-cased or lower-cased path does not exist, the
        # filesystem must be case-sensitive.
        # (Otherwise, we have more work to do.)
        if not os.path.exists(upper_sys) or not os.path.exists(lower_sys):
            return True

        # Original and both upper- and lower-cased versions of the path
        # exist on the file system. Check whether they refer to different
        # files by their inodes (or an alternative method on Windows).
        return not os.path.samefile(lower_sys, upper_sys)


def asciify_path(path: str) -> str:
    """Decodes all unicode characters in a path into ASCII equivalents.

    Substitutions are provided by the unidecode module. Path separators in the
    input are preserved.
    """
    # Prepare path for output: normalize Unicode characters.
    form: Literal["NFD", "NFC"] = "NFD" if sys.platform == "darwin" else "NFC"
    path = unicodedata.normalize(form, path)
    replacements = [os.sep]
    # if this platform has an os.altsep, change it to os.sep.
    if os.altsep:
        path = path.replace(os.altsep, os.sep)
        replacements.append(os.altsep)

    sep_replace = beets.config["path_sep_replace"].as_str()

    def replace(path: str) -> str:
        for repl in replacements:
            path = path.replace(repl, sep_replace)
        return path

    return os.sep.join(replace(unidecode(p)) for p in path.split(os.sep))


def normalize_value_for_path(
    value: str, replacements: Replacements | None
) -> str:
    """Normalizes a value for use in paths."""
    sep_replace = beets.config["path_sep_replace"].as_str()

    # Replace path separators with path_sep_replace.
    value = value.replace(os.sep, sep_replace)
    if os.altsep:
        value = value.replace(os.altsep, sep_replace)

    if beets.config["asciify_paths"]:
        value = asciify_path(value)

    value = unicodedata.normalize("NFC", value)

    return sanitize_path(value, replacements)


def par_map(transform: Callable[[T], Any], items: Sequence[T]) -> None:
    """Apply a transformation to each item concurrently using a thread pool.

    Propagates the calling thread's context variables into each worker,
    ensuring that context-dependent state is available during parallel
    execution.
    """
    ctx = contextvars.copy_context()  # snapshot parent context at call time

    def _worker(item: T) -> Any:
        # ThreadPool workers may run concurrently, so each task needs its own
        # child context rather than sharing one Context instance.
        return ctx.copy().run(transform, item)

    with ThreadPool() as pool:
        pool.map(_worker, items)


class cached_classproperty(Generic[T]):
    """Descriptor implementing cached class properties.

    Provides class-level dynamic property behavior where the getter function is
    called once per class and the result is cached for subsequent access. Unlike
    instance properties, this operates on the class rather than instances.
    """

    cache: ClassVar[dict[tuple[type[object], str], object]] = {}

    name: str = ""

    # Ideally, we would like to use `Callable[[type[T]], Any]` here,
    # however, `mypy` is unable to see this as a **class** property, and thinks
    # that this callable receives an **instance** of the object, failing the
    # type check, for example:
    # >>> class Album:
    # >>>     @cached_classproperty
    # >>>     def foo(cls) -> Bar:
    # >>>         reveal_type(cls)  # mypy: revealed type is "Album"
    # >>>         return cls.bar
    #
    #   Argument 1 to "cached_classproperty" has incompatible type
    #   "Callable[[Album], ...]"; expected "Callable[[type[Album]], ...]"
    #
    # Therefore, we just use `Any` here, which is not ideal, but works.
    def __init__(self, getter: Callable[..., T]) -> None:
        """Initialize the descriptor with the property getter function."""
        self.getter: Callable[..., T] = getter

    def __set_name__(self, owner: object, name: str) -> None:
        """Capture the attribute name this descriptor is assigned to."""
        self.name = name

    def __get__(self, instance: object, owner: type[object]) -> T:
        """Compute and cache if needed, and return the property value."""
        key: tuple[type[object], str] = owner, self.name
        if key not in self.cache:
            self.cache[key] = self.getter(owner)

        return cast(T, self.cache[key])


class LazySharedInstance(Generic[T]):
    """A descriptor that provides access to a lazily-created shared instance of
    the containing class, while calling the class constructor to construct a
    new object works as usual.

    ```
    ID: int = 0

    class Foo:
        def __init__():
            global ID

            self.id = ID
            ID += 1

        def func(self):
            print(self.id)

        shared: LazySharedInstance[Foo] = LazySharedInstance()

    a0 = Foo()
    a1 = Foo.shared
    a2 = Foo()
    a3 = Foo.shared

    a0.func()  # 0
    a1.func()  # 1
    a2.func()  # 2
    a3.func()  # 1
    ```
    """

    _instance: T | None = None

    def __get__(self, instance: T | None, owner: type[T]) -> T:
        if instance is not None:
            raise RuntimeError(
                "shared instances must be obtained from the class property, "
                "not an instance"
            )

        if self._instance is None:
            self._instance = owner()

        return self._instance


def get_module_tempdir(module: str) -> Path:
    """Return the temporary directory for the given module.

    The directory is created within the `/tmp/beets/<module>` directory on
    Linux (or the equivalent temporary directory on other systems).

    Dots in the module name are replaced by underscores.
    """
    module = module.replace("beets.", "").replace(".", "_")
    return Path(tempfile.gettempdir()) / "beets" / module


def clean_module_tempdir(module: str) -> None:
    """Clean the temporary directory for the given module."""
    tempdir = get_module_tempdir(module)
    shutil.rmtree(tempdir, ignore_errors=True)
    with suppress(OSError):
        # remove parent (/tmp/beets) directory if it is empty
        tempdir.parent.rmdir()


def get_temp_filename(
    module: str,
    prefix: str = "",
    path: PathLike | None = None,
    suffix: str = "",
) -> Path:
    """Return temporary filename for the given module and prefix.

    The filename starts with the given `prefix`.
    If 'suffix' is given, it is used a the file extension.
    If 'path' is given, we use the same suffix.
    """
    if not suffix and path:
        suffix = Path(os.fsdecode(path)).suffix

    tempdir = get_module_tempdir(module)
    tempdir.mkdir(parents=True, exist_ok=True)

    descriptor, filename = tempfile.mkstemp(
        dir=tempdir, prefix=prefix, suffix=suffix
    )
    os.close(descriptor)
    return Path(filename)


def unique_list(elements: Iterable[T]) -> list[T]:
    """Return a list with unique elements in the original order."""
    return list(dict.fromkeys(elements))


def chunks(lst: Sequence[T], n: int) -> Iterator[list[T]]:
    """Yield successive n-sized chunks from lst."""
    for i in range(0, len(lst), n):
        yield list(lst[i : i + n])


class AttrDict(dict[str, T]):
    """Mapping enabling attribute-style access to stored metadata values."""

    def copy(self) -> Self:
        """Return a detached copy preserving subclass-specific behavior."""
        return deepcopy(self)

    def __getattribute__(self, attr: str) -> T:
        # Intercept cached_property failures so an AttributeError raised
        # inside the property body is not masked by __getattr__ fallback.
        # Reuse the original traceback so the wrapped RuntimeError still
        # points at the real failing line, but suppress the printed cause
        # block to keep CLI tracebacks readable. See #6558 (and #6503 /
        # #6506 for the same masking pattern with different metadata
        # providers).
        try:
            return super().__getattribute__(attr)
        except AttributeError as exc:
            if not attr.startswith("__"):
                for klass in type(self).__mro__:
                    descr = klass.__dict__.get(attr)
                    if descr is None:
                        continue
                    if isinstance(descr, cached_property):
                        raise RuntimeError(
                            f"{type(self).__name__}.{attr} failed: {exc}"
                        ).with_traceback(exc.__traceback__) from None
                    break
            raise

    def __getattr__(self, attr: str) -> T:
        if attr in self:
            return self[attr]

        raise AttributeError(
            f"'{self.__class__.__name__}' object has no attribute '{attr}'"
        )

    def __setattr__(self, key: str, value: T) -> None:
        self.__setitem__(key, value)

    def __hash__(self) -> int:  # type: ignore[override]
        return id(self)


class Likelies(AttrDict[Any]):
    """A dictionary of the most common tags in a list of items."""

    artist: str
    album: str
    albumartist: str
    year: int
    disctotal: int
    mb_albumid: str
    label: str
    barcode: str
    catalognum: str
    country: str
    media: str
    albumdisambig: str
    data_source: str


def as_path_like(path: Path, like: AnyPath) -> AnyPath:
    """Return the given path in the same representation as ``like``.

    Lets Path-based internals serve callers that still pass ``str`` or
    ``bytes`` paths.
    """
    if isinstance(like, bytes):
        return os.fsencode(path)
    if isinstance(like, str):
        return str(path)
    return path


def as_path(path: PathLike, name: str = "path") -> Path:
    """Convert a legacy ``str``/``bytes`` path argument to ``Path``.

    Warns maintainers of third-party code that non-``Path`` arguments are on
    their way out.
    """
    if isinstance(path, Path):
        return path

    deprecate_for_maintainers(
        f"Passing {type(path).__name__} as '{name}'",
        "'pathlib.Path'",
        stacklevel=3,
    )
    return Path(os.fsdecode(path))


def parse_positive_int(
    option: optparse.Option,
    opt_str: str,
    value: int,
    parser: optparse.OptionParser,
) -> None:
    """Validate and store a positive integer option value.

    Meant to be used as an ``optparse`` callback together with
    ``action="callback"`` and ``type="int"``.
    """
    if value <= 0:
        raise UserError(f"{opt_str} argument must be a positive integer")
    assert option.dest is not None
    setattr(parser.values, option.dest, value)
