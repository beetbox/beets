"""Allows inline path template customization code in the config file."""

from __future__ import annotations

import itertools
import threading
import traceback
import types
from typing import TYPE_CHECKING, Any

from beets import config
from beets.plugins import BeetsPlugin

if TYPE_CHECKING:
    from collections.abc import Callable

    from beets.library import LibModel

    from ._typing import JSONDict


FUNC_NAME = "__INLINE_FUNC__"
_SENTINEL = object()
_ACTIVE = threading.local()


def _active_fields() -> set[tuple[type[LibModel], int, str]]:
    """Return the per-thread set of inline fields currently evaluating."""
    active: set[tuple[type[LibModel], int, str]] | None = getattr(
        _ACTIVE, "fields", None
    )
    if active is None:
        active = set()
        _ACTIVE.fields = active
    return active


def _raw_get(obj: LibModel, key: str) -> Any:
    """Return an object's underlying fixed or flexible value, or `_SENTINEL`."""
    if key in obj._fields:
        if key in obj._values_fixed:
            return obj._values_fixed[key]
        return obj._type(key).null
    if key in obj._values_flex:
        return obj._values_flex[key]
    lower_key = key.lower()
    for flex_key in obj._values_flex:
        if flex_key.lower() == lower_key:
            return obj._values_flex[flex_key]
    return _SENTINEL


class InlineError(Exception):
    """Raised when a runtime error occurs in an inline expression."""

    def __init__(self, code: str, exc: BaseException) -> None:
        super().__init__(
            f"error in inline path field code:\n{code}\n{type(exc).__name__}: {exc}"
        )


def _compile_func(body: str, args: str = "") -> Callable[..., Any]:
    """Given Python code for a function body, return a compiled
    callable that invokes that code.
    """
    body = body.replace("\n", "\n    ")
    body = f"def {FUNC_NAME}({args}):\n    {body}"
    code = compile(body, "inline", "exec")
    env: JSONDict = {}
    eval(code, env)
    return env[FUNC_NAME]


class InlinePlugin(BeetsPlugin):
    def __init__(self) -> None:
        super().__init__()

        config.add(
            {
                "pathfields": {},  # Legacy name.
                "item_fields": {},
                "album_fields": {},
            }
        )

        # Item fields.
        for key, view in itertools.chain(
            config["item_fields"].items(), config["pathfields"].items()
        ):
            self._log.debug("adding item field {}", key)
            func = self.compile_inline(view.as_str(), False, key)
            if func is not None:
                self.template_fields[key] = func

        # Album fields.
        for key, view in config["album_fields"].items():
            self._log.debug("adding album field {}", key)
            func = self.compile_inline(view.as_str(), True, key)
            if func is not None:
                self.album_template_fields[key] = func

    def compile_inline(
        self, python_code: str, album: bool, field_name: str
    ) -> Callable[[LibModel], Any] | None:
        """Given a Python expression or function body, compile it as a path
        field function. The returned function takes a single argument, an
        Item, and returns a Unicode string. If the expression cannot be
        compiled, then an error is logged and this function returns None.
        """
        # First, try compiling as a single function.
        try:
            code = compile(f"({python_code})", "inline", "eval")
        except SyntaxError:
            # Fall back to a function body.
            try:
                func = _compile_func(python_code, args="db_obj")
            except SyntaxError:
                self._log.error(
                    "syntax error in inline field definition:\n{}",
                    traceback.format_exc(),
                )
                return None
            else:
                is_expr = False
        else:
            is_expr = True

        def _dict_for(
            obj: LibModel,
            obj_id: int,
            active: set[tuple[type[LibModel], int, str]],
        ) -> JSONDict:
            out: JSONDict = {}
            for key in obj.keys(computed=False):
                if (type(obj), obj_id, key) in active:
                    raw = _raw_get(obj, key)
                    out[key] = None if raw is _SENTINEL else raw
                else:
                    out[key] = obj._get(key)

            if album:
                out["items"] = list(obj.items())
            return out

        def _evaluate(obj: LibModel) -> Any:
            obj_id = obj.id if obj.id is not None else id(obj)
            marker = (type(obj), obj_id, field_name)
            active = _active_fields()
            if marker in active:
                # Break recursion by returning the stored value when shadowing.
                raw = _raw_get(obj, field_name)
                if raw is not _SENTINEL:
                    return raw
                raise RecursionError(
                    f"recursive reference to inline field '{field_name}'"
                )

            active.add(marker)
            try:
                values = _dict_for(obj, obj_id, active)
                if is_expr:
                    values["db_obj"] = obj
                    return eval(code, values)
                # Use a fresh globals dict so nested/concurrent calls stay isolated.
                bound_func = types.FunctionType(
                    func.__code__, {**func.__globals__, **values}
                )
                return bound_func(obj)
            except InlineError:
                raise
            except Exception as exc:
                raise InlineError(python_code, exc) from exc
            finally:
                active.discard(marker)

        return _evaluate
