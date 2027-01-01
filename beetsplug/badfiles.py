"""Use command-line tools to check for audio file corruption."""

from __future__ import annotations

import errno
import os
import shlex
import sys
from subprocess import (
    DEVNULL,
    STDOUT,
    CalledProcessError,
    check_output,
    list2cmdline,
)
from typing import TYPE_CHECKING, Literal, NamedTuple, Protocol

import confuse

from beets import config, importer, ui
from beets.plugins import BeetsPlugin
from beets.ui import Subcommand
from beets.util import displayable_path, par_map
from beets.util.color import colorize

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from beets.importer import ImportSession, ImportTask
    from beets.library import Item, Library

ImportAction = Literal["abort", "skip", "continue"]
Severity = Literal["error", "warning"]


class CheckResult(NamedTuple):
    """Outcome of checking one file; ``severity`` is None if nothing failed."""

    severity: Severity | None
    lines: list[str]


class BadCLIOpts(Protocol):
    limit: int | None
    verbose: bool


class CheckerCommandError(Exception):
    """Raised when running a checker failed.

    Attributes:
        checker: Checker command name.
        path: Path to the file being validated.
        errno: Error number from the checker execution error.
        msg: Message from the checker execution error.
    """

    def __init__(self, cmd: Sequence[str], oserror: OSError) -> None:
        self.checker = cmd[0]
        self.path = cmd[-1]
        self.errno = oserror.errno
        self.msg = str(oserror)


class BadFiles(BeetsPlugin):
    def __init__(self) -> None:
        super().__init__()
        self.verbose = False

        self.config.add(
            {
                "check_on_import": False,
                "import_action_on_warning": "ask",
                "import_action_on_error": "ask",
            }
        )

        self.register_listener("import_task_start", self.on_import_task_start)
        self.register_listener(
            "import_task_before_choice", self.on_import_task_before_choice
        )

    def run_command(self, cmd: Sequence[str]) -> tuple[int, int, list[str]]:
        self._log.debug(
            "running command: {}", displayable_path(list2cmdline(cmd))
        )
        try:
            # The checker commands are non-interactive, so detach stdin from
            # the controlling terminal. Otherwise a checker may leave the TTY
            # in a modified state (e.g. with echo disabled). See #6750.
            output = check_output(cmd, stderr=STDOUT, stdin=DEVNULL)
            errors = 0
            status = 0
        except CalledProcessError as e:
            output = e.output
            errors = 1
            status = e.returncode
        except OSError as e:
            raise CheckerCommandError(cmd, e)
        output_str = output.decode(sys.getdefaultencoding(), "replace")
        return status, errors, [line for line in output_str.split("\n") if line]

    def check_mp3val(self, path: str) -> tuple[int, int, list[str]]:
        status, errors, output = self.run_command(["mp3val", path])
        if status == 0:
            output = [line for line in output if line.startswith("WARNING:")]
            errors = len(output)
        return status, errors, output

    def check_flac(self, path: str) -> tuple[int, int, list[str]]:
        return self.run_command(["flac", "-wst", path])

    def check_custom(
        self, command: str
    ) -> Callable[[str], tuple[int, int, list[str]]]:
        def checker(path: str) -> tuple[int, int, list[str]]:
            return self.run_command([*shlex.split(command), path])

        return checker

    def get_checker(
        self, ext: str
    ) -> Callable[[str], tuple[int, int, list[str]]] | None:
        ext = ext.lower()
        try:
            command = self.config["commands"].get(confuse.MappingValues(str))[
                ext
            ]
        except (confuse.NotFoundError, KeyError):
            if ext == "mp3":
                return self.check_mp3val
            if ext == "flac":
                return self.check_flac
        else:
            return self.check_custom(command)

        return None

    def check_item(self, item: Item) -> CheckResult:
        # First, check whether the path exists. If not, the user
        # should probably run `beet update` to cleanup your library.
        dpath = displayable_path(item.path)
        self._log.debug("checking path: {}", dpath)
        if not os.path.exists(item.path):
            ui.print_(f"{colorize('text_error', dpath)}: file does not exist")

        # Run the checker against the file if one is found
        ext = os.path.splitext(item.path)[1][1:].decode("utf8", "ignore")
        checker = self.get_checker(ext)
        if not checker:
            self._log.error("no checker specified in the config for {}", ext)
            return CheckResult(None, [])
        path = str(item.filepath)
        try:
            status, errors, output = checker(path)
        except CheckerCommandError as e:
            if e.errno == errno.ENOENT:
                self._log.error(
                    "command not found: {0.checker} when validating file: {0.path}",
                    e,
                )
            else:
                self._log.error("error invoking {0.checker}: {0.msg}", e)
            return CheckResult(None, [])

        severity: Severity | None = None
        error_lines = []

        if status > 0:
            severity = "error"
            error_lines.append(
                f"{colorize('text_error', dpath)}: checker exited with status {status}"
            )
            for line in output:
                error_lines.append(f"  {line}")

        elif errors > 0:
            severity = "warning"
            error_lines.append(
                f"{colorize('text_warning', dpath)}: checker found"
                f" {errors} errors or warnings"
            )
            for line in output:
                error_lines.append(f"  {line}")
        elif self.verbose:
            error_lines.append(f"{colorize('text_success', dpath)}: ok")

        return CheckResult(severity, error_lines)

    def on_import_task_start(
        self, task: ImportTask, session: ImportSession
    ) -> None:
        if not self.config["check_on_import"].get(bool):
            return

        checks_failed = []

        for item in task.items:
            result = self.check_item(item)
            if result.severity:
                checks_failed.append(result)

        if checks_failed:
            task._badfiles_checks_failed = checks_failed  # type: ignore[attr-defined]

    def handle_import_action(
        self, action: ImportAction, failure_type: Severity
    ) -> importer.Action | None:
        action_name_by_action = {
            "abort": "Aborting",
            "skip": "Skipping",
            "continue": "Continuing",
        }
        ui.print_(
            f"{ui.colorize('text_warning', action_name_by_action[action])}"
            f" due to import_action_on_{failure_type} configuration"
        )
        if action == "abort":
            raise importer.ImportAbortError()
        if action == "skip":
            return importer.Action.SKIP
        return None

    def on_import_task_before_choice(
        self, task: ImportTask, session: ImportSession
    ) -> importer.Action | None:
        if hasattr(task, "_badfiles_checks_failed"):
            actions = confuse.Choice[ImportAction | Literal["ask"]](
                ["ask", "abort", "skip", "continue"]
            )
            warning_action = self.config["import_action_on_warning"].get(
                actions
            )
            error_action = self.config["import_action_on_error"].get(actions)

            ui.print_(
                f"{colorize('text_warning', 'BAD')} one or more files failed checks:"
            )

            severities = set()
            for result in task._badfiles_checks_failed:
                severities.add(result.severity)
                for error_line in result.lines:
                    ui.print_(error_line)

            # Check for and handle automatic actions.
            # Errors always take precedence over warnings.
            if "error" in severities and error_action != "ask":
                return self.handle_import_action(error_action, "error")
            if "warning" in severities and warning_action != "ask":
                return self.handle_import_action(warning_action, "warning")

            # Defer the quiet check to after automatic import action options are handled
            if config["import"]["quiet"]:
                return None

            ui.print_()
            ui.print_("What would you like to do?")

            sel = ui.input_options(["aBort", "skip", "continue"])

            if sel == "s":
                return importer.Action.SKIP
            if sel == "c":
                return None
            if sel == "b":
                raise importer.ImportAbortError()
            raise Exception(f"Unexpected selection: {sel}")
        return None

    def command(self, lib: Library, opts: BadCLIOpts, args: list[str]) -> None:
        # Get items from arguments
        items = lib.items(args, limit=opts.limit)
        self.verbose = opts.verbose

        def check_and_print(item: Item) -> None:
            for error_line in self.check_item(item).lines:
                ui.print_(error_line)

        par_map(check_and_print, items)

    def commands(self) -> list[Subcommand]:
        bad_command = Subcommand(
            "bad", help="check for corrupt or missing files"
        )
        bad_command.parser.add_option(
            "-v",
            "--verbose",
            action="store_true",
            default=False,
            dest="verbose",
            help="view results for both the bad and uncorrupted files",
        )
        bad_command.parser.add_limit_option()
        bad_command.func = self.command
        return [bad_command]
