"""Plotly figure builders.

Figures are plain dicts serialised to JSON and handed to plotly.js in the
browser. No graph_objects, because a dict is easier to read and to test.

The recurring rule here: a gap in the data must render as a gap. Plotly breaks a
line on `None`, which is exactly what we want -- a missing week should look
missing, not like a plunge to zero.
"""

from __future__ import annotations

from datetime import date as date_type
from typing import Any

from garmin_console.domain.energy import DayRecord, WeightReading, WeightTrend

# Deuteranopia-safe, and readable on both light and dark backgrounds.
COLOUR_IN = "#4C78A8"
COLOUR_OUT = "#F58518"
COLOUR_NET = "#54A24B"
COLOUR_WEIGHT = "#B279A2"
COLOUR_TREND = "#E45756"
COLOUR_MUTED = "#9AA0A6"

_LAYOUT: dict[str, Any] = {
    "margin": {"l": 55, "r": 20, "t": 30, "b": 40},
    "paper_bgcolor": "rgba(0,0,0,0)",
    "plot_bgcolor": "rgba(0,0,0,0)",
    "font": {"family": "system-ui, sans-serif", "size": 12},
    "hovermode": "x unified",
    "legend": {"orientation": "h", "y": -0.2},
    # These are daily series. Without pinning the tick format, Plotly infers a
    # datetime axis and happily labels midnight boundaries -- "12:00 Jul 30",
    # "00:00 Jul 31" -- which reads as sub-daily data that does not exist.
    "xaxis": {
        "gridcolor": "rgba(128,128,128,0.15)",
        "type": "date",
        "tickformat": "%-d %b",
    },
    "yaxis": {"gridcolor": "rgba(128,128,128,0.15)"},
}

# Padding either side of a single data point, so one weigh-in does not produce
# an axis zoomed to milliseconds.
SINGLE_POINT_PAD_DAYS = 14


def _layout(**overrides: Any) -> dict[str, Any]:
    layout = {k: (v.copy() if isinstance(v, dict) else v) for k, v in _LAYOUT.items()}
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(layout.get(key), dict):
            layout[key].update(value)
        else:
            layout[key] = value
    return layout


def empty_figure(message: str) -> dict[str, Any]:
    """A chart with nothing to show still says why."""
    return {
        "data": [],
        "layout": _layout(
            annotations=[
                {
                    "text": message,
                    "showarrow": False,
                    "xref": "paper",
                    "yref": "paper",
                    "x": 0.5,
                    "y": 0.5,
                    "font": {"color": COLOUR_MUTED, "size": 13},
                }
            ],
            xaxis={"visible": False},
            yaxis={"visible": False},
        ),
    }


def energy_balance_figure(
    records: list[DayRecord],
    rolling: list[tuple[date_type, float | None]],
) -> dict[str, Any]:
    """Calories in and out as bars, with net and its rolling average as lines."""
    if not records:
        return empty_figure("No data yet -- run your first sync")

    dates = [r.date.isoformat() for r in records]
    # Provisional days are shown, but faded: they are real, just not finished.
    opacity = [0.35 if r.is_provisional else 0.85 for r in records]

    traces: list[dict[str, Any]] = [
        {
            "type": "bar",
            "name": "Calories out",
            "x": dates,
            "y": [r.calories_out for r in records],
            "marker": {"color": COLOUR_OUT, "opacity": opacity},
            "hovertemplate": "%{y:.0f} kcal out<extra></extra>",
        },
        {
            "type": "bar",
            "name": "Calories in",
            "x": dates,
            "y": [r.calories_in for r in records],
            "marker": {"color": COLOUR_IN, "opacity": opacity},
            "hovertemplate": "%{y:.0f} kcal in<extra></extra>",
        },
        {
            "type": "scatter",
            "mode": "lines+markers",
            "name": "Net",
            "x": dates,
            # None where either side is missing, so the line breaks rather than
            # implying a day of zero intake.
            "y": [r.net for r in records],
            "yaxis": "y2",
            "line": {"color": COLOUR_NET, "width": 2},
            "connectgaps": False,
            "hovertemplate": "net %{y:+.0f} kcal<extra></extra>",
        },
    ]

    # On a short window Plotly picks 12-hour ticks, which the day-only format
    # then renders as duplicate labels ("31 Jul", "31 Jul"). Pin ticks to whole
    # days when the span is small; the automatic multi-day spacing is fine for
    # longer windows.
    span_days = (records[-1].date - records[0].date).days
    xaxis_ticks: dict[str, Any] = (
        {"dtick": 86_400_000} if span_days <= 14 else {}
    )

    has_net = any(r.net is not None for r in records)
    if any(value is not None for _, value in rolling):
        traces.append(
            {
                "type": "scatter",
                "mode": "lines",
                "name": "7-day average",
                "x": [d.isoformat() for d, _ in rolling],
                "y": [v for _, v in rolling],
                "yaxis": "y2",
                "line": {"color": COLOUR_NET, "width": 3, "dash": "dot"},
                "connectgaps": False,
                "hovertemplate": "7-day avg %{y:+.0f} kcal<extra></extra>",
            }
        )

    return {
        "data": traces,
        "layout": _layout(
            barmode="group",
            xaxis=xaxis_ticks,
            yaxis={"title": "kcal/day"},
            yaxis2={
                "title": "net kcal" if has_net else "",
                "overlaying": "y",
                "side": "right",
                "zeroline": True,
                "zerolinecolor": "rgba(128,128,128,0.5)",
                # With no intake logged there is no net series, and an empty
                # secondary axis renders a meaningless -1..4 scale beside the
                # real data.
                "visible": has_net,
            },
        ),
    }


def weight_figure(
    readings: list[WeightReading], trend: WeightTrend | None
) -> dict[str, Any]:
    """Weigh-ins, with the trend line only when one is warranted."""
    real = [r for r in readings if not r.is_carried_forward]
    carried = [r for r in readings if r.is_carried_forward]

    if not real and not carried:
        return empty_figure("No weigh-ins recorded")

    traces: list[dict[str, Any]] = []

    if real:
        traces.append(
            {
                "type": "scatter",
                "mode": "markers",
                "name": "Weigh-in",
                "x": [r.date.isoformat() for r in real],
                "y": [r.weight_kg for r in real],
                "marker": {"color": COLOUR_WEIGHT, "size": 9},
                "hovertemplate": "%{y:.2f} kg<extra></extra>",
            }
        )

    if carried:
        # Drawn distinctly: these are one reading repeated, not measurements.
        traces.append(
            {
                "type": "scatter",
                "mode": "markers",
                "name": "Carried forward",
                "x": [r.date.isoformat() for r in carried],
                "y": [r.weight_kg for r in carried],
                "marker": {
                    "color": COLOUR_MUTED,
                    "size": 8,
                    "symbol": "circle-open",
                },
                "hovertemplate": "%{y:.2f} kg (last known)<extra></extra>",
            }
        )

    if trend is not None:
        traces.append(
            {
                "type": "scatter",
                "mode": "lines",
                "name": f"Trend {trend.kg_per_week:+.2f} kg/week",
                "x": [trend.first_date.isoformat(), trend.last_date.isoformat()],
                "y": [trend.predict(trend.first_date), trend.predict(trend.last_date)],
                "line": {"color": COLOUR_TREND, "width": 2, "dash": "dash"},
                "hoverinfo": "skip",
            }
        )

    # A single weigh-in gives Plotly a zero-width x range, which it renders with
    # millisecond ticks ("23:59:59.999 Jul 27"). That looks like a bug rather
    # than like one measurement, so pad the axis explicitly.
    all_dates = sorted(r.date for r in readings)
    xaxis: dict[str, Any] = {}
    if all_dates and all_dates[0] == all_dates[-1]:
        from datetime import timedelta

        pad = timedelta(days=SINGLE_POINT_PAD_DAYS)
        xaxis["range"] = [
            (all_dates[0] - pad).isoformat(),
            (all_dates[0] + pad).isoformat(),
        ]

    return {
        "data": traces,
        "layout": _layout(yaxis={"title": "kg"}, xaxis=xaxis),
    }
