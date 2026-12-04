"""For every line of runs.csv: create the measurement, then upload its (V, A) file."""
import csv
import json
import pathlib
import sys
from getpass import getpass

from portal_client import Portal, PortalError

URL = "https://88-46-189-216.sslip.io"
USER = "your-admin-name"
FOLDER = pathlib.Path(r"C:\Users\you\cv_data")    # runs.csv and the CV files
PROGRESS = FOLDER / "uploaded.json"              # remembers what is already done

portal = Portal(URL, user=USER, password=getpass("Password: "))
done = json.loads(PROGRESS.read_text()) if PROGRESS.exists() else {}


def save():
    PROGRESS.write_text(json.dumps(done, indent=2))


with open(FOLDER / "runs.csv", newline="", encoding="utf-8-sig") as f:
    separator = ";" if ";" in f.readline() else ","
    f.seek(0)
    runs = list(csv.DictReader(f, delimiter=separator))

for run in runs:
    name = run.pop("file")
    entry = done.get(name)
    if entry and entry.get("uploaded"):
        print(f"skip     {name}: already uploaded")
        continue
    try:
        if not (FOLDER / name).is_file():
            raise FileNotFoundError("file not found")
        if entry is None:                    # 1) the measurement
            row = {column: value for column, value in run.items() if value}
            entry = done[name] = portal.insert_rows("measurements", [row])["ids"][0]
            save()
        result = portal.upload_cv_file(FOLDER / name, entry["data_file_id"])    # 2) its points
        entry["uploaded"] = True
        save()
        print(f"OK       {name}: {result['n_points']} points, "
              f"measurement_id {entry['measurement_id']}, data_file_id {entry['data_file_id']}")
    except (PortalError, OSError) as e:
        print(f"FAILED   {name}: {e}")
        if isinstance(e, PortalError) and e.status in (401, 429):
            break                            # wrong login: do not keep trying
