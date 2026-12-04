#!/usr/bin/env python
"""Load data into the portal from your own computer over HTTPS (standard library only).

Settings (environment variables, or the matching options):
  PORTAL_URL       e.g. https://data.example.org
  PORTAL_USER      administrator name      } password mode (AUTH_MODE=password); the password is
  PORTAL_PASSWORD  administrator password  } asked for when PORTAL_PASSWORD is not set
  PORTAL_TOKEN     OpenID Connect access token (AUTH_MODE=oidc)

Command line:
  python portal_client.py table measurements measurements.csv   rows of any table (CSV or .json);
                                                                prints the new IDs
  python portal_client.py cv 3 data/run1.csv                    two-column (V, A) file of the
                                                                measurement with data_file_id 3

From Python:
  from portal_client import Portal
  portal = Portal("https://data.example.org", user="alice", password="...")
  r = portal.insert_rows("measurements", [{"sample_id": 1, ...}])   rows, a DataFrame or a CSV path
  portal.upload_cv_file("run1.csv", r["ids"][0]["data_file_id"])
"""
from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import pathlib
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class PortalError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class Portal:
    def __init__(self, url: str, user: str | None = None, password: str | None = None,
                 token: str | None = None, verify: bool = True):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" and parsed.hostname not in LOCAL_HOSTS:
            raise ValueError("Use an https:// address: credentials must not travel unencrypted.")
        self.base = url.rstrip("/")
        if token:
            self._auth = f"Bearer {token}"
        elif user and password is not None:
            self._auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        else:
            raise ValueError("Give either token=... or user=... and password=...")
        self._context = None if verify else ssl._create_unverified_context()

    def _post(self, path: str, query: dict, body: bytes, content_type: str) -> dict:
        url = f"{self.base}{path}?{urllib.parse.urlencode(query)}"
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": self._auth, "Content-Type": content_type})
        try:
            with urllib.request.urlopen(request, timeout=300, context=self._context) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try:
                raw = json.loads(raw)["detail"]
            except (ValueError, KeyError, TypeError):
                pass
            raise PortalError(e.code, str(raw)) from None

    def upload_cv_file(self, path, data_file_id: int, *, allow_repeat: bool = False) -> dict:
        """Upload the two-column (V, A) file of an existing measurement, identified by its
        data_file_id; returns {"data_file_id", "n_points", "filename"}."""
        path = pathlib.Path(path)
        return self._post("/api/cv-files",
                          {"data_file_id": int(data_file_id), "filename": path.name,
                           "allow_repeat": str(allow_repeat).lower()},
                          path.read_bytes(), "application/octet-stream")

    def insert_rows(self, table: str, rows, *, on_conflict: str = "error") -> dict:
        """Insert rows into a table. rows: list of dicts, a pandas DataFrame, or a .csv/.json path.

        Returns {"table", "inserted", "submitted", "ids"}; ids has one dict of new IDs per
        inserted row, in the order submitted."""
        query = {"on_conflict": on_conflict}
        path = f"/api/tables/{urllib.parse.quote(table)}"
        if isinstance(rows, (str, os.PathLike)):
            p = pathlib.Path(rows)
            kind = "application/json" if p.suffix.lower() == ".json" else "text/csv"
            return self._post(path, query, p.read_bytes(), kind)
        if hasattr(rows, "to_json"):  # DataFrame
            body = rows.to_json(orient="records", date_format="iso").encode()
        else:
            body = json.dumps(list(rows), default=str).encode()
        return self._post(path, query, body, "application/json")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--url", default=os.environ.get("PORTAL_URL"))
    p.add_argument("--user", default=os.environ.get("PORTAL_USER"))
    p.add_argument("--insecure", action="store_true",
                   help="do not verify the TLS certificate (only for a local test server)")
    sub = p.add_subparsers(dest="command", required=True)
    cv = sub.add_parser("cv", help="upload the two-column (V, A) file of a measurement")
    cv.add_argument("data_file_id", type=int, help="measurements.data_file_id")
    cv.add_argument("file", type=pathlib.Path)
    cv.add_argument("--allow-repeat", action="store_true",
                    help="upload a file even if one with the same name was uploaded before")
    tb = sub.add_parser("table", help="insert rows from a CSV or JSON file into a table")
    tb.add_argument("table")
    tb.add_argument("file", type=pathlib.Path)
    tb.add_argument("--on-conflict", choices=["error", "skip"], default="error")
    a = p.parse_args()

    if not a.url:
        p.error("set PORTAL_URL or pass --url")
    token = os.environ.get("PORTAL_TOKEN")
    user, password = a.user, os.environ.get("PORTAL_PASSWORD")
    if not token:
        user = user or input("Username: ")
        password = password if password is not None else getpass.getpass("Password: ")
    portal = Portal(a.url, user=user, password=password, token=token, verify=not a.insecure)

    try:
        if a.command == "cv":
            r = portal.upload_cv_file(a.file, a.data_file_id, allow_repeat=a.allow_repeat)
            print(f"OK       {a.file}: {r['n_points']} points -> data_file_id {r['data_file_id']}")
        else:
            r = portal.insert_rows(a.table, a.file, on_conflict=a.on_conflict)
            print(f"OK       {a.file}: inserted {r['inserted']} of {r['submitted']} row(s) "
                  f"into {r['table']}")
            for ids in r["ids"]:
                print("         " + ", ".join(f"{k}={v}" for k, v in ids.items()))
    except (PortalError, OSError) as e:
        print(f"FAILED   {a.file}: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
