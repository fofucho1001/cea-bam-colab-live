"""Empty file templates for the upload options of the write page.

Table templates are built from the database structure, so they follow schema changes.
"""
from __future__ import annotations

import io

import pandas as pd
import sqlalchemy as sa

from lib.db import column_kind, has_default, is_required

CV_TEMPLATE = "V,A\n"
CV_EXAMPLE = "V,A\n-0.200,1.52e-06\n-0.190,1.61e-06\n-0.180,1.70e-06\n"

_FORMATS = {"integer": "whole number", "number": "number, decimal point", "date": "YYYY-MM-DD",
            "datetime": "YYYY-MM-DD HH:MM:SS", "boolean": "true / false", "text": "text"}


def template_columns(table: sa.Table) -> list[sa.Column]:
    """The columns a user fills in; IDs and time stamps set by the database are left out."""
    return [c for c in table.c if not has_default(c)]


def csv_template(table: sa.Table) -> str:
    return ",".join(c.name for c in template_columns(table)) + "\n"


def xlsx_template(table: sa.Table) -> bytes:
    buffer = io.BytesIO()
    pd.DataFrame(columns=[c.name for c in template_columns(table)]).to_excel(
        buffer, index=False, sheet_name=table.name[:31])
    return buffer.getvalue()


def column_guide(table: sa.Table) -> pd.DataFrame:
    rows = []
    for c in template_columns(table):
        kind = column_kind(c)
        fmt = _FORMATS[kind]
        if kind == "text" and getattr(c.type, "length", None):
            fmt += f", max {c.type.length} characters"
        notes = [c.comment] if c.comment else []
        notes += [f"ID from {fk.column.table.name}.{fk.column.name}" for fk in c.foreign_keys]
        rows.append({"column": c.name, "required": "yes" if is_required(c) else "no",
                     "format": fmt, "description": "; ".join(notes)})
    return pd.DataFrame(rows)
