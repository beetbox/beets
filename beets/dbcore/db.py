"""The central Model and Database constructs for DBCore."""

from __future__ import annotations

import functools
import os
import re
import sqlite3
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections import UserDict, defaultdict
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from itertools import islice
from pathlib import Path
from sqlite3 import Connection
from typing import (
    TYPE_CHECKING,
    Any,
    AnyStr,
    ClassVar,
    Generic,
    Literal,
    NamedTuple,
    Self,
    TypedDict,
    overload,
)

from typing_extensions import TypeVar  # default value support
from unidecode import unidecode

import beets
import beets.util
from beets.util.functemplate import get_template

from ..util import cached_classproperty
from . import types
from .query import MatchQuery, TrueQuery
from .sort import NullSort

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Generator,
        Iterable,
        Iterator,
        KeysView,
    )
    from sqlite3 import Connection
    from types import TracebackType

    from beets.util import Replacements
    from beets.util.functemplate import FieldTFuncs

    from ..util import PathLike
    from .query import FieldQueryType, Query, SQLiteType
    from .sort import FieldSort, Sort

D = TypeVar("D", bound="Database", default=Any)

FlexAttrs = dict[str, str]
JSONDict = dict[str, Any]


class DBAccessError(Exception):
    """The SQLite database became inaccessible.

    This can happen when trying to read or write the database when, for
    example, the database file is deleted, the parent directory is missing,
    or the file permissions prevent the operation. There is probably no way
    to recover from this error.
    """


class DBCustomFunctionError(Exception):
    """A sqlite function registered by beets failed."""

    def __init__(self) -> None:
        super().__init__(
            "beets defined SQLite function failed; "
            "see the other errors above for details"
        )


class NotFoundError(LookupError):
    pass


class FormattedMapping(Mapping[str, str]):
    """A `dict`-like formatted view of a model.

    The accessor `mapping[key]` returns the formatted version of
    `model[key]` as a unicode string.

    The `included_keys` parameter allows filtering the fields that are
    returned. By default all fields are returned. Limiting to specific keys can
    avoid expensive per-item database queries.

    If `for_path` is true, all path separators in the formatted values
    are replaced.
    """

    model: Model
    model_keys: set[str]

    ALL_KEYS = "*"

    def __init__(
        self,
        model: Model,
        included_keys: str | list[str] = ALL_KEYS,
        for_path: bool = False,
    ) -> None:
        self.for_path = for_path
        self.model = model
        self.model_keys = set(
            # Performance note: this triggers a database query.
            self.model.keys(True)
            if included_keys == self.ALL_KEYS
            else included_keys
        )

    def __getitem__(self, key: str) -> str:
        if key in self.model_keys:
            return self._get_formatted(self.model, key)
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(self.model_keys)

    def __len__(self) -> int:
        return len(self.model_keys)

    # The following signature is incompatible with `Mapping[str, str]`, since
    # the return type doesn't include `None` (but `default` can be `None`).
    def get(  # type: ignore
        self, key: str, default: str | None = None
    ) -> str:
        """Similar to Mapping.get(key, default), but always formats to str."""
        if default is None:
            default = self.model._type(key).format(None)
        return super().get(key, default)

    def _get_formatted(self, model: Model, key: str) -> str:
        value = model._type(key).format(model.get(key))
        if isinstance(value, bytes):
            value = value.decode("utf-8", "ignore")

        if self.for_path:
            sep_repl = beets.config["path_sep_replace"].as_str()
            sep_drive = beets.config["drive_sep_replace"].as_str()

            if re.match(r"^[a-zA-Z]:", value):
                value = re.sub(r"(?<=[a-zA-Z]):", sep_drive, value)

            for sep in (os.path.sep, os.path.altsep):
                if sep:
                    value = value.replace(sep, sep_repl)

        return value


class LazyDict(UserDict[str, Any]):
    """Lazily convert types for attributes fetched from the database"""

    def __init__(
        self, data: JSONDict, convert: Callable[[str, Any], Any]
    ) -> None:
        super().__init__()
        self._raw = data
        self._convert = convert

    def __missing__(self, key: str) -> Any:
        if key in self._raw:
            value = self._convert(key, self._raw[key])
            self.data[key] = value
            return value
        return None

    def __delitem__(self, key: str) -> None:
        """Delete both converted and base data"""
        if key in self.data:
            del self.data[key]
        if key in self._raw:
            del self._raw[key]

    def __contains__(self, key: object) -> bool:
        """Determine whether `key` is an attribute on this object."""
        return key in self.data or key in self._raw

    def __iter__(self) -> Iterator[str]:
        """Iterate over the available field names (excluding computed fields)."""
        return iter(self._all_keys)

    def __len__(self) -> int:
        return len(self._all_keys)

    @property
    def _all_keys(self) -> set[str]:
        return self._raw.keys() | self.data.keys()

    def keys(self) -> KeysView[str]:
        return dict.fromkeys(self._all_keys).keys()

    def copy(self) -> Self:
        new = self.__class__(self._raw.copy(), self._convert)
        new.data = self.data.copy()
        return new

    def get(self, key: str, default: Any | None = None) -> Any:
        """Like dict.get, but also consult raw values for lazy conversion."""
        if key in self:
            return self[key]
        return default


# Abstract base for model classes.


class Model(ABC, Generic[D]):
    """An abstract object representing an object in the database. Model
    objects act like dictionaries (i.e., they allow subscript access like
    ``obj['field']``). The same field set is available via attribute
    access as a shortcut (i.e., ``obj.field``). Three kinds of attributes are
    available:

    * **Fixed attributes** come from a predetermined list of field
      names. These fields correspond to SQLite table columns and are
      thus fast to read, write, and query.
    * **Flexible attributes** are free-form and do not need to be listed
      ahead of time.
    * **Computed attributes** are read-only fields computed by a getter
      function provided by a plugin.

    Access to all three field types is uniform: ``obj.field`` works the
    same regardless of whether ``field`` is fixed, flexible, or
    computed.

    Model objects can optionally be associated with a `Library` object,
    in which case they can be loaded and stored from the database. Dirty
    flags are used to track which fields need to be stored.
    """

    id: int | None

    # Abstract components (to be provided by subclasses).

    _table: ClassVar[str]
    """The main SQLite table name.
    """

    _flex_table: ClassVar[str]
    """The flex field SQLite table name.
    """

    _fields: ClassVar[dict[str, types.Type]] = {}
    """A mapping indicating available "fixed" fields on this type. The
    keys are field names and the values are `Type` objects.
    """

    _search_fields: ClassVar[Sequence[str]] = ()
    """The fields that should be queried by default by unqualified query
    terms.
    """

    _indices: ClassVar[Sequence[Index]] = ()
    """A sequence of `Index` objects that describe the indices to be
    created for this table.
    """

    @cached_classproperty
    def _types(cls) -> dict[str, types.Type]:
        """Optional types for non-fixed (flexible and computed) fields."""
        return {}

    _sorts: ClassVar[dict[str, type[FieldSort]]] = {}
    """Optional named sort criteria. The keys are strings and the values
    are subclasses of `Sort`.
    """

    @cached_classproperty
    def _queries(cls) -> dict[str, FieldQueryType]:
        """Named queries that use a field-like `name:value` syntax but which
        do not relate to any specific field.
        """
        return {}

    _always_dirty = False
    """By default, fields only become "dirty" when their value actually
    changes. Enabling this flag marks fields as dirty even when the new
    value is the same as the old value (e.g., `o.f = o.f`).
    """

    _revision = -1
    """A revision number from when the model was loaded from or written
    to the database.
    """

    @cached_classproperty
    def _relation(cls) -> type[Model]:
        """The model that this model is closely related to."""
        return cls  # type: ignore[return-value]

    @cached_classproperty
    def relation_join(cls) -> str:
        """Return the join required to include the related table in the query.

        This is intended to be used as a FROM clause in the SQL query.
        """
        return ""

    @cached_classproperty
    def all_db_fields(cls) -> set[str]:
        return cls._fields.keys() | cls._relation._fields.keys()

    @cached_classproperty
    def shared_db_fields(cls) -> set[str]:
        return cls._fields.keys() & cls._relation._fields.keys()

    @cached_classproperty
    def other_db_fields(cls) -> set[str]:
        """Fields in the related table."""
        return cls._relation._fields.keys() - cls.shared_db_fields

    @cached_property
    def db(self) -> D:
        """Get the database associated with this object.

        This validates that the database is attached and the object has an id.
        """
        return self._check_db()

    def get_fresh_from_db(self) -> Self:
        """Load this object from the database."""
        model_cls = self.__class__

        if self.id is not None and (obj := self.db._get(model_cls, self.id)):
            return obj

        raise NotFoundError(f"No matching {model_cls.__name__} found") from None

    @classmethod
    def _getters(cls) -> dict[str, Callable[[Self], object]]:
        """Return a mapping from field names to getter functions."""
        # We could cache this if it becomes a performance problem to
        # gather the getter mapping every time.
        raise NotImplementedError()

    def _template_funcs(self) -> FieldTFuncs:
        """Return a mapping from function names to text-transformer
        functions.
        """
        # As above: we could consider caching this result.
        raise NotImplementedError()

    # Basic operation.

    def __init__(
        self,
        db: D | None = None,
        fixed_values: JSONDict | None = None,
        flex_values: JSONDict | None = None,
        **kwargs: Any,
    ) -> None:
        """Create a new model instance.

        `fixed_values`/`flex_values` are raw values loaded from the database and
        converted lazily on access. `kwargs` are normal initial field values.
        """
        self._db = db
        self._dirty: set[str] = set()
        self._values_fixed = LazyDict(fixed_values or {}, self._convert)
        self._values_flex = LazyDict(flex_values or {}, self._convert)

        # Initial contents.
        self.update(kwargs)
        self.clear_dirty()

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}"
            f"({', '.join(f'{k}={v!r}' for k, v in dict(self).items())})"
        )

    def clear_dirty(self) -> None:
        """Mark all fields as *clean* (i.e., not needing to be stored to
        the database). Also update the revision.
        """
        self._dirty = set()
        if self._db:
            self._revision = self._db.revision

    def _check_db(self, need_id: bool = True) -> D:
        """Ensure that this object is associated with a database row: it
        has a reference to a database (`_db`) and an id. A ValueError
        exception is raised otherwise.
        """
        if not self._db:
            raise ValueError(f"{type(self).__name__} has no database")
        if need_id and not self.id:
            raise ValueError(f"{type(self).__name__} has no id")

        return self._db

    def copy(self) -> Self:
        """Create a copy of the model object.

        The field values and other state is duplicated, but the new copy
        remains associated with the same database as the old object.
        (A simple `copy.deepcopy` will not work because it would try to
        duplicate the SQLite connection.)
        """
        new = self.__class__()
        new._db = self._db
        new._values_fixed = self._values_fixed.copy()
        new._values_flex = self._values_flex.copy()
        new._dirty = self._dirty.copy()
        return new

    # Essential field accessors.

    @classmethod
    def _type(cls, key: str) -> types.Type:
        """Get the type of a field, a `Type` instance.

        If the field has no explicit type, it is given the base `Type`,
        which does no conversion.

        For models with a related model (e.g. Album <-> Item), fall back
        to the related model's field and type definitions for fields not
        defined on this model. This avoids descending into the sibling's
        `_type` method to prevent infinite recursion between reciprocal
        relations.
        """
        typ = cls._fields.get(key) or cls._types.get(key)
        if typ is not None:
            return typ
        if cls._relation is not cls:
            typ = cls._relation._fields.get(key) or cls._relation._types.get(
                key
            )
            if typ is not None:
                return typ
        return types.DEFAULT

    @classmethod
    def _convert(cls, key: str, value: Any) -> Any:
        """Convert the attribute type according to the SQL type"""
        return cls._type(key).from_sql(value)

    def _get(self, key: str, default: Any = None, raise_: bool = False) -> Any:
        """Get the value for a field, or `default`. Alternatively,
        raise a KeyError if the field is not available.
        """
        getters = self._getters()
        if key in getters:  # Computed.
            return getters[key](self)
        if key in self._fields:  # Fixed.
            if key in self._values_fixed:
                return self._values_fixed[key]
            return self._type(key).null
        if key in self._values_flex:  # Flexible.
            return self._values_flex[key]
        # Field names are lowercased when queries are parsed, while flexible
        # attributes are stored with their case preserved, so fall back to a
        # case-insensitive lookup.
        lower_key = key.lower()
        flex_keys = {k.lower(): k for k in self._values_flex}
        if lower_key in flex_keys:
            return self._values_flex[flex_keys[lower_key]]
        if raise_:
            raise KeyError(key)
        return default

    get = _get

    def __getitem__(self, key: str) -> Any:
        """Get the value for a field. Raise a KeyError if the field is
        not available.
        """
        return self._get(key, raise_=True)

    def _setitem(self, key: str, value: Any) -> bool:
        """Assign the value for a field, return whether new and old value
        differ.
        """
        # Choose where to place the value.
        source = (
            self._values_fixed if key in self._fields else self._values_flex
        )

        # If the field has a type, filter the value.
        value = self._type(key).normalize(value)

        # Assign value and possibly mark as dirty.
        old_value = source.get(key)
        source[key] = value
        changed = old_value != value
        if self._always_dirty or changed:
            self._dirty.add(key)

        return changed

    def __setitem__(self, key: str, value: Any) -> None:
        """Assign the value for a field."""
        self._setitem(key, value)

    def __delitem__(self, key: str) -> None:
        """Remove a flexible attribute from the model."""
        if key in self._values_flex:  # Flexible.
            del self._values_flex[key]
            self._dirty.add(key)  # Mark for dropping on store.
        elif key in self._fields:  # Fixed
            setattr(self, key, self._type(key).null)
        elif key in self._getters():  # Computed.
            raise KeyError(f"computed field {key} cannot be deleted")
        else:
            raise KeyError(f"no such field {key}")

    def keys(self, computed: bool = False) -> KeysView[str]:
        """Get a list of available field names for this object. The
        `computed` parameter controls whether computed (plugin-provided)
        fields are included in the key list.
        """
        keys = {*self._fields, *self._values_flex}
        if computed:
            keys.update(self._getters())

        return dict.fromkeys(keys).keys()

    @classmethod
    def all_keys(cls) -> KeysView[str]:
        """Get a list of available keys for objects of this type.
        Includes fixed and computed fields.
        """
        return dict.fromkeys({*cls._fields, *cls._getters()}).keys()

    # Act like a dictionary.

    def update(self, values: Mapping[str, Any]) -> None:
        """Assign all values in the given dict."""
        for key, value in values.items():
            self[key] = value

    def items(self) -> Iterator[tuple[str, Any]]:
        """Iterate over (key, value) pairs that this object contains.
        Computed fields are not included.
        """
        for key in self:
            yield key, self[key]

    def __contains__(self, key: str) -> bool:
        """Determine whether `key` is an attribute on this object."""
        return key in self.keys(computed=True)

    def __iter__(self) -> Iterator[str]:
        """Iterate over the available field names (excluding computed
        fields).
        """
        return iter(self.keys())

    # Convenient attribute access.

    def __getattr__(self, key: str) -> Any:
        if key.startswith("_"):
            raise AttributeError(f"model has no attribute {key!r}")
        try:
            return self[key]
        except KeyError:
            raise AttributeError(f"no such field {key!r}")

    def __setattr__(self, key: str, value: Any) -> None:
        if key.startswith("_"):
            super().__setattr__(key, value)
        else:
            self[key] = value

    def __delattr__(self, key: str) -> None:
        if key.startswith("_"):
            super().__delattr__(key)
        else:
            del self[key]

    # Database interaction (CRUD methods).

    def store(self, fields: Iterable[str] | None = None) -> None:
        """Save the object's metadata into the library database.
        :param fields: the fields to be stored. If not specified, all fields
        will be.
        """
        if fields is None:
            fields = self._fields

        # Build assignments for query.
        assignments = []
        subvars: list[SQLiteType] = []
        for key in fields:
            if key != "id" and key in self._fields and key in self._dirty:
                self._dirty.remove(key)
                assignments.append(f"{key}=?")
                value = self._type(key).to_sql(self[key])
                subvars.append(value)

        with self.db.transaction() as tx:
            # Main table update.
            if assignments:
                query = f"UPDATE {self._table} SET {','.join(assignments)} WHERE id=?"
                subvars.append(self.id)
                tx.mutate(query, subvars)

            # Modified/added flexible attributes.
            for key, value in self._values_flex.items():
                if key in self._dirty:
                    self._dirty.remove(key)
                    value = self._type(key).to_sql(value)
                    tx.mutate(
                        f"INSERT INTO {self._flex_table} "
                        "(entity_id, key, value) "
                        "VALUES (?, ?, ?);",
                        (self.id, key, value),
                    )

            # Deleted flexible attributes.
            for key in self._dirty:
                tx.mutate(
                    f"DELETE FROM {self._flex_table} WHERE entity_id=? AND key=?",
                    (self.id, key),
                )

        self.clear_dirty()

    def load(self) -> None:
        """Refresh the object's metadata from the library database.

        If check_revision is true, the database is only queried loaded when a
        transaction has been committed since the item was last loaded.
        """
        if not self._dirty and self.db.revision == self._revision:
            # Exit early
            return

        self.__dict__.update(self.get_fresh_from_db().__dict__)
        self.clear_dirty()

    def remove(self) -> None:
        """Remove the object's associated rows from the database."""
        with self.db.transaction() as tx:
            tx.mutate(f"DELETE FROM {self._table} WHERE id=?", (self.id,))
            tx.mutate(
                f"DELETE FROM {self._flex_table} WHERE entity_id=?", (self.id,)
            )

    def add(self, db: D | None = None) -> None:
        """Add the object to the library database. This object must be
        associated with a database; you can provide one via the `db`
        parameter or use the currently associated database.

        The object's `id` and `added` fields are set along with any
        current field values.
        """
        if db:
            self._db = db
        db = self._check_db(need_id=False)

        with db.transaction() as tx:
            new_id = tx.mutate(f"INSERT INTO {self._table} DEFAULT VALUES")
            self.id = new_id
            self.added = time.time()

            # Mark every non-null field as dirty and store.
            for key in self:
                if self[key] is not None:
                    self._dirty.add(key)
            self.store()

    # Formatting and templating.
    _formatter: type[FormattedMapping]

    def formatted(
        self,
        included_keys: str | list[str] = FormattedMapping.ALL_KEYS,
        for_path: bool = False,
    ) -> FormattedMapping:
        """Get a mapping containing all values on this object formatted
        as human-readable unicode strings.
        """
        return self._formatter(self, included_keys, for_path)

    def evaluate_template(self, fmt: str, for_path: bool = False) -> str:
        """Evaluate a format string using the object's fields.

        If `for_path` is true, then no new path separators are added to the template.
        """
        # Perform substitution.
        return get_template(fmt).substitute(
            self.formatted(for_path=for_path), self._template_funcs()
        )

    # Parsing.

    @classmethod
    def _parse(cls, key: str, string: str) -> Any:
        """Parse a string as a value for the given key."""
        if not isinstance(string, str):
            raise TypeError("_parse() argument must be a string")

        return cls._type(key).parse(string)

    def set_parse(self, key: str, string: str) -> None:
        """Set the object's key to a value represented by a string."""
        self[key] = self._parse(key, string)

    def __getstate__(self) -> JSONDict:
        """Return the state of the object for pickling.
        Remove the database connection as sqlite connections are not
        picklable.
        """
        return {
            k: v for k, v in self.__dict__.items() if k not in {"_db", "db"}
        }


# Database controller and supporting interfaces.


AnyModel = TypeVar("AnyModel", bound=Model)


class Results(Sequence[AnyModel]):
    """An item query result set. Iterating over the collection lazily
    constructs Model objects that reflect database rows.
    """

    def __init__(
        self,
        model_class: type[AnyModel],
        rows: list[sqlite3.Row],
        db: D,
        flex_rows: list[sqlite3.Row],
        query: Query | None = None,
        sort: Sort | None = None,
        limit: int | None = None,
    ) -> None:
        """Create a result set that will construct objects of type
        `model_class`.

        `model_class` is a subclass of `Model` that will be
        constructed. `rows` is a query result: a list of mappings. The
        new objects will be associated with the database `db`.

        If `query` is provided, it is used as a predicate to filter the
        results for a "slow query" that cannot be evaluated by the
        database directly. If `sort` is provided, it is used to sort the
        full list of results before returning. This means it is a "slow
        sort" and all objects must be built before returning the first
        one.
        """
        self.model_class = model_class
        self.rows = rows
        self.db = db
        self.query = query
        self.sort = sort
        self.limit = limit
        self.flex_rows = flex_rows

        # We keep a queue of rows we haven't yet consumed for
        # materialization. We preserve the original total number of
        # rows.
        self._rows = rows
        self._row_count = len(rows)

        # The materialized objects corresponding to rows that have been
        # consumed.
        self._objects: list[AnyModel] = []

    def _get_objects(self) -> Iterator[AnyModel]:
        """Construct and generate Model objects for they query. The
        objects are returned in the order emitted from the database; no
        slow sort is applied.

        For performance, this generator caches materialized objects to
        avoid constructing them more than once. This way, iterating over
        a `Results` object a second time should be much faster than the
        first.
        """

        # Index flexible attributes by the item ID, so we have easier access
        flex_attrs = self._get_indexed_flex_attrs()

        index = 0  # Position in the materialized objects.
        while index < len(self._objects) or self._rows:
            # Are there previously-materialized objects to produce?
            if index < len(self._objects):
                yield self._objects[index]
                index += 1

            # Otherwise, we consume another row, materialize its object
            # and produce it.
            else:
                while self._rows:
                    row = self._rows.pop(0)
                    obj = self._make_model(row, flex_attrs.get(row["id"], {}))
                    # If there is a slow-query predicate, ensurer that the
                    # object passes it.
                    if not self.query or self.query.match(obj):
                        self._objects.append(obj)
                        index += 1
                        yield obj
                        break

    def __iter__(self) -> Iterator[AnyModel]:
        """Construct and generate Model objects for all matching
        objects, in sorted order.
        """
        # Objects are pre-sorted (i.e., by the database).
        objects = self._get_objects()
        if self.sort:
            # Slow sort. Must build the full list first.
            objects = iter(self.sort.sort(list(objects)))

        if self.limit is not None:
            objects = islice(objects, self.limit)

        return objects

    def _get_indexed_flex_attrs(self) -> dict[int, FlexAttrs]:
        """Index flexible attributes by the entity id they belong to"""
        flex_values: dict[int, FlexAttrs] = {}
        for row in self.flex_rows:
            if row["entity_id"] not in flex_values:
                flex_values[row["entity_id"]] = {}

            flex_values[row["entity_id"]][row["key"]] = row["value"]

        return flex_values

    def _make_model(
        self, row: sqlite3.Row, flex_values: FlexAttrs = {}
    ) -> AnyModel:
        """Create a Model object for the given row"""
        cols = dict(row)
        values = {k: v for (k, v) in cols.items() if k[:4] != "flex"}

        # Construct the Python object
        return self.model_class(
            self.db, fixed_values=values, flex_values=flex_values
        )

    def __len__(self) -> int:
        """Get the number of matching objects."""
        if not self._rows:
            # Fully materialized. Just count the objects.
            return len(self._objects)

        if self.query:
            # A slow query. Fall back to testing every object.
            count = 0
            for obj in self:
                count += 1
            return count

        # A fast query. Just count the rows.
        return self._row_count

    def __nonzero__(self) -> bool:
        """Does this result contain any objects?"""
        return self.__bool__()

    def __bool__(self) -> bool:
        """Does this result contain any objects?"""
        return bool(len(self))

    @overload
    def __getitem__(self, index: int) -> AnyModel: ...

    @overload
    def __getitem__(self, index: slice) -> list[AnyModel]: ...

    def __getitem__(self, index: int | slice) -> AnyModel | list[AnyModel]:
        """Return indexed or sliced objects using standard sequence rules."""
        if isinstance(index, slice) or index < 0:
            return list(self)[index]

        if not self._rows and not self.sort:
            # Fully materialized and already in order. Just look up the
            # object.
            return self._objects[index]

        it = iter(self)
        try:
            for _ in range(index):
                next(it)
            return next(it)
        except StopIteration:
            raise IndexError(f"result index {index} out of range")

    def get(self) -> AnyModel | None:
        """Return the first matching object, or None if no objects
        match.
        """
        it = iter(self)
        try:
            return next(it)
        except StopIteration:
            return None


class Transaction:
    """A context manager for safe, concurrent access to the database.
    All SQL commands should be executed through a transaction.
    """

    _mutated = False
    """A flag storing whether a mutation has been executed in the
    current transaction.
    """

    def __init__(self, db: Database) -> None:
        self.db = db

    def __enter__(self) -> Transaction:
        """Begin a transaction. This transaction may be created while
        another is active in a different thread.
        """
        with self.db._tx_stack() as stack:
            first = not stack
            stack.append(self)
        if first:
            # Beginning a "root" transaction, which corresponds to an
            # SQLite transaction.
            self.db._db_lock.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        """Complete a transaction. This must be the most recently
        entered but not yet exited transaction. If it is the last active
        transaction, the database updates are committed.
        """
        # Beware of races; currently secured by db._db_lock
        self.db.revision += self._mutated
        with self.db._tx_stack() as stack:
            assert stack.pop() is self
            empty = not stack
        if empty:
            # Ending a "root" transaction. End the SQLite transaction.
            self.db._connection().commit()
            self._mutated = False
            self.db._db_lock.release()

        if (
            isinstance(exc_value, sqlite3.OperationalError)
            and exc_value.args[0] == "user-defined function raised exception"
        ):
            raise DBCustomFunctionError()

        return None

    def query(
        self, statement: str, subvals: Sequence[SQLiteType] = ()
    ) -> list[sqlite3.Row]:
        """Execute an SQL statement with substitution values and return
        a list of rows from the database.
        """
        cursor = self.db._connection().execute(statement, subvals)
        return cursor.fetchall()

    @contextmanager
    def _handle_mutate(self) -> Iterator[None]:
        """Handle mutation bookkeeping and database access errors.

        Yield control to mutation execution code. If execution succeeds,
        mark this transaction as mutated.
        """
        try:
            yield
        except sqlite3.OperationalError as e:
            # In two specific cases, SQLite reports an error while accessing
            # the underlying database file. We surface these exceptions as
            # DBAccessError so the application can abort.
            if e.args[0] == "unable to open database file":
                raise DBAccessError(
                    "unable to open database file. "
                    "Check that the parent directory exists and is writable."
                )
            elif e.args[0] == "attempt to write a readonly database":
                raise DBAccessError(
                    "attempt to write a readonly database. "
                    "Check file permissions: the database file or its directory "
                    "may not be writable."
                )
            raise
        else:
            self._mutated = True

    def mutate(
        self, statement: str, subvals: Sequence[SQLiteType] = ()
    ) -> int | None:
        """Run one write statement with shared mutation/error handling."""
        with self._handle_mutate():
            return self.db._connection().execute(statement, subvals).lastrowid

    def mutate_many(
        self, statement: str, subvals: Sequence[tuple[SQLiteType, ...]] = ()
    ) -> int | None:
        """Run batched writes with shared mutation/error handling."""
        with self._handle_mutate():
            return (
                self.db._connection().executemany(statement, subvals).lastrowid
            )

    def script(self, statements: str) -> None:
        """Execute a string containing multiple SQL statements."""
        # We don't know whether this mutates, but quite likely it does.
        self._mutated = True
        self.db._connection().executescript(statements)


@dataclass
class Migration(ABC):
    """Define a one-time data migration that runs during database startup."""

    CHUNK_SIZE: ClassVar[int] = 1000

    db: Database

    @cached_classproperty
    def name(cls) -> str:
        """Class name (except Migration) converted to snake case."""
        name = cls.__name__.removesuffix("Migration")  # type: ignore[attr-defined]
        return re.sub(r"(?<=[a-z])(?=[A-Z])", "_", name).lower()

    @contextmanager
    def with_row_factory(self, factory: type[NamedTuple]) -> Iterator[None]:
        """Temporarily decode query rows into a typed tuple shape."""
        original_factory = self.db._connection().row_factory
        self.db._connection().row_factory = lambda _, row: factory(*row)
        try:
            yield
        finally:
            self.db._connection().row_factory = original_factory

    def migrate_model(
        self, model_cls: type[Model], current_fields: set[str]
    ) -> None:
        """Run this migration once for a model's backing table."""
        table = model_cls._table
        if not self.db.migration_exists(self.name, table):
            self._before_migration_backup(table)
            self._migrate_data(model_cls, current_fields)
            self.db.record_migration(self.name, table)

    def _before_migration_backup(self, table: str) -> None:
        if not beets.config["create_backup_before_migrations"].get(bool):
            return

        # Skip migration if target table is empty
        with self.db.transaction() as tx:
            if not tx.query(f"SELECT 1 FROM {table} LIMIT 1"):
                return

        dest = os.fsdecode(self.db.path) + f"-before-{table}-{self.name}.bak"
        self.db.create_backup(dest)

        print(f"Created database backup at: {dest!r}.")

    @abstractmethod
    def _migrate_data(
        self, model_cls: type[Model], current_fields: set[str]
    ) -> None:
        """Migrate data for a specific model."""


class TableInfo(TypedDict):
    columns: set[str]
    migrations: set[str]


class Database:
    """A container for Model objects that wraps an SQLite database as
    the backend.
    """

    _models: Sequence[type[Model]] = ()
    """The Model subclasses representing tables in this database.
    """

    _migrations: Sequence[tuple[type[Migration], Sequence[type[Model]]]] = ()
    """Migrations that are to be performed for the configured models."""

    supports_extensions = hasattr(sqlite3.Connection, "enable_load_extension")
    """Whether or not the current version of SQLite supports extensions"""

    revision = 0
    """The current revision of the database. To be increased whenever
    data is written in a transaction.
    """

    path: Path

    def __init__(self, path: PathLike, timeout: float = 5.0) -> None:
        if sqlite3.threadsafety == 0:
            raise RuntimeError(
                "sqlite3 must be compiled with multi-threading support"
            )

        # Print tracebacks for exceptions in user defined functions
        # See also `self.add_functions` and `DBCustomFunctionError`.
        #
        # `if`: use feature detection because PyPy doesn't support this.
        if hasattr(sqlite3, "enable_callback_tracebacks"):
            sqlite3.enable_callback_tracebacks(True)

        self.path = Path(os.fsdecode(path))
        self.timeout = timeout

        self._connections: dict[int, sqlite3.Connection] = {}
        self._tx_stacks: defaultdict[int, list[Transaction]] = defaultdict(list)
        self._extensions: list[str] = []

        # A lock to protect the _connections and _tx_stacks maps, which
        # both map thread IDs to private resources.
        self._shared_map_lock = threading.Lock()

        # A lock to protect access to the database itself. SQLite does
        # allow multiple threads to access the database at the same
        # time, but many users were experiencing crashes related to this
        # capability: where SQLite was compiled without HAVE_USLEEP, its
        # backoff algorithm in the case of contention was causing
        # whole-second sleeps (!) that would trigger its internal
        # timeout. Using this lock ensures only one SQLite transaction
        # is active at a time.
        self._db_lock = threading.Lock()

        # Set up database schema.
        self._ensure_migration_state_table()
        for model_cls in self._models:
            self._make_table(model_cls._table, model_cls._fields)
            self._make_attribute_table(model_cls._flex_table)
            self._create_indices(model_cls._table, model_cls._indices)

        self._migrate()

    @cached_property
    def db_tables(self) -> dict[str, TableInfo]:
        column_queries = [
            f"""
                SELECT '{m._table}' AS table_name, 'columns' AS source, name
                FROM pragma_table_info('{m._table}')
            """
            for m in self._models
        ]
        with self.transaction() as tx:
            rows = tx.query(f"""
                {" UNION ALL ".join(column_queries)}
                UNION ALL
                SELECT table_name, 'migrations' AS source, name FROM migrations
            """)

        tables_data: dict[str, TableInfo] = defaultdict(
            lambda: TableInfo(columns=set(), migrations=set())
        )

        source: Literal["columns", "migrations"]
        for table_name, source, name in rows:
            tables_data[table_name][source].add(name)

        return tables_data

    # Primitive access control: connections and transactions.

    def _connection(self) -> Connection:
        """Get a SQLite connection object to the underlying database.
        One connection object is created per thread.
        """
        thread_id = threading.current_thread().ident
        # Help the type checker: ident can only be None if the thread has not
        # been started yet; but since this results from current_thread(), that
        # can't happen
        assert thread_id is not None

        with self._shared_map_lock:
            if thread_id in self._connections:
                return self._connections[thread_id]
            conn = self._create_connection()
            self._connections[thread_id] = conn
            return conn

    def _create_connection(self) -> Connection:
        """Create a SQLite connection to the underlying database.

        Makes a new connection every time. If you need to configure the
        connection settings (e.g., add custom functions), override this
        method.
        """
        # Make a new connection. The `sqlite3` module can't use
        # bytestring paths here on Python 3, so we need to
        # provide a `str` using `os.fsdecode`.
        conn = sqlite3.connect(
            os.fsdecode(self.path),
            timeout=self.timeout,
            # We have our own same-thread checks in _connection(), but need to
            # call conn.close() in _close()
            check_same_thread=False,
        )

        if sys.version_info >= (3, 12) and sqlite3.sqlite_version_info >= (
            3,
            29,
            0,
        ):
            # If possible, disable double-quoted strings
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DDL, False)
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)

        self.add_functions(conn)

        if self.supports_extensions:
            conn.enable_load_extension(True)

            # Load any extension that are already loaded for other connections.
            for path in self._extensions:
                conn.load_extension(path)

        # Access SELECT results like dictionaries.
        conn.row_factory = sqlite3.Row
        return conn

    # Two of these values are unused; they are only there so
    # that the function cache doesn't overlap when the config
    # values change.
    @staticmethod
    @functools.lru_cache(maxsize=1024)
    def _path_replace_impl(
        value: str,
        _path_sep_replace: str,
        _asciify_paths: bool,
        replacements: Replacements | None,
    ) -> str:
        return beets.util.normalize_value_for_path(value, replacements)

    def add_functions(self, conn: sqlite3.Connection) -> None:
        def regexp(value: Any, pattern: str) -> bool:
            if isinstance(value, bytes):
                value = value.decode()
            return re.search(pattern, str(value)) is not None

        def path_replace(value: str | None) -> str | None:
            if value is None:
                return None

            path_sep_replace = beets.config["path_sep_replace"].as_str()
            asciify_paths = bool(beets.config["asciify_paths"])

            if hasattr(self, "replacements"):
                replacements = tuple(self.replacements)
            else:
                replacements = None

            return Database._path_replace_impl(
                value, path_sep_replace, asciify_paths, replacements
            )

        def bytelower(bytestring: AnyStr | None) -> AnyStr | None:
            """A custom ``bytelower`` sqlite function so we can compare
            bytestrings in a semi case insensitive fashion.

            This is to work around sqlite builds are that compiled with
            ``-DSQLITE_LIKE_DOESNT_MATCH_BLOBS``. See
            ``https://github.com/beetbox/beets/issues/2172`` for details.
            """
            if bytestring is not None:
                return bytestring.lower()

            return bytestring

        def unidecode_null(value: str | None) -> str | None:
            """A ``unidecode`` wrapper that passes ``NULL`` values through.

            The ``unidecode`` function fails on ``None``, which SQLite will hand
            it whenever a queried column is ``NULL``..
            """
            if value is None:
                return None

            return unidecode(value)

        # Let sqlite make extra optimizations
        create_function = functools.partial(
            conn.create_function, deterministic=True
        )

        create_function("regexp", 2, regexp)
        create_function("unidecode", 1, unidecode_null)
        create_function("bytelower", 1, bytelower)
        create_function("path_replace", 1, path_replace)

    def _close(self) -> None:
        """Close the all connections to the underlying SQLite database
        from all threads. This does not render the database object
        unusable; new connections can still be opened on demand.
        """
        with self._shared_map_lock:
            while self._connections:
                _thread_id, conn = self._connections.popitem()
                conn.close()

    @contextmanager
    def _tx_stack(self) -> Generator[list[Transaction]]:
        """A context manager providing access to the current thread's
        transaction stack. The context manager synchronizes access to
        the stack map. Transactions should never migrate across threads.
        """
        thread_id = threading.current_thread().ident
        # Help the type checker: ident can only be None if the thread has not
        # been started yet; but since this results from current_thread(), that
        # can't happen
        assert thread_id is not None

        with self._shared_map_lock:
            yield self._tx_stacks[thread_id]

    def transaction(self) -> Transaction:
        """Get a :class:`Transaction` object for interacting directly
        with the underlying SQLite database.
        """
        return Transaction(self)

    def load_extension(self, path: str) -> None:
        """Load an SQLite extension into all open connections."""
        if not self.supports_extensions:
            raise ValueError(
                "this sqlite3 installation does not support extensions"
            )

        self._extensions.append(path)

        # Load the extension into every open connection.
        for conn in self._connections.values():
            conn.load_extension(path)

    # Schema setup and migration.

    def _make_table(self, table: str, fields: Mapping[str, types.Type]) -> None:
        """Set up the schema of the database. `fields` is a mapping
        from field names to `Type`s. Columns are added if necessary.
        """
        if table not in self.db_tables:
            # No table exists.
            columns = []
            for name, typ in fields.items():
                columns.append(f"{name} {typ.sql}")
            setup_sql = f"CREATE TABLE {table} ({', '.join(columns)});\n"
            self.db_tables[table]["columns"] = set(fields)
        else:
            # Table exists does not match the field set.
            setup_sql = ""
            current_fields = self.db_tables[table]["columns"]
            for name, typ in fields.items():
                if name not in current_fields:
                    setup_sql += (
                        f"ALTER TABLE {table} ADD COLUMN {name} {typ.sql};\n"
                    )

        with self.transaction() as tx:
            tx.script(setup_sql)

    def _make_attribute_table(self, flex_table: str) -> None:
        """Create a table and associated index for flexible attributes
        for the given entity (if they don't exist).
        """
        with self.transaction() as tx:
            tx.script(f"""
                CREATE TABLE IF NOT EXISTS {flex_table} (
                    id INTEGER PRIMARY KEY,
                    entity_id INTEGER,
                    key TEXT,
                    value TEXT,
                    UNIQUE(entity_id, key) ON CONFLICT REPLACE);
                CREATE INDEX IF NOT EXISTS {flex_table}_by_entity
                    ON {flex_table} (entity_id);
                """)

    def _create_indices(self, table: str, indices: Sequence[Index]) -> None:
        """Create indices for the given table if they don't exist."""
        with self.transaction() as tx:
            for index in indices:
                tx.script(
                    f"CREATE INDEX IF NOT EXISTS {index.name} "
                    f"ON {table} ({', '.join(index.columns)});"
                )

    # Generic migration state handling.

    def _ensure_migration_state_table(self) -> None:
        with self.transaction() as tx:
            tx.script("""
                CREATE TABLE IF NOT EXISTS migrations (
                    name TEXT NOT NULL,
                    table_name TEXT NOT NULL,
                    PRIMARY KEY(name, table_name)
                );
            """)

    def _migrate(self) -> None:
        """Perform any necessary migration for the database."""
        for migration_cls, model_classes in self._migrations:
            migration = migration_cls(self)
            for model_cls in model_classes:
                migration.migrate_model(
                    model_cls, self.db_tables[model_cls._table]["columns"]
                )

    def create_backup(self, dest: str) -> None:
        """Create a backup of the database at `dest`."""
        # Use the SQLite backup API so the copy is consistent even when the
        # database is open and may have a journal/WAL.
        dest_conn = sqlite3.connect(dest)
        with self.transaction():
            self._connection().backup(dest_conn)
        dest_conn.close()

    def migration_exists(self, name: str, table: str) -> bool:
        """Return whether a named migration has been marked complete."""
        return name in self.db_tables[table]["migrations"]

    def record_migration(self, name: str, table: str) -> None:
        """Set completion state for a named migration."""
        with self.transaction() as tx:
            tx.mutate(
                "INSERT INTO migrations(name, table_name) VALUES (?, ?)",
                (name, table),
            )

    # Querying.

    def _get_results(
        self,
        model_cls: type[AnyModel],
        query: Query | None = None,
        sort: Sort | None = None,
        limit: int | None = None,
    ) -> Results[AnyModel]:
        """Fetch the objects of type `model_cls` matching the given
        query. The query may be given as a string, string sequence, a
        Query object, or None (to fetch everything). `sort` is an
        `Sort` object.
        """
        query = query or TrueQuery()  # A null query.
        sort = sort or NullSort()  # Unsorted.
        where, subvals = query.clause()
        order_by = sort.order_clause()
        sql_limit = flex_limit = None
        if limit is not None:
            if sort.field_names - model_cls.all_db_fields:
                # sorting by at least one flexible attr.
                # Limit will be applied after slow field sort.
                flex_limit = limit
            else:
                sql_limit = limit

        table = model_cls._table
        _from = table
        if query.field_names & model_cls.other_db_fields:
            _from += f" {model_cls.relation_join}"

        # group by id to avoid duplicates when joining with the relation
        sql = (
            f"SELECT {table}.* "
            f"FROM ({_from}) "
            f"WHERE {where or 1} "
            f"GROUP BY {table}.id "
        )

        if order_by:
            # the sort field may exist in both 'items' and 'albums' tables
            # (when they are joined), causing ambiguous column OperationalError
            # if we try to order directly.
            # Since the join is required only for filtering, we can filter in
            # a subquery and order the result, which returns unique fields.
            select = f"{table}.* FROM ({sql}) {table}"
            if (
                sort.field_names & model_cls.other_db_fields
            ) - model_cls._getters().keys():
                # only applies to db fields on the other model
                select += f" {model_cls.relation_join}"

            sql = f"SELECT {select} ORDER BY {order_by} "

        if sql_limit is not None:
            sql += f"LIMIT {sql_limit}"

        # Fetch flexible attributes for items matching the main query.
        # Doing the per-item filtering in python is faster than issuing
        # one query per item to sqlite.
        flex_sql = (
            "SELECT * "
            f"FROM {model_cls._flex_table} "
            f"WHERE entity_id IN (SELECT id FROM ({sql}))"
        )

        with self.transaction() as tx:
            rows = tx.query(sql, subvals)
            flex_rows = tx.query(flex_sql, subvals)

        return Results(
            model_cls,
            rows,
            self,
            flex_rows,
            None if where else query,  # Slow query component.
            sort if sort.is_slow() else None,  # Slow sort component.
            flex_limit,
        )

    def _get(self, model_cls: type[AnyModel], id_: int) -> AnyModel | None:
        """Get a Model object by its id or None if the id does not exist."""
        return self._get_results(model_cls, MatchQuery("id", id_)).get()


class Index(NamedTuple):
    """A helper class to represent the index
    information in the database schema.
    """

    name: str
    columns: tuple[str, ...]
