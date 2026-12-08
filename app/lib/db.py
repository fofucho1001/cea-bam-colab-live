"""Database access helpers (no Streamlit dependency, reused by scripts/ingest.py)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.engine import URL, Engine

Role = Literal["reader", "writer"]
SCHEMA = os.environ.get("DB_SCHEMA", "public")


def make_engine(role: Role, host: str | None = None, port: int | None = None) -> Engine:
    """Engine connecting as app_reader or app_writer (least privilege)."""
    url = URL.create(
        "postgresql+psycopg",
        username=f"app_{role}",
        password=os.environ[f"APP_{role.upper()}_PASSWORD"],
        host=host or os.environ.get("DB_HOST", "localhost"),
        port=int(port or os.environ.get("DB_PORT", 5432)),
        database=os.environ.get("DB_NAME", "portal"),
    )
    return sa.create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)


@dataclass(frozen=True)
class Relation:
    name: str
    kind: Literal["table", "view"]
    comment: str | None


def list_relations(engine: Engine, include_views: bool = True) -> list[Relation]:
    insp = sa.inspect(engine)
    rels = [Relation(t, "table", insp.get_table_comment(t, schema=SCHEMA).get("text"))
            for t in insp.get_table_names(schema=SCHEMA)]
    if include_views:
        rels += [Relation(v, "view", insp.get_table_comment(v, schema=SCHEMA).get("text"))
                 for v in insp.get_view_names(schema=SCHEMA)]
    return sorted(rels, key=lambda r: (r.kind != "view", r.name))  # views first


def reflect(engine: Engine, name: str) -> sa.Table:
    return sa.Table(name, sa.MetaData(), schema=SCHEMA, autoload_with=engine)


# Row order of views, which have no primary key (see db/init/03-views.sql).
# Without an entry here, the rows of a view come back in no particular order.
VIEW_SORT_KEYS: dict[str, tuple[str, ...]] = {
    "cv_data": ("data_file_id", "point_index"),
}


def sort_columns(table: sa.Table) -> list[sa.Column]:
    """Primary key of a table, or the sort key of a view from VIEW_SORT_KEYS."""
    if len(table.primary_key.columns):
        return list(table.primary_key.columns)
    return [table.c[c] for c in VIEW_SORT_KEYS.get(table.name, ()) if c in table.c]


Kind = Literal["integer", "number", "datetime", "date", "boolean", "text"]


def column_kind(col: sa.Column) -> Kind:
    t = col.type
    if isinstance(t, sa.Boolean):
        return "boolean"
    if isinstance(t, sa.Integer):
        return "integer"
    if isinstance(t, (sa.Numeric, sa.Float)):
        return "number"
    if isinstance(t, sa.DateTime):
        return "datetime"
    if isinstance(t, sa.Date):
        return "date"
    return "text"


def has_default(col: sa.Column) -> bool:
    """True when the database fills the column itself if it is omitted."""
    return col.server_default is not None or (
        col.primary_key and col.autoincrement in (True, "auto") and column_kind(col) == "integer"
    )


def is_required(col: sa.Column) -> bool:
    return not col.nullable and not has_default(col)
