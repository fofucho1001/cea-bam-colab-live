#!/usr/bin/env python
"""Upload the two-column CV file (potential in V, current in A) of a measurement into cv_points.

Create the measurement first and give its data_file_id. Rows are numbered 0, 1, 2... in file
order. The upload is validated, all-or-nothing, and recorded in the audit log.

On the VM (credentials stay on the server):
  docker compose cp run1.csv app:/tmp/run1.csv
  docker compose exec app python scripts/ingest_cv.py 3 /tmp/run1.csv --actor alice

From your own computer use client/portal_client.py instead (HTTPS API, no database access).
"""
import argparse
import getpass
import pathlib
import sys

import sqlalchemy as sa

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from lib.cv_upload import insert_cv_file, name_was_uploaded, parse_cv_file  # noqa: E402
from lib.db import make_engine  # noqa: E402
from lib.ingest import ValidationError  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("data_file_id", type=int, help="measurements.data_file_id")
    p.add_argument("file", type=pathlib.Path, help="CSV/TXT file with V and A columns")
    p.add_argument("--actor", default=getpass.getuser(), help="name recorded in the audit log")
    p.add_argument("--host", help="database host (default: DB_HOST or localhost)")
    p.add_argument("--port", type=int, help="database port (default: DB_PORT or 5432)")
    p.add_argument("--allow-repeat", action="store_true",
                   help="upload a file even if one with the same name was uploaded before")
    a = p.parse_args()

    engine = make_engine("writer", a.host, a.port)
    path = a.file
    try:
        points = parse_cv_file(path.read_bytes())
        if not a.allow_repeat and name_was_uploaded(engine, path.name):
            raise ValidationError(f"a file named {path.name!r} was uploaded before "
                                  "(use --allow-repeat to upload it again)")
        insert_cv_file(engine, points, data_file_id=a.data_file_id, actor=a.actor,
                       filename=path.name)
    except (OSError, ValidationError) as e:
        print(f"SKIPPED  {path}: {e}")
        return 1
    except sa.exc.DBAPIError as e:
        print(f"FAILED   {path}: database error, nothing inserted: {e.orig}")
        return 1
    print(f"OK       {path}: {len(points)} points -> data_file_id {a.data_file_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
