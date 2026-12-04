"""Import a two-column CV file (potential in V, current in A) into cv_points."""
from __future__ import annotations

import json
import math

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from lib.db import reflect
from lib.ingest import ValidationError


def _fields(line: str) -> list[str]:
    """Split a line on ';', tab, blanks or ','. A decimal comma works with the first three."""
    if ";" in line:
        parts = line.split(";")
    elif "\t" in line:
        parts = line.split("\t")
    else:
        parts = line.split()
        if len(parts) != 2 or parts[0].endswith(","):
            parts = line.split(",")
    parts = [p.strip().strip('"').strip() for p in parts]
    while parts and not parts[-1]:  # trailing separator
        parts.pop()
    return parts


def _number(text: str) -> float | None:
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_cv_file(raw: bytes) -> pd.DataFrame:
    """File content -> columns point_index, x, y in file order. One header line is optional.

    Any other line that is not exactly two numbers rejects the whole file, so no point
    is ever dropped silently.
    """
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")

    lines = [(n, s.strip()) for n, s in enumerate(text.splitlines(), 1) if s.strip()]
    rows = []
    for i, (n, line) in enumerate(lines):
        fields = _fields(line)
        values = [_number(f) for f in fields]
        if len(values) == 2 and None not in values:
            rows.append(values)
        elif i == 0 and all(v is None for v in values):
            continue  # header
        else:
            raise ValidationError(f"Line {n} is not two numbers (V, A): {line[:80]!r}")
    if not rows:
        raise ValidationError("The file contains no data points.")
    df = pd.DataFrame(rows, columns=["x", "y"])
    df.insert(0, "point_index", range(len(df)))
    return df


def name_was_uploaded(engine: Engine, filename: str) -> bool:
    """True when the activity log shows an earlier upload of a file with this name."""
    query = sa.text("SELECT 1 FROM audit.write_log WHERE table_name = 'cv_points' "
                    "AND details ->> 'file' = :f LIMIT 1")
    with engine.connect() as conn:
        return conn.execute(query, {"f": filename}).first() is not None


def data_files_without_points(engine: Engine) -> list[dict]:
    """Measurements that are still waiting for their CV file, newest first."""
    query = sa.text(
        "SELECT m.data_file_id, m.measurement_id, s.sample_name, m.experiment_date, "
        "       m.scan_rate_mv_s "
        "FROM measurements m JOIN samples s USING (sample_id) "
        "WHERE NOT EXISTS (SELECT 1 FROM cv_points p WHERE p.data_file_id = m.data_file_id) "
        "ORDER BY m.data_file_id DESC LIMIT 1000")
    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(query).mappings()]


def insert_cv_file(engine: Engine, points: pd.DataFrame, *, data_file_id: int, actor: str,
                   filename: str, method: str = "upload") -> int:
    """Insert the points of an existing measurement's data file, in ONE transaction."""
    p, m = reflect(engine, "cv_points"), reflect(engine, "measurements")
    log = sa.text("INSERT INTO audit.write_log (actor, method, table_name, n_rows, details) "
                  "VALUES (:a, :m, 'cv_points', :n, CAST(:d AS jsonb))")
    with engine.begin() as conn:
        if conn.execute(sa.select(m.c.data_file_id)
                        .where(m.c.data_file_id == data_file_id)).first() is None:
            raise ValidationError(f"No measurement has data_file_id {data_file_id}. "
                                  "Create the measurement first.")
        if conn.execute(sa.select(p.c.point_index)
                        .where(p.c.data_file_id == data_file_id).limit(1)).first():
            raise ValidationError(f"data_file_id {data_file_id} already has points.")
        # two simultaneous uploads to one file are stopped by the primary key
        conn.execute(sa.insert(p), points.assign(data_file_id=data_file_id).to_dict("records"))
        conn.execute(log, {"a": actor, "m": method, "n": len(points),
                           "d": json.dumps({"data_file_id": data_file_id, "file": filename})})
    return data_file_id
