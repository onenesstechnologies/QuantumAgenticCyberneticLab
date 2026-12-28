"""Chart and screenshot rendering for the QACC Lab.

The Lab shows charts and screenshots in the chat box and puts the files in the
user's dashboard so they can be downloaded. Rendering happens server side so
the same artefact is produced for every client and can be hashed.

matplotlib is imported lazily: the Lab must still boot on a host where it is
not installed, in which case the caller gets a labelled failure instead of an
import error at start-up.
"""
from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

BG = "#04060f"
PANEL = "#0a1128"
GRID = "#2a3a6b"      # matplotlib takes hex, not CSS rgba()
CY = "#38e6ff"
MG = "#c05cff"
GR = "#6dff9e"
AM = "#ffb347"
TXT = "#d8e6ff"
DIM = "#7d8db8"

PALETTE = [CY, MG, GR, AM, "#ff6b9d", "#7cfc00", "#ff4500", "#ffd700",
           "#00ffff", "#ff1493"]


def available() -> bool:
    """Is the renderer usable on this host?"""
    try:
        import matplotlib  # noqa: F401
        return True
    except Exception:
        return False


def _style(ax) -> None:
    ax.set_facecolor(PANEL)
    ax.figure.set_facecolor(BG)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=DIM, labelsize=8)
    ax.grid(True, color=GRID, linewidth=0.6, alpha=0.9)
    ax.set_axisbelow(True)


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight",
                facecolor=fig.get_facecolor())
    import matplotlib.pyplot as plt
    plt.close(fig)
    return buf.getvalue()


def render_chart(spec: Dict[str, Any]) -> bytes:
    """Render one chart spec to PNG bytes.

    spec = {"type": "bar"|"line"|"doughnut", "title": str,
            "labels": [str], "datasets": [{"label": str, "data": [float],
                                           "color": "#rrggbb"}]}
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ctype = str(spec.get("type", "bar")).lower()
    labels: List[str] = [str(x) for x in (spec.get("labels") or [])]
    datasets = spec.get("datasets") or []
    title = str(spec.get("title") or "chart")
    if not labels or not datasets:
        raise ValueError("chart needs labels and datasets")

    fig, ax = plt.subplots(figsize=(7.2, 4.0))
    _style(ax)
    x = range(len(labels))
    for i, ds in enumerate(datasets):
        data = [float(v) for v in (ds.get("data") or [])]
        color = ds.get("color") or PALETTE[i % len(PALETTE)]
        label = str(ds.get("label") or "series %d" % (i + 1))
        if ctype == "line":
            ax.plot(list(x), data, label=label, color=color, linewidth=2,
                    marker="o", markersize=4)
        else:
            ax.bar(list(x), data, label=label, color=color)
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels, rotation=20, ha="right")
    ax.set_title(title, color=TXT, fontsize=11, pad=12)
    leg = ax.legend(facecolor=PANEL, edgecolor=GRID, fontsize=8)
    for t in leg.get_texts():
        t.set_color(TXT)
    fig.tight_layout()
    return _png(fig)


def render_card(title: str, rows: List[List[Any]], note: str = "",
                subtitle: str = "") -> bytes:
    """Render a result table as an image - the screenshot of a lab result.

    rows is a list of [label, value] pairs (extra columns are allowed and are
    drawn as additional columns).
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ncol = max([len(r) for r in rows] + [2])
    fig, ax = plt.subplots(figsize=(7.6, 0.62 + 0.34 * max(1, len(rows))))
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(PANEL)
    ax.axis("off")

    ax.text(0.0, 1.02, str(title), color=CY, fontsize=13, fontweight="bold",
            transform=ax.transAxes, va="bottom")
    if subtitle:
        ax.text(0.0, 0.955, str(subtitle), color=DIM, fontsize=8.5,
                transform=ax.transAxes, va="bottom")

    top = 0.90
    step = 0.92 / max(1, len(rows))
    for i, row in enumerate(rows):
        y = top - i * step
        if i % 2 == 0:
            ax.add_patch(plt.Rectangle((-0.02, y - step * 0.42), 1.04, step * 0.86,
                                        color="#0d1b3a", transform=ax.transAxes,
                                        zorder=0))
        for j, cell in enumerate(row):
            col = 0.0 if j == 0 else (0.42 if j == 1 else 0.42 + 0.58 * (j - 1) / max(1, ncol - 2))
            ax.text(col, y, str(cell), color=(TXT if j == 0 else CY),
                    fontsize=9, transform=ax.transAxes, va="center",
                    fontweight=("bold" if j == 0 else "normal"))
    if note:
        ax.text(0.0, max(-0.02, top - len(rows) * step - 0.02), str(note),
                color=DIM, fontsize=7.5, transform=ax.transAxes, va="top")
    fig.tight_layout()
    return _png(fig)


def describe(spec: Dict[str, Any]) -> Dict[str, Any]:
    """A short, storable description of what was rendered."""
    return {
        "type": str(spec.get("type", "bar")),
        "title": str(spec.get("title") or ""),
        "labels": [str(x) for x in (spec.get("labels") or [])],
        "datasets": [{"label": str(d.get("label") or ""),
                      "data": [float(v) for v in (d.get("data") or [])]}
                     for d in (spec.get("datasets") or [])],
    }
