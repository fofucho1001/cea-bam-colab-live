"""Public read page: browse, filter, plot, process and download any table or view."""
from __future__ import annotations

import datetime as dt
import os

import pandas as pd
import plotly.express as px
import sqlalchemy as sa
import streamlit as st

from lib.custom_functions import FUNCTIONS
from lib.db import column_kind, list_relations, make_engine, reflect, sort_columns

ROW_LIMIT = int(os.environ.get("READ_ROW_LIMIT", 50000))


@st.cache_resource
def engine():
    return make_engine("reader")


@st.cache_data(ttl=600)
def relations():
    return list_relations(engine())


@st.cache_resource(ttl=600)
def table(name: str) -> sa.Table:
    return reflect(engine(), name)


@st.cache_data(ttl=300)
def col_range(name: str, col: str):
    c = table(name).c[col]
    with engine().connect() as conn:
        return conn.execute(sa.select(sa.func.min(c), sa.func.max(c))).one()


@st.cache_data(ttl=300)
def distinct_values(name: str, col: str, cap: int = 200):
    c = table(name).c[col]
    with engine().connect() as conn:
        vals = conn.execute(sa.select(c).distinct().where(c.is_not(None))
                            .order_by(c).limit(cap + 1)).scalars().all()
    return vals if len(vals) <= cap else None  # None => too many, use free text


def where_clauses(name: str, filters: tuple) -> list:
    t, out = table(name), []
    for col, op, val in filters:
        c = t.c[col]
        if op == "between":
            out.append(c.between(*val))
        elif op == "ranges":  # several intervals: a row matches if it is in any of them
            out.append(sa.or_(*(c.between(lo, hi) for lo, hi in val)))
        elif op == "in":
            out.append(c.in_(val))
        elif op == "contains":
            out.append(sa.cast(c, sa.Text).ilike(f"%{val}%"))
        elif op == "contains_any":  # several search texts: a row matches if it has any of them
            out.append(sa.or_(*(sa.cast(c, sa.Text).ilike(f"%{v}%") for v in val)))
    return out


@st.cache_data(ttl=300, show_spinner="Querying database…")
def query(name: str, filters: tuple, limit: int) -> tuple[pd.DataFrame, int]:
    t, conds = table(name), where_clauses(name, filters)
    with engine().connect() as conn:
        total = conn.execute(sa.select(sa.func.count()).select_from(t).where(*conds)).scalar_one()
        # ordered by primary key (or VIEW_SORT_KEYS for views), so CV points keep their order
        rows = sa.select(t).where(*conds).order_by(*sort_columns(t)).limit(limit)
        df = pd.read_sql(rows, conn)
    return df, total


def multi_rows(col: str, key: str, what: str, draw) -> list:
    """Several filter rows for one column, with buttons to add and remove rows.
    draw(label, row_key, container) shows one row's widgets and returns its value, or None
    while the row is incomplete. Returns the values of the complete rows."""
    rows = st.session_state.setdefault(f"{key}_rows", [0])  # ids of the rows shown

    def add():
        rows.append(max(rows) + 1)

    def remove(rid):
        rows.remove(rid)

    values = []
    for rid in rows:
        c1, c2 = st.columns([20, 1], vertical_alignment="bottom")
        # row 0 keeps the old widget key, so an existing selection survives; the label is
        # fixed per row, since a changed label would reset the row when one above is removed
        label = col if rid == 0 else f"{col} (another {what})"
        value = draw(label, key if rid == 0 else f"{key}_{rid}", c1)
        if value is not None:
            values.append(value)
        if len(rows) > 1:
            c2.button("", icon=":material/close:", key=f"{key}_del_{rid}",
                      help=f"Remove this {what}", on_click=remove, args=(rid,))
    st.button(f"Add {col} {what}", icon=":material/add:", key=f"{key}_add", on_click=add,
              type="tertiary")
    return values


def add_ranges(filters: list, col: str, ranges: list):
    """One range keeps the plain 'between' filter; several are combined with OR.
    Sorted and de-duplicated, so the same set of ranges hits the query cache."""
    if len(ranges) == 1:
        filters.append((col, "between", ranges[0]))
    elif ranges:
        filters.append((col, "ranges", tuple(sorted(set(ranges)))))


def filter_widgets(name: str) -> tuple:
    t = table(name)
    chosen = st.multiselect("Filter on columns", t.c.keys(), key=f"fcols_{name}")
    filters = []
    for col in chosen:
        kind = column_kind(t.c[col])
        key = f"f_{name}_{col}"
        if kind in ("integer", "number"):
            lo, hi = col_range(name, col)
            if lo is None or lo == hi:
                st.caption(f"`{col}`: single value, no filter needed")
                continue
            cast = int if kind == "integer" else float
            lo, hi = cast(lo), cast(hi)
            add_ranges(filters, col, multi_rows(
                col, key, "range",
                lambda label, k, box: box.slider(label, lo, hi, (lo, hi), key=k)))
        elif kind in ("datetime", "date"):
            lo, hi = col_range(name, col)
            if lo is None:
                continue
            d0, d1 = (v.date() if isinstance(v, dt.datetime) else v for v in (lo, hi))
            tz = getattr(lo, "tzinfo", None)

            def date_row(label, k, box):
                sel = box.date_input(label, (d0, d1), min_value=d0, max_value=d1, key=k)
                # while only the first day of a range is picked, the row is incomplete
                return tuple(sel) if isinstance(sel, (tuple, list)) and len(sel) == 2 else None

            def datetime_row(label, k, box):
                # a date range plus a start time (on the first day) and an end time (on the
                # last day); the defaults 00:00 and 23:59 cover whole days
                b1, b2, b3 = box.columns([2, 1, 1])
                sel = date_row(label, k, b1)
                t0 = b2.time_input("from time", dt.time.min, step=60, key=f"{k}_t0")
                t1 = b3.time_input("to time", dt.time(23, 59), step=60, key=f"{k}_t1")
                if sel is None:
                    return None
                start = dt.datetime.combine(sel[0], t0.replace(second=0, microsecond=0),
                                            tzinfo=tz)
                # the end minute is included in full, e.g. "to 14:30" keeps 14:30:59
                end = dt.datetime.combine(sel[1], t1.replace(second=59, microsecond=999999),
                                          tzinfo=tz)
                if start > end:
                    box.warning("The start is after the end, so this range matches no rows.")
                return start, end

            add_ranges(filters, col, multi_rows(
                col, key, "range", date_row if kind == "date" else datetime_row))
        else:
            vals = distinct_values(name, col)
            if vals is not None:  # few distinct values: pick any number of them
                sel = st.multiselect(col, vals, key=key)
                if sel:
                    filters.append((col, "in", tuple(sel)))
            else:  # free text: several search texts, a row matches if it contains any
                texts = multi_rows(col, key, "search text",
                                   lambda label, k, box: box.text_input(
                                       f"{label} contains", key=k) or None)
                if len(texts) == 1:
                    filters.append((col, "contains", texts[0]))
                elif texts:
                    filters.append((col, "contains_any", tuple(sorted(set(texts)))))
    return tuple(filters)


def plot_tab(df: pd.DataFrame):
    if df.empty:
        st.info("No data to plot.")
        return
    numeric = df.select_dtypes("number").columns.tolist()
    others = [c for c in df.columns if c not in numeric]
    c1, c2, c3, c4, c5 = st.columns(5)
    kind = c1.selectbox("Chart", ["Scatter", "Line", "Bar", "Histogram", "Box"])
    x_index = df.columns.get_loc("x") if "x" in df.columns else 0
    x = c2.selectbox("X axis", df.columns, index=x_index)
    if kind == "Histogram":
        y = None
    else:
        y_default = ["y"] if "y" in numeric else (numeric[-1:] if numeric else [])
        y = c3.multiselect("Y axis", numeric, default=y_default)
    groupable = [c for c in others if c != x and 1 < df[c].nunique() <= 20]
    low_card_numeric = [c for c in numeric if c != x and df[c].nunique() <= 20]
    color_opts = [None] + others + low_card_numeric
    color = c4.selectbox("Colour by", color_opts,
                         index=color_opts.index(groupable[0]) if groupable else 0)
    # panels: text or numeric columns with 2-20 values (not the axes), skipping columns
    # that are 1:1 with the colour column (e.g. station vs station_name)
    panel_cols = groupable + [c for c in low_card_numeric
                              if c not in (y or []) and df[c].nunique() > 1]
    facet_opts = [None] + [c for c in panel_cols if c != color and
                           (not color or df.groupby(color)[c].nunique().max() > 1)]
    # default: split mixed long-format data (e.g. a 'variable' column) into panels;
    # numeric columns are offered but never chosen by default
    default_facet = next((i for i, c in enumerate(facet_opts) if c in groupable), 0)
    facet = c5.selectbox("Panels by", facet_opts, index=default_facet)
    if kind != "Histogram" and not y:
        st.info("Pick at least one numeric column for the Y axis.")
        return
    if kind == "Line" and len(y) > 1 and color:
        st.warning("With several Y columns, 'Colour by' is ignored.")
        color = None
    data = df.sort_values(x)
    if color and color in numeric:
        data = data.assign(**{color: data[color].astype(str)})
    fn = {"Line": px.line, "Scatter": px.scatter, "Bar": px.bar,
          "Histogram": px.histogram, "Box": px.box}[kind]
    kwargs = dict(x=x, color=color) if kind == "Histogram" else dict(x=x, y=y, color=color)
    if facet:
        # Plotly needs spacing <= 1/(rows - 1): shrink the gap when there are many panels
        n = data[facet].nunique()
        kwargs |= dict(facet_row=facet, facet_row_spacing=min(0.06, 0.5 / max(n - 1, 1)))
    fig = fn(data, **kwargs)
    if facet:
        fig.update_yaxes(matches=None)  # independent scales per panel
    n_panels = data[facet].nunique() if facet else 1
    fig.update_layout(height=max(550, 300 * n_panels), legend_title_text=color or "")
    st.plotly_chart(fig, use_container_width=True)


def group_options(df: pd.DataFrame, exclude: set[str]) -> list[str]:
    """Columns that make sensible groups: 2 to 20 distinct values."""
    return [c for c in df.columns if c not in exclude and 1 < df[c].nunique() <= 20]


def show_result(result, name: str, i: int = 0):
    """A DataFrame (table + CSV download) or a plotly figure."""
    if isinstance(result, pd.DataFrame):
        st.dataframe(result, use_container_width=True, hide_index=True)
        st.download_button("Download result (CSV)", result.to_csv(index=False).encode(),
                           f"{name}_result{i or ''}.csv", "text/csv",
                           icon=":material/download:", key=f"dl_result_{i}")
    else:
        st.plotly_chart(result, use_container_width=True, key=f"fig_result_{i}")


def functions_tab(df: pd.DataFrame, total: int, name: str):
    if df.empty:
        st.info("No data selected.")
        return
    label = st.selectbox("Function", list(FUNCTIONS), index=None,
                         placeholder="Choose a function")
    if not label:
        return
    func = FUNCTIONS[label]
    if func.__doc__:
        st.caption(func.__doc__)
    if len(df) < total:
        st.warning(f"Only {len(df):,} of {total:,} matching rows are used. "
                   "Increase 'Max rows' or narrow the filters.")
    kwargs = {}
    if getattr(func, "grouping", False):  # @register(..., grouping=True)
        opts = [None] + group_options(df, exclude={"x", "y", "point_index"})
        c1, c2 = st.columns(2)
        kwargs["color"] = c1.selectbox("Colour by", opts, key=f"fn_color_{label}")
        # None stays first in both lists; the colour column is not offered again as panels
        kwargs["facet"] = c2.selectbox("Panels by", [None] + [o for o in opts[1:]
                                                              if o != kwargs["color"]],
                                       key=f"fn_facet_{label}")
    for arg, text in getattr(func, "toggles", {}).items():  # @register(..., toggles={...})
        kwargs[arg] = st.toggle(text, key=f"fn_toggle_{label}_{arg}")
    try:
        result = func(df.copy(), **kwargs)
    except ValueError as e:
        st.error(str(e))
        return
    except Exception as e:  # a faulty function must not break the rest of the page
        st.error(f"'{label}' failed: {type(e).__name__}: {e}")
        return
    # several outputs: {"title": DataFrame or figure, ...}, shown in order
    items = result.items() if isinstance(result, dict) else [(None, result)]
    for i, (title, item) in enumerate(items):
        if title:
            st.subheader(title)
        show_result(item, name, i)


# ---------------------------------------------------------------- page
st.title(os.environ.get("APP_TITLE", "EOSC Data Portal"))

rels = relations()
if not rels:
    st.warning("The database has no tables yet.")
    st.stop()

labels = {r.name: f"{r.name}  ({r.kind})" for r in rels}
with st.sidebar:
    name = st.selectbox("Dataset", list(labels), format_func=labels.get)
    rel = next(r for r in rels if r.name == name)
    if rel.comment:
        st.caption(rel.comment)
    limit = st.number_input("Max rows", 100, ROW_LIMIT, min(10000, ROW_LIMIT), step=1000)

with st.expander("Filters", expanded=False, icon=":material/filter_alt:"):
    filters = filter_widgets(name)

df, total = query(name, filters, int(limit))
st.caption(f"Showing **{len(df):,}** of **{total:,}** matching rows")

tab_table, tab_plot, tab_custom, tab_schema = st.tabs(
    ["Table", "Plot", "Custom Functions", "Columns"])
with tab_table:
    st.dataframe(df, use_container_width=True, hide_index=True, height=520)
    c1, c2 = st.columns(2)
    c1.download_button("Download CSV", df.to_csv(index=False).encode(), f"{name}.csv",
                       "text/csv", icon=":material/download:")
    c2.download_button("Download JSON", df.to_json(orient="records", date_format="iso"),
                       f"{name}.json", "application/json", icon=":material/download:")
with tab_plot:
    plot_tab(df)
with tab_custom:
    functions_tab(df, total, name)
with tab_schema:
    st.dataframe(pd.DataFrame([{"column": c.name, "type": str(c.type), "nullable": c.nullable,
                                "description": c.comment or ""} for c in table(name).c]),
                 hide_index=True, use_container_width=True)
