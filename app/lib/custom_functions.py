"""Custom treatment functions for the "Custom Functions" tab of the read page.

To add one, write a function below the registry code and put @register("Label") above it.

  * It receives a copy of the data the visitor selected (dataset + filters + max rows)
    as a pandas DataFrame.
  * It returns a pandas DataFrame (shown as a downloadable table) or a plotly figure,
    or a dict {"title": DataFrame or figure, ...} to show several results in order.
  * With @register("Label", grouping=True) the page shows "Colour by" and "Panels by"
    selectors and passes the chosen column names as color=... and facet=... (or None).
  * With @register("Label", toggles={"name": "Label of the switch"}) the page shows one
    on/off switch per entry and passes name=True/False.
  * Raise ValueError("...") to show a message, e.g. when required columns are missing.

After editing, rebuild the app:  docker compose up -d --build app
"""
from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd
import plotly.express as px

FUNCTIONS: dict[str, Callable] = {}


def register(label: str, grouping: bool = False, toggles: dict[str, str] | None = None):
    """Add the decorated function to the list shown in the web page."""
    def decorator(func: Callable) -> Callable:
        func.grouping = grouping
        func.toggles = toggles or {}
        FUNCTIONS[label] = func
        return func
    return decorator


# ---------------------------------------------------------------- functions

@register("Summary statistics")
def summary_statistics(df: pd.DataFrame) -> pd.DataFrame:
    """Count, mean, spread and range of every numeric column."""
    numeric = df.select_dtypes("number")
    if numeric.empty:
        raise ValueError("The selected data has no numeric columns.")
    return numeric.describe().T.rename_axis("column").reset_index()


def linear_fits(data: pd.DataFrame, x: str, y: str, by: list[str]) -> pd.DataFrame:
    """Least-squares line y = slope * x + intercept for each group of `by` (one fit over
    everything when `by` is empty). Groups with fewer than 2 distinct x values are skipped."""
    groups = data.groupby(by, dropna=False, sort=True) if by else [((), data)]
    rows = []
    for key, g in groups:
        g = g.dropna(subset=[x, y])
        if g[x].nunique() < 2:
            continue
        slope, intercept = np.polyfit(g[x], g[y], 1)
        ss_res = ((g[y] - (slope * g[x] + intercept)) ** 2).sum()
        ss_tot = ((g[y] - g[y].mean()) ** 2).sum()
        rows.append({**dict(zip(by, key)),
                     "slope": slope, "intercept": intercept,
                     "r2": 1 - ss_res / ss_tot if ss_tot > 0 else np.nan,
                     "n_points": len(g), f"{x}_min": g[x].min(), f"{x}_max": g[x].max()})
    return pd.DataFrame(rows, columns=by + ["slope", "intercept", "r2", "n_points",
                                            f"{x}_min", f"{x}_max"])


@register("Proxy-thermopower", grouping=True,
          toggles={"show_fit": "Show linear fit parameters (slope, intercept, r²)"})
def proxy_thermopower(df: pd.DataFrame, color: str | None = None,
                      facet: str | None = None, show_fit: bool = False) -> dict:
    """Peak potentials of each CV curve and their half-point Ep1/2 against temperature.
    Epa = potential at the maximum current, Epc = potential at the minimum current,
    Ep1/2 = (Epa + Epc) / 2. One curve = one data file, further split by Colour/Panels by.
    Ep1/2 is fitted linearly against temperature for each Colour/Panels combination that
    has at least 2 temperatures; the slope is the proxy thermopower dEp1/2/dT.
    Needs the columns temperature_k, x and y (e.g. the cv_data view)."""
    missing = [c for c in ("temperature_k", "x", "y") if c not in df.columns]
    if missing:
        raise ValueError("Proxy-thermopower needs the columns temperature_k, x and y; "
                         f"missing: {', '.join(missing)}. Choose a dataset such as cv_data.")
    df = df.dropna(subset=["temperature_k", "x", "y"])
    if df.empty:
        raise ValueError("No rows with temperature_k, x and y all filled in.")
    if facet and df[facet].nunique() > 20:
        raise ValueError(f"'{facet}' has more than 20 values: too many panels.")

    # one curve per data file (when present) and per chosen colour/panel value
    keys = list(dict.fromkeys(
        [c for c in ("data_file_id", color, facet) if c] + ["temperature_k"]))
    groups = df.groupby(keys, sort=True, dropna=False)
    i_max, i_min = groups["y"].idxmax(), groups["y"].idxmin()
    peaks = pd.DataFrame({
        "epa_v": df.loc[i_max, "x"].to_numpy(),
        "ipa_a": df.loc[i_max, "y"].to_numpy(),
        "epc_v": df.loc[i_min, "x"].to_numpy(),
        "ipc_a": df.loc[i_min, "y"].to_numpy(),
        "n_points": groups.size().to_numpy(),
    }, index=i_max.index).reset_index()
    peaks["ep_half_v"] = (peaks["epa_v"] + peaks["epc_v"]) / 2
    peaks["delta_ep_v"] = peaks["epa_v"] - peaks["epc_v"]
    peaks = peaks[keys + ["epa_v", "epc_v", "ep_half_v", "delta_ep_v",
                          "ipa_a", "ipc_a", "n_points"]]

    # Ep1/2 against temperature: mean over the curves at each temperature
    sets = list(dict.fromkeys(c for c in (color, facet) if c and c != "temperature_k"))
    vs_t = (peaks.groupby(sets + ["temperature_k"], dropna=False)["ep_half_v"]
            .agg(ep_half_v="mean", ep_half_std_v="std", n_curves="size").reset_index())

    # linear fit of Ep1/2 against T for each data set (colour x panel), over all its curves
    fits = linear_fits(peaks, "temperature_k", "ep_half_v", sets)
    fits = fits.rename(columns={"intercept": "intercept_v", "n_points": "n_curves",
                                "temperature_k_min": "t_min_k", "temperature_k_max": "t_max_k"})
    fits.insert(len(sets), "slope_mv_per_k", fits.pop("slope") * 1000)

    # plot: points per curve + fitted lines, with the same colours and panels
    # numeric colours become discrete text; colouring by temperature uses a copy, as the
    # x axis must stay numeric
    colour = "T (K)" if color == "temperature_k" else color

    def discrete(d: pd.DataFrame) -> pd.DataFrame:
        if color and pd.api.types.is_numeric_dtype(peaks[color]):
            d = d.assign(**{colour: d[color].astype(str)})
        return d

    plot = discrete(peaks.sort_values("temperature_k"))
    orders = {c: list(plot[c].drop_duplicates().sort_values())
              for c in dict.fromkeys(c for c in (colour, facet) if c)}
    palette = px.colors.qualitative.Plotly
    colour_map = ({v: palette[i % len(palette)] for i, v in enumerate(orders[colour])}
                  if colour else None)
    style = dict(color=colour, facet_row=facet, category_orders=orders,
                 color_discrete_map=colour_map,
                 labels={"temperature_k": "Temperature (K)", "ep_half_v": "Ep½ (V)"})
    fig = px.scatter(plot, x="temperature_k", y="ep_half_v",
                     hover_data=[k for k in keys if k != colour] + ["epa_v", "epc_v"], **style)
    if not fits.empty:
        line = fits.assign(**{"slope": fits["slope_mv_per_k"] / 1000})
        line = pd.concat([line.assign(temperature_k=line["t_min_k"]),
                          line.assign(temperature_k=line["t_max_k"])])
        line["ep_half_v"] = line["slope"] * line["temperature_k"] + line["intercept_v"]
        line = discrete(line)
        if color == "temperature_k":  # fits span all temperatures: draw them in grey
            line = line.drop(columns=colour)
        if facet:  # every panel must exist in both figures so the axes line up
            absent = set(orders[facet]) - set(line[facet])
            pad = plot[plot[facet].isin(absent)].drop_duplicates(facet)
            line = pd.concat([line, pad.assign(ep_half_v=np.nan)])
        line_style = style | ({"color": None} if colour not in line else {})
        lines = px.line(line.sort_values("temperature_k"), x="temperature_k", y="ep_half_v",
                        hover_data={"slope_mv_per_k": ":.3f", "r2": ":.4f"}, **line_style)
        for trace in lines.data:
            trace.update(showlegend=False, line_dash="dash")
            if colour not in line:
                trace.update(line_color="grey")
            fig.add_trace(trace)
    if facet:
        fig.update_yaxes(matches=None)
    n_panels = plot[facet].nunique() if facet else 1
    fig.update_layout(height=max(450, 300 * n_panels))

    out = {"Ep½ against temperature (dashed: linear fits)": fig}
    if show_fit:
        out["Linear fit of Ep½ against temperature"] = (
            fits if not fits.empty else
            pd.DataFrame({"message": ["No data set has at least 2 temperatures to fit."]}))
    out["Ep½ by temperature (mean over curves)"] = vs_t
    out["Peak potentials of each curve"] = peaks
    return out
