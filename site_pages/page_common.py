"""Shared app-level helpers used by the extracted page modules (site revamp Batch 3).

Moved byte-identical from app.py. `_season_week_controls` takes `df` as a parameter
(app.py closed over the module-level df); each page binds its own df via a thin closure
so the extracted tab bodies stay byte-identical. app.py keeps its own inline copies until
the swap (3e) removes the tab layer — temporary duplication by design.
"""
import importlib
import importlib.util
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

from dashboard_utils import BREAKEVEN_PCT, sanitize_agent_analysis
from publishing.manifest import (
    default_selection as _manifest_default_selection,
    load_manifest as _load_manifest,
    release_status as _manifest_release_status,
    track_record_default_season as _manifest_track_record_default,
)

_HERE = Path(__file__).resolve().parents[1]


@st.cache_data(ttl=60, max_entries=1, show_spinner=False)
def load_release_manifest() -> dict:
    """Small fail-closed public release pointer, cached independently of page data."""
    return _load_manifest(_HERE)


def release_default_selection(product: str, fallback: tuple[int, int]) -> tuple[int, int]:
    return _manifest_default_selection(
        product, fallback, manifest=load_release_manifest(), root=_HERE
    )


def track_record_default_season(fallback: int = 2025) -> int:
    return _manifest_track_record_default(
        fallback, manifest=load_release_manifest(), root=_HERE
    )


_ISO_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")


def _humanize_stamps(text: str) -> str:
    """Replace raw ISO release timestamps with a short date such as 'Wed Oct 21'."""
    def _fmt(match):
        try:
            d = datetime.fromisoformat(match.group(0).replace("Z", "+00:00"))
            return f"{d:%a %b} {d.day}"
        except ValueError:
            return match.group(0)
    return _ISO_STAMP.sub(_fmt, text)


def render_release_status(product: str, season: int, week: int) -> dict:
    """Render the selected week's state from the validated release manifest."""
    manifest = load_release_manifest()
    state = _manifest_release_status(
        product, season, week, manifest=manifest, root=_HERE
    )
    st.badge(state["status"], icon=state["icon"], color=state["color"])
    st.caption(_humanize_stamps(state["detail"]))
    upcoming_week = _upcoming_release_week(manifest, product)
    if (
        state["status"] == "Published"
        and state.get("build_id") == manifest["products"][product].get("active_build")
        and upcoming_week is not None
        and upcoming_week > (int(season), int(week))
    ):
        next_season, next_week = upcoming_week
        upcoming = _manifest_release_status(
            product, next_season, next_week, manifest=manifest, root=_HERE
        )
        st.caption(
            f"Next: {next_season} Week {next_week} · {upcoming['status']}. {_humanize_stamps(upcoming['detail'])}"
        )
    return state


def _upcoming_release_week(manifest: dict, product: str) -> tuple[int, int] | None:
    """The product's next_release week, only while it is ahead of every release.

    The pointer is set by hand (``publishing.cli schedule``) and publishing never
    advances it, so once a build reaches or passes that week it is not "next".
    """
    state = manifest.get("products", {}).get(product) or {}

    def week_of(entry):
        try:
            return int(entry["season"]), int(entry["week"])
        except (KeyError, TypeError, ValueError):
            return None

    pointer = week_of(state.get("next_release") or {})
    if pointer is None:
        return None
    # Every recorded build, which includes the active one.
    released = (week_of(build) for build in (state.get("builds") or {}).values())
    if any(week is not None and week >= pointer for week in released):
        return None
    return pointer


def query_value(name: str):
    """Return one scalar query value without exposing unrelated URL state."""
    try:
        value = st.query_params.get(name)
    except Exception:
        return None
    if isinstance(value, list):
        return value[-1] if value else None
    return value


def seed_widget_from_query(widget_key: str, query_key: str, options) -> bool:
    """Initialize one widget from a valid query value before it is rendered."""
    if widget_key in st.session_state:
        return False
    raw = query_value(query_key)
    if raw is None:
        return False
    raw = str(raw)
    for option in options:
        if str(option) == raw:
            st.session_state[widget_key] = option
            return True
    return False


def sync_query_value(query_key: str, value) -> None:
    """Write public filter state to the URL only when it actually changed."""
    encoded = str(value)
    if not encoded:
        try:
            if query_value(query_key) is not None:
                del st.query_params[query_key]
        except Exception:
            pass
        return
    if str(query_value(query_key) or "") != encoded:
        st.query_params[query_key] = encoded


def reset_widget_and_query(widget_key: str, query_key: str | None = None) -> None:
    """Clear a dependent widget when its parent selection changes."""
    st.session_state.pop(widget_key, None)
    try:
        target = query_key or widget_key
        if query_value(target) is not None:
            del st.query_params[target]
    except Exception:
        pass


def load_agent_analysis(week: int, season: int) -> dict:
    """Agent cache for one week, with unprovenanced market claims stripped.

    Every public read of an agent artifact goes through here, so the provenance gate
    cannot be bypassed by adding a new caller. Sanitisation is FAIL-CLOSED: an artifact
    without verifiable market provenance loses its Sharp Money / Line Movement lines
    entirely — they are removed, never replaced with a placeholder.
    """
    cache_file = str(_HERE / "betting" / f"agent_analysis_{season}_week{week}.json")
    if os.path.exists(cache_file):
        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                payload = json.load(f)
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return None
        clean, _report = sanitize_agent_analysis(payload)
        return clean
    return None


def _season_week_controls(
    df,
    cols_container,
    key_prefix,
    with_week=True,
    with_edge=False,
    default_week=None,
    default_season=None,
):
    """Render a tab's own Season (+ optional Week, Min-edge) controls in its body.
    Query parameters and existing widget state take precedence over page defaults.
    Returns (season, week, edge_threshold)."""
    _seasons = sorted(df['season'].unique(), reverse=True)
    _season_key = f"{key_prefix}_season"
    _week_key = f"{key_prefix}_week"
    _season_seeded = seed_widget_from_query(_season_key, _season_key, _seasons)
    _season_kwargs = {"key": _season_key}
    if with_week:
        _season_kwargs.update(
            on_change=reset_widget_and_query,
            args=(_week_key, _week_key),
        )
    if (
        not _season_seeded
        and _season_key not in st.session_state
        and default_season in set(_seasons)
    ):
        _season_kwargs["index"] = _seasons.index(default_season)
    _season = cols_container[0].selectbox("Season", _seasons, **_season_kwargs)
    sync_query_value(_season_key, _season)
    _week = None
    _edge = 0.0
    _i = 1
    if with_week:
        _weeks = sorted(df[df['season'] == _season]['week'].unique(), reverse=True)
        _preferred_week = (
            default_week.get(_season)
            if isinstance(default_week, dict)
            else default_week
        )
        if _preferred_week is not None and _preferred_week in set(_weeks):
            _dwk = _weeks.index(_preferred_week)
        else:
            _dwk = next((i for i, w in enumerate(_weeks) if w == 10), 0)
        if _week_key in st.session_state and st.session_state[_week_key] not in _weeks:
            del st.session_state[_week_key]
        seeded = seed_widget_from_query(_week_key, _week_key, _weeks)
        _week_kwargs = {"key": _week_key}
        if not seeded and _week_key not in st.session_state:
            _week_kwargs["index"] = _dwk
        _week = cols_container[_i].selectbox("Week", _weeks, **_week_kwargs)
        sync_query_value(_week_key, _week)
        _i += 1
    if with_edge:
        _edge = cols_container[_i].slider(
            "Min Edge (pts)", min_value=0.0, max_value=5.0, value=0.0, step=0.5,
            key=f"{key_prefix}_edge",
            help="Only show games where model disagrees with spread by at least this many points")
    return _season, _week, _edge


_MODE_BADGE_COLORS = {
    'monday':   '#ffd600',
    'thursday': '#ff9800',
    'sunday':   '#00c853',
    'backfill': '#3D95CE',
    'matchup':  '#888888',
}

# ATS blurb — moved byte-identical from the retired sidebar onto the Betting pages.
ATS_BLURB = """
    <div style="padding: 2px 4px 6px 4px;">
        <p style="font-size:12px;color:#aaa;line-height:1.65;margin:0">
            The 2026 ML model is trained on 2020-2025 NFL data and predicts each game vs the Vegas spread.
            <b style="color:#3D95CE">52.4% ATS</b> is break-even.
            2026 uses the Tuesday HIGH book. 2025 weeks on this site are a demo.
        </p>
    </div>
    """


def reload_if_stale(module, *, require=()):
    """Reload a module when Streamlit Cloud copies a new file into a live process.

    ``_lazy_render`` already does this for the selected page. Sibling helpers
    imported from that page (``league_insights_view``, ``fantasy.league_intelligence``)
    stay pinned in ``sys.modules`` unless they get the same mtime check. Missing
    required names also force a reload because synchronized files can share an
    mtime with the version already loaded in the warm process.
    """
    path = getattr(module, "__file__", None)
    if not path:
        return module
    try:
        mtime = Path(path).stat().st_mtime_ns
    except OSError:
        return module
    missing_required = any(not hasattr(module, name) for name in require)
    if getattr(module, "__joscho_source_mtime_ns__", None) != mtime or missing_required:
        importlib.invalidate_caches()
        source = Path(path)
        cache_dir = source.parent / "__pycache__"
        cache_paths = list(cache_dir.glob(f"{source.stem}*.pyc")) if cache_dir.is_dir() else []
        try:
            cache_paths.append(Path(importlib.util.cache_from_source(str(source))))
        except (NotImplementedError, ValueError):
            pass
        for pyc in set(cache_paths):
            try:
                pyc.unlink()
            except OSError:
                pass
        parent = module.__name__.rpartition(".")[0]
        try:
            if parent and parent not in sys.modules:
                # importlib.reload raises "parent not in sys.modules" for a dotted
                # module whose package was purged from the warm process.
                importlib.import_module(parent)
            module = importlib.reload(module)
        except ImportError:
            # A failed reload must never take the whole app down; keep the loaded copy.
            pass
    module.__joscho_source_mtime_ns__ = mtime
    return module


_PLOTLY_TOUCH = {"displayModeBar": False, "scrollZoom": False}


def unlabeled_scatter_copy(fig):
    """Keep hover text, drop on-chart labels. Phone copy of a labeled scatter."""
    import plotly.graph_objects as go

    phone = go.Figure(fig.to_dict())
    for trace in phone.data:
        mode = str(getattr(trace, "mode", None) or "")
        if "text" not in mode.split("+"):
            continue
        kept = [part for part in mode.split("+") if part != "text"]
        trace.mode = "+".join(kept) if kept else "markers"
    return phone


_LABEL_POSITIONS = (
    "top center", "bottom center", "middle right", "middle left",
    "top right", "top left", "bottom right", "bottom left",
)


def _label_box(position, x, y, radius, width, height):
    """Pixel box (left, top, right, bottom) of a Plotly marker label."""
    vertical, horizontal = position.split()
    left = {
        "left": x - radius - width, "center": x - width / 2, "right": x + radius,
    }[horizontal]
    top = {
        "top": y - radius - height, "middle": y - height / 2, "bottom": y + radius,
    }[vertical]
    return left, top, left + width, top + height


def _overlap_area(a, b):
    return (
        max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
        * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    )


def _axis_range(fig, axis: str):
    """Return the figure's explicit axis range, setting a padded one if absent."""
    layout_axis = getattr(fig.layout, f"{axis}axis")
    if layout_axis.range is not None:
        return tuple(float(value) for value in layout_axis.range)
    values = [
        float(value)
        for trace in fig.data
        for value in (getattr(trace, axis) if getattr(trace, axis) is not None else ())
    ]
    low, high = min(values), max(values)
    pad = (high - low or 1.0) * 0.1
    low_end = 0.0 if layout_axis.rangemode == "tozero" and low >= 0 else low - pad
    layout_axis.range = [low_end, high + pad]
    return low_end, high + pad


def spread_scatter_labels(fig, *, plot_width: int = 700):
    """Choose a textposition per point so on-chart labels stop covering each other.

    Plotly has no label collision handling.  Label boxes are estimated in pixels
    for a narrow desktop plot (a wider one only pulls points apart), so an axis
    without an explicit range is given one.  Each label takes the position with
    the least overlap against other labels, markers and the plot edge.
    """
    labeled = [
        trace for trace in fig.data
        if "text" in str(trace.mode or "").split("+") and trace.text is not None
    ]
    if not labeled:
        return fig
    x_start, x_end = _axis_range(fig, "x")
    y_start, y_end = _axis_range(fig, "y")
    margin = fig.layout.margin
    # Axis titles and legends push the margins out by roughly 40 px at render time.
    plot_height = (fig.layout.height or 450) - (margin.t or 0) - (margin.b or 0) - 40

    points = []
    for trace in labeled:
        font = trace.textfont.size or fig.layout.font.size or 12
        size = trace.marker.size if trace.marker.size is not None else 6
        default = trace.textposition if isinstance(trace.textposition, str) else None
        for index, (x, y, text) in enumerate(zip(trace.x, trace.y, trace.text)):
            lines = str(text).split("<br>")
            points.append({
                "trace": trace,
                "index": index,
                "x": (float(x) - x_start) / (x_end - x_start) * plot_width,
                "y": (y_end - float(y)) / (y_end - y_start) * plot_height,
                "radius": float(size if not hasattr(size, "__len__") else size[index]) / 2,
                "width": max(map(len, lines)) * font * 0.5,
                "height": font * 1.25 * len(lines),
                "default": default or "top center",
                "position": None,
                "box": None,
            })
    for point in points:
        radius = point["radius"]
        point["marker_box"] = (
            point["x"] - radius, point["y"] - radius,
            point["x"] + radius, point["y"] + radius,
        )

    def cost(point, box):
        area = point["width"] * point["height"]
        outside = area - _overlap_area(box, (0, 0, plot_width, plot_height))
        total = 4 * outside
        for other in points:
            if other is point:
                continue
            total += 0.5 * _overlap_area(box, other["marker_box"])
            if other["box"] is not None:
                total += _overlap_area(box, other["box"])
        return total

    def crowding(point):
        return sum(
            abs(point["x"] - other["x"]) < point["width"]
            and abs(point["y"] - other["y"]) < 3 * point["height"]
            for other in points
        )

    # Crowded points choose first; later passes let earlier choices move.
    ordered = sorted(points, key=crowding, reverse=True)
    for _ in range(4):
        for point in ordered:
            candidates = dict.fromkeys((point["default"], *_LABEL_POSITIONS))
            boxes = {
                position: _label_box(
                    position, point["x"], point["y"], point["radius"],
                    point["width"], point["height"],
                )
                for position in candidates
            }
            # min() keeps the first of equal costs, so the default wins ties.
            point["position"] = min(boxes, key=lambda key: cost(point, boxes[key]))
            point["box"] = boxes[point["position"]]

    for trace in labeled:
        trace.textposition = [
            point["position"] for point in points if point["trace"] is trace
        ]
    return fig


def plotly_phone_desktop(desktop_fig, phone_fig, *, slug: str) -> None:
    """Show desktop_fig above 640px and phone_fig at phone width.

    A phone figure with an explicit layout.width uses Streamlit's content
    sizing so Plotly keeps its fixed pixel width. CSS on the keyed container
    clips that width to the viewport and provides horizontal panning.
    """
    phone_fixed = phone_fig.layout.width not in (None, 0)
    phone_cfg = {**_PLOTLY_TOUCH, "responsive": False} if phone_fixed else _PLOTLY_TOUCH
    phone_width = "content" if phone_fixed else "stretch"
    with st.container(key=f"jsa-scatter-desktop-{slug}"):
        st.plotly_chart(desktop_fig, width="stretch", config=_PLOTLY_TOUCH)
    with st.container(key=f"jsa-scatter-phone-{slug}"):
        st.plotly_chart(phone_fig, width=phone_width, config=phone_cfg)


# Shared look for the Track Record charts: one palette, one font stack, one
# break-even treatment, so every figure on the page reads as one system.
TRACK_COLORS = {
    'win': '#35D08A',
    'loss': '#F0616D',
    'push': '#8A97A8',
    'line': '#5AA9F0',
    'other': '#6B7A8F',
    'ink': '#E7ECF3',
    'ink2': '#9AA7B8',
    'grid': '#222C3A',
    'breakeven': '#9AA7B8',
}


def style_track_chart(fig, *, height, phone=False, margin=None):
    """Transparent surface, shared type, quiet grid. Returns the figure."""
    c = TRACK_COLORS
    fig.update_layout(
        plot_bgcolor='rgba(0,0,0,0)', paper_bgcolor='rgba(0,0,0,0)',
        font=dict(color=c['ink2'], size=11 if phone else 12),
        height=height,
        margin=margin or dict(t=28, b=16, l=8, r=8),
        hoverlabel=dict(bgcolor='#121821', font_color=c['ink']),
    )
    fig.update_xaxes(gridcolor=c['grid'], zeroline=False, linecolor=c['grid'])
    fig.update_yaxes(gridcolor=c['grid'], zeroline=False, linecolor=c['grid'])
    return fig


def add_breakeven(fig, *, axis='y', row=None, col=None, label=True, position='bottom right',
                  color=None, width=1):
    """Dashed break-even reference at BREAKEVEN_PCT on the win % axis."""
    kw = {} if row is None else {'row': row, 'col': col}
    note = dict(
        annotation_text=f"Break even {BREAKEVEN_PCT}%" if label else None,
        annotation_position=position,
        annotation_font=dict(size=10, color=color or TRACK_COLORS['breakeven']),
    ) if label else {}
    line = dict(line_dash='dash', line_color=color or TRACK_COLORS['breakeven'], line_width=width, layer='above')
    if axis == 'y':
        fig.add_hline(y=BREAKEVEN_PCT, **line, **note, **kw)
    else:
        fig.add_vline(x=BREAKEVEN_PCT, **line, **note, **kw)
    return fig


def plotly_labeled_scatter(fig, *, slug: str) -> None:
    """Desktop keeps names. Phone is dots only. CSS shows one copy."""
    plotly_phone_desktop(fig, unlabeled_scatter_copy(fig), slug=slug)
