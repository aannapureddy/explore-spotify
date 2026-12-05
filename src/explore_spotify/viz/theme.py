"""Shared Plotly look & feel. Import this module (pages do it via ``app.common``) to register the template.

Colour rules (validated reference palette, see CONTRIBUTING):
* Categorical: use ``CATEGORICAL`` in fixed order, never cycle; fold series beyond 8 into "Other".
  For scatter/choropleth-like forms where every pair is visible, cap at 3 hues.
* Sequential magnitude: ``SEQUENTIAL`` (one hue, light -> dark).
* Diverging (polarity): ``DIVERGING`` (blue <-> red, grey midpoint).
* Never a dual-axis chart; one y-scale per figure.
"""

from __future__ import annotations

import plotly.graph_objects as go
import plotly.io as pio

TEMPLATE_NAME = "explore_spotify"

CATEGORICAL = [
    "#257de0",  # blue
    "#f47230",  # orange
    "#00b894",  # aqua
    "#f2a600",  # yellow
    "#ee7fac",  # magenta
    "#008a17",  # green
    "#6a4ce2",  # violet
    "#ec4647",  # red
]
OTHER_COLOR = "#9c9c9c"

SEQUENTIAL = [
    "#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced", "#338ced",
    "#257de0", "#2370cd", "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e",
]  # fmt: skip
SEQUENTIAL_SCALE = [[i / (len(SEQUENTIAL) - 1), c] for i, c in enumerate(SEQUENTIAL)]

DIVERGING = ["#0e3d7e", "#257de0", "#9dc8f7", "#efefef", "#f5a9a9", "#ec4647", "#a32b2c"]
DIVERGING_SCALE = [[i / (len(DIVERGING) - 1), c] for i, c in enumerate(DIVERGING)]

STATUS = {"good": "#0aac23", "warning": "#fbb315", "serious": "#f18a59", "critical": "#dc3c3d"}

INK = "#191919"
INK_SECONDARY = "#666666"
GRID = "#e7e7e7"
AXIS = "#c2c2c2"
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'


def _template() -> go.layout.Template:
    t = go.layout.Template()
    t.layout = go.Layout(
        font=dict(family=FONT, color=INK, size=13),
        title=dict(
            font=dict(size=16),
            x=0,
            xanchor="left",
            xref="paper",
            y=1,
            yref="container",
            yanchor="top",
            pad=dict(t=14),
        ),
        colorway=CATEGORICAL,
        colorscale=dict(sequential=SEQUENTIAL_SCALE, diverging=DIVERGING_SCALE),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=8, r=8, t=84, b=8),
        hovermode="closest",
        hoverlabel=dict(font=dict(family=FONT)),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, title_text=""),
        xaxis=dict(gridcolor=GRID, linecolor=AXIS, zeroline=False, tickfont=dict(color=INK_SECONDARY)),
        yaxis=dict(gridcolor=GRID, linecolor=AXIS, zeroline=False, tickfont=dict(color=INK_SECONDARY)),
        geo=dict(
            showframe=False, showcoastlines=False, projection_type="natural earth", bgcolor="rgba(0,0,0,0)"
        ),
    )
    t.data.scatter = [go.Scatter(line=dict(width=2), marker=dict(size=8))]
    t.data.bar = [go.Bar(marker=dict(line=dict(width=0)))]
    return t


pio.templates[TEMPLATE_NAME] = _template()
pio.templates.default = f"plotly_white+{TEMPLATE_NAME}"


def color_map(keys: list[str], max_series: int = 8) -> dict[str, str]:
    """Stable entity -> colour mapping; keys beyond ``max_series`` get the neutral 'Other' grey.

    Pass keys in a stable order (e.g. sorted by overall total, not by the current filter) so a
    filter never repaints surviving series.
    """
    return {k: (CATEGORICAL[i] if i < min(max_series, 8) else OTHER_COLOR) for i, k in enumerate(keys)}


def invert_rank_axis(fig: go.Figure, max_rank: int | None = None) -> go.Figure:
    """Chart positions: #1 at the top."""
    fig.update_yaxes(autorange="reversed" if max_rank is None else None)
    if max_rank is not None:
        fig.update_yaxes(range=[max_rank + 0.5, 0.5])
    return fig


def fmt_int(n: float | int | None) -> str:
    if n is None:
        return "–"
    n = float(n)
    for div, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= div:
            return f"{n / div:.1f}{suffix}"
    return f"{n:,.0f}"


def fmt_duration_ms(ms: float | int | None) -> str:
    if ms is None:
        return "–"
    hours = float(ms) / 3_600_000
    return f"{hours:,.0f} h" if hours >= 10 else f"{hours * 60:,.0f} min"
