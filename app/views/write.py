"""Authenticated write page: spreadsheet-style manual entry, file upload, script docs, audit log."""
from __future__ import annotations

import io

import pandas as pd
import plotly.express as px
import sqlalchemy as sa
import streamlit as st

from lib.auth import require_admin
from lib.cv_upload import (data_files_without_points, insert_cv_file, name_was_uploaded,
                           parse_cv_file)
from lib.db import column_kind, has_default, is_required, list_relations, make_engine, reflect
from lib.ingest import ValidationError, insert_dataframe, read_csv_bytes, validate
from lib.templates import CV_EXAMPLE, CV_TEMPLATE, column_guide, csv_template, xlsx_template

st.title("Add data")
actor = require_admin()          # everything below is only reached by admins


@st.cache_resource
def engine():
    return make_engine("writer")


def editor_config(t: sa.Table):
    """Empty typed DataFrame + column config for st.data_editor."""
    dtypes = {"integer": "Int64", "number": "float", "boolean": "boolean",
              "datetime": "datetime64[ns]", "date": "datetime64[ns]", "text": "string"}
    cols = [c for c in t.c if not (c.primary_key and has_default(c))]
    empty = pd.DataFrame({c.name: pd.Series(dtype=dtypes[column_kind(c)]) for c in cols})
    cfg = {}
    with engine().connect() as conn:
        for c in cols:
            help_ = (c.comment or "") + (" (optional, database default)" if has_default(c) else "")
            if c.foreign_keys:
                ref = next(iter(c.foreign_keys)).column
                opts = conn.execute(sa.select(ref).order_by(ref).limit(1000)).scalars().all()
                cfg[c.name] = st.column_config.SelectboxColumn(
                    c.name, options=opts, required=is_required(c), help=help_)
            elif column_kind(c) == "date":
                cfg[c.name] = st.column_config.DateColumn(c.name, required=is_required(c), help=help_)
            else:
                cfg[c.name] = st.column_config.Column(c.name, required=is_required(c), help=help_)
    return empty, cfg


def do_insert(name, df, method, on_conflict):
    try:
        n = insert_dataframe(engine(), name, df, actor=actor, method=method,
                             on_conflict=on_conflict)
    except ValidationError as e:
        st.error(f"Nothing was inserted:\n\n{e}")
    except sa.exc.DBAPIError as e:
        st.error(f"The database rejected the data; nothing was inserted.\n\n"
                 f"`{getattr(e.orig, 'diag', None) and e.orig.diag.message_primary or e.orig}`")
    else:
        st.cache_data.clear()    # make the read page show new rows immediately
        skipped = len(df.dropna(how="all")) - n
        st.success(f"Inserted {n} row(s) into `{name}`"
                   + (f"; skipped {skipped} duplicate(s)." if skipped else "."))


def cv_file_upload():
    st.write("First create the measurement (table `measurements`, leave `data_file_id` empty). "
             "Then upload its file with two columns, **potential (V)** and **current (A)**, in "
             "the order measured. `point_index` is filled in automatically.")
    st.download_button("Download CV template (CSV)", CV_TEMPLATE, "cv_template.csv", "text/csv",
                       icon=":material/download:", on_click="ignore", key="tpl_cv")
    with st.expander("What the file should look like"):
        st.code(CV_EXAMPLE, language=None)
        st.caption("Potential in V, then current in A, one point per line. The header line is "
                   "optional. Comma, semicolon, tab or spaces can separate the two columns.")
    f = st.file_uploader("CV file", type=["csv", "txt", "dat", "tsv"], key="cv_file")
    if not f:
        return
    done = st.session_state.setdefault("cv_done", {})  # blocks inserting one upload twice
    if f.file_id in done:
        st.success(done[f.file_id])
        return
    raw = f.getvalue()
    try:
        points = parse_cv_file(raw)
    except ValidationError as e:
        st.error(f"The file cannot be imported:\n\n{e}")
        return

    st.write(f"Preview: **{len(points):,}** points, {points.x.min():g} to {points.x.max():g} V")
    fig = px.line(points, x="x", y="y", hover_data=["point_index"],
                  labels={"x": "Potential (V)", "y": "Current (A)"})
    fig.update_yaxes(exponentformat="SI")
    st.plotly_chart(fig, use_container_width=True)
    st.dataframe(points.head(10), hide_index=True)

    if name_was_uploaded(engine(), f.name):
        st.warning(f"A file named `{f.name}` was uploaded before. "
                   "Check that you are not uploading it twice.")

    waiting = {m["data_file_id"]: m for m in data_files_without_points(engine())}
    if not waiting:
        st.info("Every measurement already has its points. Create the measurement first.")
        return

    def describe(i):
        m = waiting[i]
        return (f"data_file_id {i} — measurement {m['measurement_id']}, {m['sample_name']}, "
                f"{m['experiment_date']}, {m['scan_rate_mv_s']:g} mV/s")

    file_id = st.selectbox("Measurement this file belongs to", list(waiting), index=None,
                           format_func=describe, key="cv_target")

    if st.button("Insert CV file", type="primary", disabled=file_id is None):
        try:
            insert_cv_file(engine(), points, data_file_id=file_id, actor=actor, filename=f.name)
        except ValidationError as e:
            st.error(f"Nothing was inserted:\n\n{e}")
        except sa.exc.DBAPIError as e:
            st.error(f"The database rejected the data; nothing was inserted.\n\n`{e.orig}`")
        else:
            st.cache_data.clear()
            done[f.file_id] = (f"Inserted {len(points):,} points from `{f.name}` into "
                               f"**data_file_id {file_id}**.")
            st.rerun()


tables = [r for r in list_relations(engine(), include_views=False)]
with st.sidebar:
    name = st.selectbox("Target table", [r.name for r in tables])
t = reflect(engine(), name)
req = [c.name for c in t.c if is_required(c)]
st.caption(f"Table `{name}` — required columns: {', '.join(f'`{c}`' for c in req) or 'none'}")

tab_manual, tab_upload, tab_cv, tab_script, tab_log = st.tabs(
    ["Manual entry", "Upload file", "CV file (V, A)", "Python script", "Activity log"])

with tab_cv:
    cv_file_upload()

with tab_manual:
    st.write("Type or paste rows (Ctrl+V from a spreadsheet works). Add rows with **+**.")
    empty, cfg = editor_config(t)
    edited = st.data_editor(empty, column_config=cfg, num_rows="dynamic",
                            use_container_width=True, key=f"editor_{name}", hide_index=True)
    skip = st.checkbox("Skip rows that already exist (unique constraint)", key="skip_manual")
    if st.button("Insert rows", type="primary", key="ins_manual"):
        do_insert(name, edited, "form", "skip" if skip else "error")

with tab_upload:
    st.write(f"Download a template for `{name}`, add one line per record under the column "
             "names, and upload it.")
    left, right = st.columns(2)
    left.download_button("Download CSV template", csv_template(t), f"{name}_template.csv",
                         "text/csv", icon=":material/download:", on_click="ignore",
                         key="tpl_csv", use_container_width=True)
    right.download_button(
        "Download Excel template", xlsx_template(t), f"{name}_template.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        icon=":material/download:", on_click="ignore", key="tpl_xlsx", use_container_width=True)
    with st.expander("Columns in this template"):
        st.dataframe(column_guide(t), hide_index=True, use_container_width=True)
    f = st.file_uploader("CSV, Excel or JSON file whose column names match the table",
                         type=["csv", "xlsx", "json"])
    if f:
        raw = f.getvalue()
        if f.name.endswith(".xlsx"):
            df = pd.read_excel(io.BytesIO(raw))
        elif f.name.endswith(".json"):
            df = pd.read_json(io.BytesIO(raw))
        else:
            df = read_csv_bytes(raw)
        st.write(f"Preview ({len(df):,} rows):")
        st.dataframe(df.head(50), use_container_width=True, hide_index=True)
        problems = validate(t, df)
        for p in problems:
            st.error(p)
        skip = st.checkbox("Skip rows that already exist (unique constraint)", key="skip_up")
        if st.button("Insert file", type="primary", disabled=bool(problems)):
            do_insert(name, df, "upload", "skip" if skip else "error")

with tab_script:
    st.markdown(f"""
Scripts write through the same validated, audited code path as this page.

**On the VM** (recommended – credentials never leave the server):
```bash
docker compose cp mydata.csv app:/tmp/mydata.csv
docker compose exec app python scripts/ingest.py {name} /tmp/mydata.csv --actor "$USER"
```

**Two-column CV files (V, A)** are added to an existing measurement, given by its `data_file_id`:
```bash
docker compose cp run1.csv app:/tmp/run1.csv
docker compose exec app python scripts/ingest_cv.py 3 /tmp/run1.csv --actor "$USER"
```

**From your own computer**, over HTTPS with the same administrator login, using `client/portal_client.py`
from the project (standard library only; the database is never opened to the internet):
```bash
export PORTAL_URL=https://<domain>  PORTAL_USER=alice     # you are asked for the password
python client/portal_client.py table {name} rows.csv         # rows of a table; prints new IDs
python client/portal_client.py cv 3 run1.csv                 # (V, A) file of data_file_id 3
```
```python
from portal_client import Portal
portal = Portal("https://<domain>", user="alice", password="...")
r = portal.insert_rows("measurements", df)                   # a DataFrame, list of dicts or CSV path
portal.upload_cv_file("run1.csv", r["ids"][0]["data_file_id"])
```

**On the VM, from Python code** (`docker compose exec app python`):
```python
import pandas as pd
from lib.db import make_engine
from lib.ingest import insert_dataframe

df = pd.DataFrame(...)                   # columns = table columns
insert_dataframe(make_engine("writer"), "{name}", df,
                 actor="my-pipeline", method="script", on_conflict="skip")
```
""")

with tab_log:
    with engine().connect() as conn:
        log = pd.read_sql(sa.text("SELECT at, actor, method, table_name, n_rows, details "
                                  "FROM audit.write_log ORDER BY at DESC LIMIT 100"), conn)
    st.dataframe(log, use_container_width=True, hide_index=True)
