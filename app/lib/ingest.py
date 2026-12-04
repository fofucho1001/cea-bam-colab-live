"""Validated, audited inserts. Shared by the write page and scripts/ingest.py."""
from __future__ import annotations

import csv
import io
import json
from itertools import groupby
from typing import Literal

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine

from lib.db import has_default, is_required, reflect

OnConflict = Literal["error", "skip"]


class ValidationError(ValueError):
    pass


def read_csv_bytes(raw: bytes) -> pd.DataFrame:
    """CSV with a comma, semicolon, tab or '|' separator (detected from the first lines).

    pandas' own sniffing (sep=None) can pick a letter as separator for one-column files.
    """
    head = raw[:4096].decode("utf-8-sig", errors="replace")
    try:
        sep = csv.Sniffer().sniff(head, delimiters=",;\t|").delimiter
    except csv.Error:
        sep = ","
    return pd.read_csv(io.BytesIO(raw), sep=sep, encoding="utf-8-sig")


def validate(table: sa.Table, df: pd.DataFrame) -> list[str]:
    """Return a list of human readable problems (empty list = OK)."""
    problems = []
    cols = set(table.c.keys())
    unknown = [c for c in df.columns if c not in cols]
    if unknown:
        problems.append(f"Unknown column(s): {', '.join(map(str, unknown))}. "
                        f"Allowed: {', '.join(table.c.keys())}")
    for col in table.c:
        if not is_required(col):
            continue
        if col.name not in df.columns:
            problems.append(f"Required column '{col.name}' is missing.")
        elif df[col.name].isna().any():
            rows = (df.index[df[col.name].isna()] + 1).tolist()[:10]
            problems.append(f"Required column '{col.name}' is empty in row(s) {rows}.")
    if df.empty:
        problems.append("No rows to insert.")
    return problems


def _records(table: sa.Table, df: pd.DataFrame) -> list[dict]:
    """DataFrame -> list of dicts with native Python values; NULLs on columns that
    have a database default are dropped so the default applies."""
    clean = df.astype(object).where(df.notna(), None)
    out = []
    for rec in clean.to_dict("records"):
        out.append({k: v for k, v in rec.items()
                    if not (v is None and has_default(table.c[k]))})
    return out


def insert_dataframe(engine: Engine, table_name: str, df: pd.DataFrame, *, actor: str,
                     method: str, on_conflict: OnConflict = "error",
                     new_ids: list[dict] | None = None) -> int:
    """Insert all rows in ONE transaction (all or nothing). Returns rows inserted.

    Pass a list as new_ids to receive, per inserted row and in submission order, the
    values of the table's identity columns (e.g. measurement_id and data_file_id).
    """
    table = reflect(engine, table_name)
    df = df.dropna(how="all")
    problems = validate(table, df)
    if problems:
        raise ValidationError("\n".join(problems))

    # executemany needs identical keys per batch -> batch neighbouring rows with the same
    # key set, which keeps the submission order
    batches = [list(recs) for _, recs in groupby(_records(table, df), key=lambda r: sorted(r))]

    identities = [c for c in table.c if c.identity is not None]
    inserted = 0
    created: list[dict] = []
    with engine.begin() as conn:
        for recs in batches:
            stmt = pg_insert(table)
            if on_conflict == "skip":
                stmt = stmt.on_conflict_do_nothing()
            if identities:
                stmt = stmt.returning(*identities, sort_by_parameter_order=True)
            else:
                stmt = stmt.returning(next(iter(table.c)))
            rows = conn.execute(stmt, recs).mappings().all()
            inserted += len(rows)
            if identities:
                created += [dict(row) for row in rows]
        conn.execute(
            sa.text("INSERT INTO audit.write_log (actor, method, table_name, n_rows, details) "
                    "VALUES (:a, :m, :t, :n, CAST(:d AS jsonb))"),
            {"a": actor, "m": method, "t": table_name, "n": inserted,
             "d": json.dumps({"submitted": len(df), "on_conflict": on_conflict})},
        )
    if new_ids is not None:
        new_ids.extend(created)
    return inserted
