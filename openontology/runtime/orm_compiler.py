"""SQLAlchemy 2.0 Imperative Mapping compiler (belongs strictly to Runtime / PSM).

Dynamically compiles pure PIM ``Entity`` classes (which have zero SQLAlchemy imports)
into real SQLAlchemy 2.0 tables with native Joined-Table / Single-Table polymorphism.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import threading
from typing import Any, Literal, get_args, get_origin

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    TypeDecorator,
    inspect as sa_inspect,
)
from sqlalchemy.exc import NoInspectionAvailable
from sqlalchemy.orm import registry as sa_registry

from ..dsl import _UNSET, Entity, FieldMeta, Ontology, Value

# Runtime-internal SQLAlchemy mapper registry (never exposed to PIM layer)
_RUNTIME_REGISTRY = sa_registry()
_COMPILED_TABLES: dict[type[Entity], Table] = {}
_ORM_COMPILE_LOCK = threading.RLock()


class _ValueJSONType(TypeDecorator):
    """SQLAlchemy JSON column adapter for immutable Pydantic ``Value`` subclasses."""

    impl = JSON
    cache_ok = True

    def __init__(self, value_cls: type[Value]) -> None:
        super().__init__()
        self._value_cls = value_cls

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, self._value_cls):
            return value.model_dump(mode="json")
        if isinstance(value, dict):
            return self._value_cls.model_validate(value).model_dump(mode="json")
        raise TypeError(f"Expected {self._value_cls.__name__} or dict, got {type(value).__name__}")

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, self._value_cls):
            return value
        return self._value_cls.model_validate(value)


class _ValueListJSONType(TypeDecorator):
    """SQLAlchemy JSON column adapter for ``list[Value]`` fields (exact Pydantic round-trip)."""

    impl = JSON
    cache_ok = True

    def __init__(self, value_cls: type[Value]) -> None:
        super().__init__()
        self._value_cls = value_cls

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"Expected list[{self._value_cls.__name__}], got {type(value).__name__}")
        out: list[Any] = []
        for item in value:
            if isinstance(item, self._value_cls):
                out.append(item.model_dump(mode="json"))
            elif isinstance(item, dict):
                out.append(self._value_cls.model_validate(item).model_dump(mode="json"))
            else:
                raise TypeError(
                    f"Expected {self._value_cls.__name__} or dict in list, got {type(item).__name__}"
                )
        return out

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, list):
            return value
        out: list[Any] = []
        for item in value:
            if isinstance(item, self._value_cls):
                out.append(item)
            else:
                out.append(self._value_cls.model_validate(item))
        return out


class _UTCDateTime(TypeDecorator):
    """Timezone-aware UTC DateTime column (prevents SQLite naive/aware comparison TypeError)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is not None:
                return value.astimezone(timezone.utc)
            return value.replace(tzinfo=timezone.utc)
        return value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class _DecimalType(TypeDecorator):
    """Exact-precision Decimal column backed by String so SQLite preserves precision & JSON round-trips cleanly."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, Decimal):
            return str(value)
        return str(Decimal(str(value)))

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))


def _python_type_to_sa(tp: Any) -> Any:
    origin = get_origin(tp)
    if origin is Literal:
        lits = get_args(tp)
        if lits and all(isinstance(v, int) and not isinstance(v, bool) for v in lits):
            return Integer
        return String
    if origin in (list, tuple):
        args = get_args(tp)
        if len(args) == 1 and isinstance(args[0], type) and issubclass(args[0], Value):
            return _ValueListJSONType(args[0])
    if origin in (dict, list, tuple, set) or tp in (dict, list, tuple, Any):
        return JSON
    if isinstance(tp, type) and issubclass(tp, Value):
        return _ValueJSONType(tp)
    if tp is Decimal:
        return _DecimalType
    if tp is str:
        return String
    if tp is int:
        return Integer
    if tp is float:
        return Float
    if tp is bool:
        return Boolean
    if tp is datetime:
        return _UTCDateTime
    if tp is date:
        return Date
    return JSON


def _make_column(fmeta: FieldMeta, *, is_pk: bool) -> Column[Any]:
    sa_type = _python_type_to_sa(fmeta.base_type)
    kwargs: dict[str, Any] = {
        "primary_key": is_pk,
        "nullable": fmeta.nullable and not is_pk,
        "index": fmeta.index,
    }
    if fmeta.default is not _UNSET:
        kwargs["default"] = fmeta.default
    elif fmeta.default_factory is not None:
        kwargs["default"] = fmeta.default_factory
    return Column(fmeta.name, sa_type, **kwargs)


def _is_mapped(cls: type[Entity]) -> bool:
    try:
        sa_inspect(cls)
        return True
    except NoInspectionAvailable:
        return False


def _fresh_table(tablename: str, meta: Any, cols: list[Column[Any]]) -> Table:
    """Create a clean Table without accumulating duplicate Index objects on hot-reload."""
    existing = meta.tables.get(tablename)
    if existing is not None:
        meta.remove(existing)
    return Table(tablename, meta, *cols)


def compile_entity(cls: type[Entity]) -> Table:
    """Imperatively map a pure PIM ``Entity`` subclass onto SQLAlchemy 2.0 (thread-safe)."""
    with _ORM_COMPILE_LOCK:
        if cls in _COMPILED_TABLES and _is_mapped(cls):
            parent_existing: type[Entity] | None = cls.__oo_parent_entity__
            if parent_existing is not None and _is_mapped(parent_existing):
                p_mapper = sa_inspect(parent_existing)
                c_mapper = sa_inspect(cls)
                if p_mapper.polymorphic_map.get(cls.__name__) is not c_mapper:
                    p_mapper.polymorphic_map[cls.__name__] = c_mapper
            return _COMPILED_TABLES[cls]

        parent: type[Entity] | None = cls.__oo_parent_entity__
        meta = _RUNTIME_REGISTRY.metadata

        if parent is None:
            cols: list[Column[Any]] = []
            pk_name = cls.__oo_pk__
            for fname, fmeta in cls.__oo_own_fields__.items():
                cols.append(_make_column(fmeta, is_pk=(fname == pk_name)))
            discriminator = Column("_entity_type", String, nullable=False, index=True)
            cols.append(discriminator)
            tbl = _fresh_table(cls.__oo_tablename__, meta, cols)
            _RUNTIME_REGISTRY.map_imperatively(
                cls,
                tbl,
                polymorphic_on=tbl.c._entity_type,
                polymorphic_identity=cls.__name__,
            )
            _COMPILED_TABLES[cls] = tbl
            return tbl

        # Ensure parent is compiled first (topological order)
        parent_tbl = compile_entity(parent)

        if cls.__oo_own_fields__:
            # Joined-Table Inheritance
            pk_name = cls.__oo_pk__
            pk_meta = cls.__oo_fields__[pk_name]
            pk_sa_type = _python_type_to_sa(pk_meta.base_type)
            child_cols: list[Column[Any]] = [
                Column(pk_name, pk_sa_type, ForeignKey(f"{parent_tbl.name}.{pk_name}"), primary_key=True)
            ]
            for fname, fmeta in cls.__oo_own_fields__.items():
                if fname == pk_name:
                    continue
                child_cols.append(_make_column(fmeta, is_pk=False))
            tbl = _fresh_table(cls.__oo_tablename__, meta, child_cols)
            _RUNTIME_REGISTRY.map_imperatively(
                cls,
                tbl,
                inherits=parent,
                polymorphic_identity=cls.__name__,
            )
            _COMPILED_TABLES[cls] = tbl
            return tbl

        # Single-Table Inheritance (pure behavior/override subclass with no extra columns)
        _RUNTIME_REGISTRY.map_imperatively(
            cls,
            inherits=parent,
            polymorphic_identity=cls.__name__,
        )
        _COMPILED_TABLES[cls] = parent_tbl
        return parent_tbl


def compile_ontology_tables(ontology: Ontology) -> list[Table]:
    """Compile all registered PIM entities in ``ontology`` and return their unique SA tables."""
    with _ORM_COMPILE_LOCK:
        tables: list[Table] = []
        seen: set[str] = set()
        for cls in ontology.entities.values():
            tbl = compile_entity(cls)
            if tbl.name not in seen:
                seen.add(tbl.name)
                tables.append(tbl)
        return tables


def runtime_metadata():
    return _RUNTIME_REGISTRY.metadata
