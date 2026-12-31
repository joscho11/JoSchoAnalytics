"""Weekly Fantasy page. 2025 demo CSVs plus validated 2026 releases."""
import html as _html
import itertools as _it
import json
import math
import os
from datetime import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

import fantasy_accuracy
import page_common
from fantasy_scoring import DEFAULT_SCORING, SCORING_MODES, points_from_half_ppr
from dashboard_chrome import TABLE_HEIGHT, dataframe_phone_desktop, _OFFLINE
from publishing.manifest import published_builds, resolve_build_artifact
from publishing.paths import resolve_site_path
from team_display import public_team_abbr

_HERE = Path(__file__).resolve().parents[1]
DEMO_SEASON = 2025
DEMO_WEEK = 17
LIVE_FROM_SEASON = 2026
LIVE_WEEK = 1
REG_WEEKS = tuple(range(1, 19))
LIVE_FORMAT_PREVIEW = (DEMO_SEASON, DEMO_WEEK)
# The frozen Week 17 artifact mislabeled this Reserve/Injured player as healthy.
# Keep the archived source byte-identical and correct only the public preview.
WEEKLY_DISPLAY_EXCLUSIONS = {
    LIVE_FORMAT_PREVIEW: frozenset({"00-0040715"}),
}
# injury_status_score: 0 Out, 0.1 Doubtful, 0.5 Questionable, 1.0 healthy.
# Questionable players often play; Out and Doubtful do not belong on the board.
RULED_OUT_INJURY_SCORE = 0.1
RULED_OUT_STATUSES = frozenset({"Out", "Doubtful"})
# Weekly roster codes. Season-roster fallback omits INA (D45: season INA undercounts).
UNAVAILABLE_WEEKLY_STATUS = frozenset({"IR", "RES", "PUP", "INA", "OUT", "SUS"})
UNAVAILABLE_SEASON_STATUS = frozenset({"IR", "RES", "PUP", "OUT", "SUS"})
PREVIEW_DETAIL_SOURCE_COLUMNS = (
    "pred_qb_pass_yards", "pred_qb_rush_yards", "pred_rush_yards",
    "pred_rec_yards", "pred_wr_rec_yards", "pred_te_rec_yards",
    "off_epa_rank", "implied_team_total", "injury_status_score",
)
PREVIEW_SIMPLE_COLUMNS = ["Player", "Opponent", "Proj Pts"]
PREVIEW_PHONE_COLUMNS = ["#", "Player", "Opponent", "Proj Pts", "Health", "Actual Pts"]
PREVIEW_PHONE_SLEEPER_COLUMNS = [
    "#", "Player", "Proj Pts", "Sleeper", "Opponent", "Health", "Actual Pts",
]
# The older 2025 demo layout. Actual Pts comes before Health so that, once a week's
# actuals are in, they are not pushed past the right edge of a 390px grid.
LEGACY_PHONE_COLUMNS = ["#", "Player", "Opponent", "Proj Pts", "Actual Pts", "Health"]
# Postgame 2026 grid, with or without the rank columns. The "#" counter goes so Player
# can show the longest "Name - TEAM". Proj Pts, Actual Pts and Finish stay in view and
# Opponent scrolls in.
PREVIEW_PHONE_POSTGAME_COLUMNS = [
    "Player", "Proj Pts", "Actual Pts", "Finish", "Opponent", "Health",
]
# The phone grid needs its own widths and short headers, or the grid auto-sizes every
# column and ellipsizes them. Player is wide enough for names such as "Matthew Stafford -
# LAR". "#" through Health total 348px, inside the ~362px grid of a 390px phone.
# Same format/help as the desktop config; width, label and pinning only.
_WF_PHONE_WIDTHS = {
    "#": 30, "Player": 178, "Opponent": 54, "Proj Pts": 46,
    "Health": 40, "Actual Pts": 52, "Sleeper": 56, "Finish": 52,
}
_WF_PHONE_LABELS = {
    "Opponent": "Opp", "Proj Pts": "Proj", "Actual Pts": "Actual", "Health": "Inj",
}
# A grid with actuals drops the "#" counter, so the columns up to Actual Pts total 330px.
_WF_PHONE_ACTUALS_WIDTHS = {**_WF_PHONE_WIDTHS, "Proj Pts": 44, "Finish": 50}
# Postgame grid: Player 186 plus Proj, Actual and Finish totals 328px, still inside the grid.
_WF_PHONE_POSTGAME_WIDTHS = {**_WF_PHONE_ACTUALS_WIDTHS, "Player": 186, "Finish": 46}
PREVIEW_PROJECTED_COLUMNS = {
    "QB": ["Proj Pass Yds", "Proj Rush Yds"],
    "RB": ["Proj Rush Yds", "Proj Rec Yds"],
    "WR": ["Proj Rec Yds"],
    "TE": ["Proj Rec Yds"],
}
PREVIEW_CONTEXT_COLUMNS = ["EPA Rank", "Team Total", "Health"]
PREVIEW_ACTUAL_COLUMNS = {
    "QB": ["Actual Pass Yds", "Actual Rush Yds"],
    "RB": ["Actual Rush Yds", "Actual Rec Yds"],
    "WR": ["Actual Rec Yds"],
    "TE": ["Actual Rec Yds"],
}
# Postgame rank context, shown only for a completely graded 2026 release.
PREVIEW_RANK_COLUMNS = ["Our Rk", "Finish", "Rk Δ"]
_JSA_PROJ_DIR = _HERE / "fantasy" / "fantasy_projections"


def _parse_proj_name(name: str) -> tuple[int, int] | None:
    stem = name.replace(".csv", "")
    parts = stem.split("_")
    try:
        season = int(parts[1])
        week = int(parts[2].replace("week", ""))
    except (IndexError, ValueError):
        return None
    return season, week


def available_projection_files() -> dict[tuple[int, int], Path]:
    """Return public artifacts only: 2025 legacy files plus validated releases."""
    available: dict[tuple[int, int], Path] = {}
    if _JSA_PROJ_DIR.is_dir():
        for path in sorted(_JSA_PROJ_DIR.glob("projections_*.csv")):
            parsed = _parse_proj_name(path.name)
            if parsed is not None and parsed[0] < LIVE_FROM_SEASON:
                available[parsed] = path
    manifest = page_common.load_release_manifest()
    for build in published_builds("fantasy", manifest=manifest, root=_HERE):
        try:
            key = (int(build["season"]), int(build["week"]))
            grading = build.get("grading") or {}
            path = resolve_build_artifact(
                build,
                root=_HERE,
                prefer_graded=bool(grading.get("complete")),
            )
        except (KeyError, TypeError, ValueError):
            continue
        if path is not None and path.is_file():
            available[key] = path
    return available


def _format_last_updated(published_at: str | None) -> str | None:
    """Format the release or grading time for the US Eastern audience."""
    if not published_at:
        return None
    try:
        timestamp = dt.fromisoformat(str(published_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return None
    eastern = timestamp.astimezone(ZoneInfo("America/New_York"))
    date = f"{eastern.strftime('%b')} {eastern.day}, {eastern.year}"
    time = eastern.strftime("%I:%M %p").lstrip("0")
    return f"Last updated {date} at {time} ET"


def _selected_build_details(release_state, *, season: int, week: int, root=None):
    """Read the selected immutable build's review note and grading state."""
    if not isinstance(release_state, dict) or not release_state.get("build_id"):
        return {}, {}
    base = Path(root).resolve() if root is not None else _HERE
    manifest = page_common.load_release_manifest() if root is None else None
    if manifest is None:
        manifest_path = base / "data" / "releases" / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}, {}
    state = (manifest.get("products") or {}).get("fantasy") or {}
    builds = state.get("builds") or {}
    build = builds.get(str(release_state["build_id"]))
    if not isinstance(build, dict):
        return {}, {}
    try:
        if (int(build.get("season")), int(build.get("week"))) != (int(season), int(week)):
            return {}, {}
        metadata_path = resolve_site_path(build.get("metadata", ""), root=base)
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        metadata = {}
    return metadata, build.get("grading") or {}


def _weeks_by_season(available: dict[tuple[int, int], Path]) -> dict[int, list[int]]:
    demo_weeks = sorted({w for (season, w) in available if season == DEMO_SEASON})
    weeks = {
        LIVE_FROM_SEASON: list(REG_WEEKS),
        DEMO_SEASON: demo_weeks or [10],
    }
    for season, week in available:
        if season in weeks:
            continue
        weeks.setdefault(season, [])
        if week not in weeks[season]:
            weeks[season].append(week)
    for season in weeks:
        weeks[season] = sorted(weeks[season])
    return weeks


def _fantasy_season_week_controls(
    available: dict[tuple[int, int], Path],
    default: tuple[int, int] = (DEMO_SEASON, DEMO_WEEK),
) -> tuple[int, int]:
    """Own Season/Week widgets, seeded by the active validated release."""
    weeks_by = _weeks_by_season(available)
    seasons = sorted(weeks_by, reverse=True)
    with st.container(key="jsa-filter-bar"):
        cols = st.columns(2)
        season_seeded = page_common.seed_widget_from_query("wf_season", "wf_season", seasons)
        season_kwargs = {
            "key": "wf_season",
            "on_change": page_common.reset_widget_and_query,
            "args": ("wf_week", "wf_week"),
        }
        if not season_seeded and "wf_season" not in st.session_state and default[0] in seasons:
            season_kwargs["index"] = seasons.index(default[0])
        season = int(cols[0].selectbox("Season", seasons, **season_kwargs))
        page_common.sync_query_value("wf_season", season)
        weeks = weeks_by[season]
        want = default[1] if season == default[0] else (
            DEMO_WEEK if season == DEMO_SEASON else (
                LIVE_WEEK if season >= LIVE_FROM_SEASON else weeks[0]
            )
        )
        if "wf_week" in st.session_state and st.session_state["wf_week"] not in weeks:
            del st.session_state["wf_week"]
        seeded = page_common.seed_widget_from_query("wf_week", "wf_week", weeks)
        week_kwargs = {"key": "wf_week"}
        if not seeded and "wf_week" not in st.session_state:
            week_kwargs["index"] = weeks.index(want) if want in weeks else 0
        week = int(cols[1].selectbox(
            "Week", weeks,
            format_func=lambda n: f"Week {n}" if (season, n) in available else f"Week {n} · TBD",
            **week_kwargs,
        ))
        page_common.sync_query_value("wf_week", week)
    return season, week


def _coming_soon_copy(season: int, week: int) -> str:
    return (
        f"{season} Week {week} projections are not published yet. They appear here "
        "once the week is scheduled and the release is ready. Fantasy is published as immutable revisions: each game's rows "
        "lock at kickoff while future games remain eligible for the next revision. "
        "Switch Season to 2025 for a demo of this board."
    )


def _preview_detail_available(frame: pd.DataFrame) -> bool:
    return set(PREVIEW_DETAIL_SOURCE_COLUMNS) <= set(frame.columns)


_WEEKLY_RECEPTION_COLUMNS = {
    "QB": "pred_qb_receptions", "RB": "pred_rb_receptions",
    "WR": "pred_wr_receptions", "TE": "pred_te_receptions",
}
_WEEKLY_RECEPTION_FALLBACKS = {"QB": 0.0, "RB": 2.5, "WR": 5.5, "TE": 4.5}


def apply_weekly_scoring(frame: pd.DataFrame, scoring: str) -> pd.DataFrame:
    """Apply the selected format to both our and Sleeper's weekly points."""
    out = frame.copy()
    receptions = pd.Series(float("nan"), index=out.index, dtype="float64")
    for position, column in _WEEKLY_RECEPTION_COLUMNS.items():
        mask = out["position"].eq(position)
        if column in out.columns:
            values = pd.to_numeric(out.loc[mask, column], errors="coerce")
            receptions.loc[mask] = values.fillna(_WEEKLY_RECEPTION_FALLBACKS[position])
        else:
            receptions.loc[mask] = _WEEKLY_RECEPTION_FALLBACKS[position]

    out["_scoring_pts"] = points_from_half_ppr(out["projected_pts"], receptions, scoring)
    if "slp_proj" in out.columns:
        out["_sleeper_scoring_pts"] = points_from_half_ppr(
            out["slp_proj"], receptions, scoring
        )
    return out


def _show_sleeper_comparison(
    season: int,
    week: int,
    *,
    actuals_in: bool = False,
) -> bool:
    """Show Sleeper beside our number on the live Week 1 pregame board.

    Measured on the 2025 holdout, week 1: our MAE beats Sleeper at every
    position (3.29 vs 3.49 overall) but our rank correlation loses at every
    position (0.728 vs 0.784; RB 0.697 vs 0.828). A start/sit board is a
    ranking product, so at week 1 we are the weaker ranker and say so instead
    of hiding it. From week 2 the window fills with current-season games and
    the gap closes, so the comparison column comes off.
    """
    return (
        int(season) >= LIVE_FROM_SEASON
        and int(week) == 1
        and not actuals_in
    )


def _uses_preview_layout(season: int, week: int) -> bool:
    return (int(season), int(week)) == LIVE_FORMAT_PREVIEW or int(season) >= LIVE_FROM_SEASON


def _apply_display_exclusions(
    frame: pd.DataFrame,
    season: int,
    week: int,
) -> pd.DataFrame:
    excluded_ids = WEEKLY_DISPLAY_EXCLUSIONS.get(
        (int(season), int(week)), frozenset()
    )
    if not excluded_ids or "player_id" not in frame.columns:
        return frame
    return frame.loc[
        ~frame["player_id"].astype(str).isin(excluded_ids)
    ].copy()


def _ruled_out_by_injury(frame: pd.DataFrame) -> pd.Series:
    """True for Out or Doubtful. Questionable stays until box-score DNP."""
    mask = pd.Series(False, index=frame.index)
    if "injury_status_score" in frame.columns:
        score = pd.to_numeric(frame["injury_status_score"], errors="coerce")
        mask = mask | score.le(RULED_OUT_INJURY_SCORE)
    if "injury_status" in frame.columns:
        status = frame["injury_status"].astype("string").str.strip()
        mask = mask | status.isin(RULED_OUT_STATUSES)
    return mask.fillna(False)


REVIEW_HIDDEN_STATUSES = frozenset({"flagged", "needs_review", "exclude"})


def _review_hidden(frame: pd.DataFrame) -> pd.Series:
    """Role-collapse review gate: unresolved or excluded players leave the default ranking.

    Must match review_gate.default_excluded_mask in the weekly producer and the DFS
    pool filter (tested in test_review_gate_consistency.py). Older releases have no column.
    """
    if "review_status" not in frame.columns:
        return pd.Series(False, index=frame.index)
    status = frame["review_status"].astype("string").str.strip().str.lower()
    return status.isin(REVIEW_HIDDEN_STATUSES).fillna(False).astype(bool)


_REVIEW_REASON_LABELS = {
    "role_collapse_zero_use_active_last_game": "No snaps or touches last game",
    "availability_evidence_missing": "Availability data missing",
}
_REVIEW_STATUS_LABELS = {"flagged": "Held out", "needs_review": "Needs review"}


def _review_label(value, labels: dict) -> str:
    """Visitor wording for a producer review code; unknown codes stay readable."""
    if pd.isna(value):
        return ""
    code = str(value).strip()
    return labels.get(code.lower()) or code.replace("_", " ").capitalize()


def _manual_qb_default(frame: pd.DataFrame) -> pd.Series:
    """Only an audited producer default can exempt a QB from the Out filter."""
    flag = frame.get("qb_manual_assumption", pd.Series(False, index=frame.index))
    flag = flag.astype("string").str.strip().str.lower().isin({"true", "1", "yes"})
    position = frame.get("position", pd.Series("", index=frame.index)).astype(str)
    source = frame.get("qb_assumption_source", pd.Series("", index=frame.index)).astype(str)
    reason = frame.get("qb_assumption_reason", pd.Series("", index=frame.index)).astype(str).str.strip()
    as_of = frame.get("qb_assumption_as_of_utc", pd.Series("", index=frame.index)).astype(str).str.strip()
    return flag & position.eq("QB") & source.eq("user_manual_override") & reason.ne("") & as_of.ne("")


def _tuesday_sleeper_projection_signal(frame: pd.DataFrame) -> pd.Series:
    """Validate the producer's provisional current-week projection signal."""
    flag = frame.get(
        "tuesday_sleeper_projection_signal", pd.Series(False, index=frame.index)
    ).astype("string").str.strip().str.lower().isin({"true", "1", "yes"})
    source = frame.get(
        "injury_status_source", pd.Series("", index=frame.index)
    ).astype(str).eq("sleeper_player_directory")
    reported = frame.get(
        "reported_injury_status", pd.Series("", index=frame.index)
    ).astype("string").str.strip().str.lower().isin({"out", "doubtful"})
    roster_status = frame.get(
        "sleeper_roster_status", pd.Series("", index=frame.index)
    ).astype("string").str.strip().str.lower()
    active_false = frame.get(
        "sleeper_is_active", pd.Series(None, index=frame.index)
    ).astype("string").str.strip().str.lower().isin({"false", "0", "no"})
    projection = pd.to_numeric(
        frame.get("slp_proj", pd.Series(float("nan"), index=frame.index)),
        errors="coerce",
    ).notna()
    terminal_roster_status = roster_status.isin({
        "ir", "injured reserve", "pup", "suspended", "inactive", "retired",
    })
    return flag & source & reported & ~terminal_roster_status & ~active_false & projection


def _pregame_game_mask(frame: pd.DataFrame) -> pd.Series:
    """True while a player's game has not kicked off.

    Provisional Tuesday status and manual-QB messages only help with a live
    pregame decision; a frozen row from a finished game is historical.
    """
    if "kickoff" not in frame.columns:
        return pd.Series(False, index=frame.index)
    kickoff = pd.to_datetime(frame["kickoff"], utc=True, errors="coerce")
    return kickoff.gt(pd.Timestamp.now(tz="UTC")).fillna(False)


def _provisional_players(frame: pd.DataFrame) -> pd.Series:
    status = frame.get("injury_status", pd.Series("", index=frame.index))
    uncertain = status.astype("string").str.strip().str.lower().eq("questionable")
    return _pregame_game_mask(frame) & uncertain.fillna(False)


def eligible_board_rows(
    frame: pd.DataFrame,
    season: int,
    week: int,
    *,
    played_ids: set[str] | frozenset[str] | None = None,
    unavailable_ids: set[str] | frozenset[str] | None = None,
    include_review_hidden: bool = False,
) -> pd.DataFrame:
    """Rows allowed on the public board. Frozen CSVs stay byte-identical.

    Drops hardcoded exclusions, Out/Doubtful, roster IR/inactives, and (once
    box scores exist) anyone with no player_stats row for that week.
    """
    out = _apply_display_exclusions(frame, season, week)
    if out.empty or "player_id" not in out.columns:
        return out
    if include_review_hidden is False:
        out = out.loc[~_review_hidden(out)].copy()
    ruled_out = _ruled_out_by_injury(out)
    manual_qb = _manual_qb_default(out)
    pregame = _pregame_game_mask(out)
    tuesday_signal = _tuesday_sleeper_projection_signal(out) & pregame
    out = out.loc[~ruled_out | manual_qb | tuesday_signal].copy()
    pid = out["player_id"].astype(str)

    def alias_hit(values) -> pd.Series:
        wanted = {str(x) for x in values}
        mask = pd.Series(False, index=out.index)
        for col in ("player_id", "gsis_id", "sleeper_id"):
            if col in out.columns:
                mask = mask | out[col].astype(str).isin(wanted)
        return mask

    blocked = {str(x) for x in (unavailable_ids or ())}
    if blocked:
        out = out.loc[~alias_hit(blocked)].copy()
        pid = out["player_id"].astype(str)
    if played_ids is not None:
        out = out.loc[alias_hit(played_ids)].copy()
    return out


def _roster_player_id_column(frame: pd.DataFrame) -> str | None:
    for col in ("gsis_id", "player_id"):
        if col in frame.columns:
            return col
    return None


def _ids_with_status(frame: pd.DataFrame, statuses: frozenset[str]) -> frozenset[str]:
    id_cols = [col for col in ("gsis_id", "sleeper_id", "player_id") if col in frame.columns]
    if not id_cols or "status" not in frame.columns or frame.empty:
        return frozenset()
    status = frame["status"].astype("string").str.strip().str.upper()
    selected = frame.loc[status.isin({s.upper() for s in statuses})]
    values = set()
    for col in id_cols:
        values.update(selected[col].dropna().astype(str).str.strip())
    return frozenset(value for value in values if value)


def _to_pandas(raw):
    return raw.to_pandas() if hasattr(raw, "to_pandas") else raw


@st.cache_data(ttl=3600, max_entries=4)
def _load_weekly_rosters_season(season: int) -> pd.DataFrame | None:
    try:
        import nflreadpy as nfl
        raw = _to_pandas(nfl.load_rosters_weekly([season]))
        keep = [c for c in ("gsis_id", "player_id", "week", "status") if c in raw.columns]
        return raw.loc[:, keep].copy() if keep else None
    except Exception as err:
        import logging as _logging
        _logging.warning("load_rosters_weekly(%s) failed: %s", season, err)
        return None


@st.cache_data(ttl=3600, max_entries=4)
def _load_season_rosters(season: int) -> pd.DataFrame | None:
    try:
        import nflreadpy as nfl
        raw = _to_pandas(nfl.load_rosters([season]))
        keep = [c for c in ("gsis_id", "player_id", "status") if c in raw.columns]
        return raw.loc[:, keep].copy() if keep else None
    except Exception as err:
        import logging as _logging
        _logging.warning("load_rosters(%s) failed: %s", season, err)
        return None


def unavailable_roster_ids(season: int, week: int) -> frozenset[str]:
    """Players who should not appear before box scores exist.

    Weekly INA is the inactive list. Season IR/RES/PUP still apply so a
    reserve player does not sit on the board until that list posts.
    """
    if _OFFLINE:
        return frozenset()
    ids: set[str] = set()
    weekly = _load_weekly_rosters_season(int(season))
    if weekly is not None and "week" in weekly.columns:
        week_rows = weekly.loc[
            pd.to_numeric(weekly["week"], errors="coerce").eq(int(week))
        ]
        ids.update(_ids_with_status(week_rows, UNAVAILABLE_WEEKLY_STATUS))
    seasonal = _load_season_rosters(int(season))
    if seasonal is not None:
        ids.update(_ids_with_status(seasonal, UNAVAILABLE_SEASON_STATUS))
    return frozenset(ids)


def _preview_table_columns(
    position: str,
    show_more_info: bool,
    actuals_in: bool,
    actual_detail: bool = True,
    show_sleeper: bool = False,
    rank_columns: bool = False,
) -> list[str]:
    columns = list(PREVIEW_SIMPLE_COLUMNS)
    if show_sleeper:
        columns.append("Sleeper")
    if show_more_info:
        columns.extend(PREVIEW_PROJECTED_COLUMNS[position])
        columns.extend(PREVIEW_CONTEXT_COLUMNS)
    if actuals_in:
        columns.append("Actual Pts")
        if rank_columns:
            columns.extend(PREVIEW_RANK_COLUMNS)
        if actual_detail:
            columns.extend(PREVIEW_ACTUAL_COLUMNS[position])
    return columns


def _preview_phone_columns(
    available_columns, *, show_sleeper: bool, postgame: bool = False,
) -> list[str]:
    """Keep the Week 1 benchmark, or the postgame Finish rank, next to our projection."""
    if show_sleeper:
        preferred = PREVIEW_PHONE_SLEEPER_COLUMNS
    elif postgame:
        preferred = PREVIEW_PHONE_POSTGAME_COLUMNS
    else:
        preferred = PREVIEW_PHONE_COLUMNS
    return [column for column in preferred if column in available_columns]


def _phone_column_config(
    phone_keep: list[str], desktop_config: dict, *, postgame: bool = False,
) -> dict:
    """Reuse each desktop column's content and override only phone width, label and pinning.

    A grid that carries Actual Pts gets tighter widths, and the postgame grid gives
    Player a little more room.
    """
    with_actuals = "Actual Pts" in phone_keep
    widths = _WF_PHONE_ACTUALS_WIDTHS if with_actuals else _WF_PHONE_WIDTHS
    if postgame:
        widths = _WF_PHONE_POSTGAME_WIDTHS
    phone_config = {}
    for col in phone_keep:
        if col not in desktop_config or col not in widths:
            continue
        config = dict(desktop_config[col])
        config["width"] = widths[col]
        if col in _WF_PHONE_LABELS:
            config["label"] = _WF_PHONE_LABELS[col]
        if col in {"#", "Player"}:
            config["pinned"] = True
        phone_config[col] = config
    return phone_config


@st.cache_data(ttl=3600)
def _load_proj_csv(path: str) -> pd.DataFrame:
    frame = pd.read_csv(path)
    # Older graded releases merged player stats that also had a `team`
    # column. Pandas suffixed the frozen projection team as `team_x`, which
    # made the otherwise complete postgame board fail its display schema.
    # Keep the projection-side team as the canonical value for this view.
    if "team" not in frame.columns and "team_x" in frame.columns:
        frame = frame.rename(columns={"team_x": "team"})
    return frame


_ACTUAL_STAT_COLUMNS = [
    'season_type', 'week', 'position', 'player_id',
    'passing_yards', 'passing_tds', 'passing_interceptions',
    'rushing_yards', 'rushing_tds', 'receptions', 'receiving_yards',
    'receiving_tds', 'rushing_fumbles_lost', 'receiving_fumbles_lost',
]

_SCHEDULE_RESULT_COLUMNS = [
    "season", "season_type", "week", "home_score", "away_score",
]


def _with_season_type(schedule: pd.DataFrame) -> pd.DataFrame:
    """nflverse schedules name the REG/WC/DIV/CON/SB column game_type; accept either name."""
    if "season_type" not in schedule.columns and "game_type" in schedule.columns:
        return schedule.assign(season_type=schedule["game_type"])
    return schedule


def _week_is_complete(schedule: pd.DataFrame | None, season: int, week: int) -> bool:
    """Return true only after every scheduled regular-season game has a score."""
    if schedule is None or schedule.empty:
        return False
    schedule = _with_season_type(schedule)
    if not set(_SCHEDULE_RESULT_COLUMNS).issubset(schedule.columns):
        return False
    games = schedule.loc[
        pd.to_numeric(schedule["season"], errors="coerce").eq(int(season))
        & schedule["season_type"].astype("string").str.upper().eq("REG")
        & pd.to_numeric(schedule["week"], errors="coerce").eq(int(week))
    ]
    if games.empty:
        return False
    return bool(games[["home_score", "away_score"]].notna().all(axis=None))


@st.cache_data(ttl=3600, max_entries=4)
def _load_schedule_season(season: int) -> pd.DataFrame | None:
    """Fetch the season schedule used to gate week-level result visibility."""
    try:
        import nflreadpy as nfl
        raw = nfl.load_schedules([int(season)])
        if hasattr(raw, "to_pandas"):
            raw = raw.to_pandas()
        return _with_season_type(raw).loc[:, _SCHEDULE_RESULT_COLUMNS].copy()
    except Exception as _e:
        import logging as _logging
        _logging.warning(f"_load_schedule_season({season}) failed: {_e}")
        return None


@st.cache_data(ttl=3600, max_entries=4)
def _load_actual_stats_season(season: int) -> pd.DataFrame | None:
    """Fetch one season once; week selection stays a cheap local filter."""
    try:
        import nflreadpy as nfl
        raw = nfl.load_player_stats([season])
        if hasattr(raw, 'to_pandas'):
            raw = raw.to_pandas()
        return raw.loc[
            (raw['season_type'] == 'REG') &
            raw['position'].isin(['QB', 'RB', 'WR', 'TE']),
            _ACTUAL_STAT_COLUMNS,
        ].copy()
    except Exception as _e:
        import logging as _logging
        _logging.warning(f"_load_actual_stats_season({season}) failed: {_e}")
        return None


def load_actual_stats(season: int, week: int) -> dict:
    """Build weekly actuals only once every game in the week is complete."""
    if _OFFLINE:
        return {}
    if not _week_is_complete(_load_schedule_season(season), season, week):
        return {}
    raw = _load_actual_stats_season(season)
    if raw is None:
        return {}
    try:
        stats = raw[raw['week'] == week].copy()
        stats['actual_half_ppr'] = (
            stats['passing_yards'].fillna(0) * 0.04 +
            stats['passing_tds'].fillna(0) * 4 +
            stats['passing_interceptions'].fillna(0) * -2 +
            stats['rushing_yards'].fillna(0) * 0.1 +
            stats['rushing_tds'].fillna(0) * 6 +
            stats['receptions'].fillna(0) * 0.5 +
            stats['receiving_yards'].fillna(0) * 0.1 +
            stats['receiving_tds'].fillna(0) * 6 +
            stats['rushing_fumbles_lost'].fillna(0) * -2 +
            stats['receiving_fumbles_lost'].fillna(0) * -2
        )
        by_pos = {pos: grp.set_index('player_id') for pos, grp in stats.groupby('position')}

        def _col(pos_key, col):
            g = by_pos.get(pos_key)
            return g[col].fillna(0).to_dict() if g is not None and col in g.columns else {}

        return {
            'half_ppr':    stats.set_index('player_id')['actual_half_ppr'].to_dict(),
            'qb_pass_yds': _col('QB', 'passing_yards'),
            'qb_rush_yds': _col('QB', 'rushing_yards'),
            'rb_rush_yds': _col('RB', 'rushing_yards'),
            'rb_rec_yds':  _col('RB', 'receiving_yards'),
            'wr_rec_yds':  _col('WR', 'receiving_yards'),
            'wr_recs':     _col('WR', 'receptions'),
            'te_rec_yds':  _col('TE', 'receiving_yards'),
            'te_recs':     _col('TE', 'receptions'),
            'qb_recs':     _col('QB', 'receptions'),
            'rb_recs':     _col('RB', 'receptions'),
        }
    except Exception as _e:
        import logging as _logging
        _logging.warning(f"load_actual_stats({season}, {week}) failed: {_e}")
        return {}


def _actuals_from_graded_projection(frame: pd.DataFrame) -> dict:
    """Read settled fantasy points embedded in a complete graded artifact."""
    if "actual_half_ppr" not in frame or "player_id" not in frame:
        return {}
    actual = pd.to_numeric(frame["actual_half_ppr"], errors="coerce")
    valid = actual.notna() & frame["player_id"].notna()
    if not valid.any():
        return {}
    return {
        "half_ppr": dict(zip(
            frame.loc[valid, "player_id"].astype(str),
            actual.loc[valid].astype(float),
        )),
    }


def _rank_delta_style(value) -> str:
    """Green when he finished better than we ranked him, red when worse."""
    if pd.isna(value) or value == 0:
        return ""
    return f"color: {'#35D08A' if value > 0 else '#F08A8A'}; font-weight: 600"


def _rank_lookup(ranked: pd.DataFrame) -> pd.DataFrame:
    keyed = ranked.assign(player_id=ranked["player_id"].astype(str))
    return keyed.drop_duplicates("player_id").set_index("player_id")


_TIES_SHARE_A_RANK = (
    "Players tied on the same points share a rank, so everyone who scored 0.0 shows the same Finish."
)
_RK_DELTA_HELP = (
    "Our rank minus his finish. Green means he finished higher than we ranked him. Red means lower. "
    "Players tied on the same points share a Finish, so everyone who scored 0.0 is measured "
    "against the same Finish."
)


def _finish_help(position: str, players: int) -> str:
    return (
        f"Where he finished at {position} among the {players} players we projected this week, "
        f"by actual half-PPR points. 1 = most points. {_TIES_SHARE_A_RANK}"
    )


def _actual_players_note(*, settled: bool, scored: bool) -> str:
    """Who is on the board once actuals are in, worded for how the actuals arrived.

    A completely graded release zero-fills anyone who did not play, so those players
    stay (at 0.0). Only the live box-score feed drops players that have no row.
    """
    if not settled:
        return (
            "A cell showing None is missing from the box-score feed. "
            "Players who did not play are removed from this board."
        )
    counted = " and count as misses in the ranking scorecard" if scored else ""
    return (
        f"Players who did not play stay on this board at 0.0 points{counted}. "
        "A yardage cell showing None means no box-score row. "
        "Players listed Out or Doubtful at kickoff are not on the board."
    )


def _tier_text(sizes: dict) -> str:
    return f"{sizes['QB']} QB, {sizes['RB']} RB, {sizes['WR']} WR and {sizes['TE']} TE"


def _two_decimals(value) -> str:
    return "n/a" if pd.isna(value) else f"{value:.2f}"


_HITS_HELP = (
    f"Players we put in the starter tier ({_tier_text(fantasy_accuracy.HIT_K)}) who finished "
    "there. Sleeper is scored the same way."
)
_MISS_HELP = "Average gap, in points, between projection and actual score. Lower is better."
_CORR_HELP = (
    "How closely the projected order matches the finish order, from -1 to 1. Higher is better."
)
_RANK_COLUMNS_NOTE = (
    "Rank columns follow half-PPR, the format we grade in. "
    "Switch Scoring format to Half-PPR to see them."
)


def _accuracy_caption(total: pd.Series) -> str:
    left_out = int(total["n_excluded"])
    text = (
        "Half-PPR points, whatever Scoring format is selected. Top-tier hits count how many of "
        f"each list's top {_tier_text(fantasy_accuracy.HIT_K)} finished in that same top group. "
        "Average miss and rank correlation (1.0 means the same order) use the same "
        f"{int(total['n'])} players for both lists: the top "
        f"{_tier_text(fantasy_accuracy.BOARD_TOP_N)} on either one."
    )
    if left_out:
        text += (
            f" {left_out} {'player' if left_out == 1 else 'players'} without a Sleeper "
            f"projection {'is' if left_out == 1 else 'are'} left out."
        )
    return (
        f"{text} Players listed Out or Doubtful at kickoff are not counted. Everyone else is, "
        "including late scratches at zero points, for both lists. One week is a small sample."
    )


def _accuracy_table(
    rows: pd.DataFrame, *, label: str, column: str, slug: str, newest_first: bool = False,
) -> None:
    """Wide table on desktop. A phone gets two narrow rows per position or week."""
    column_config = st.column_config
    numeric_label = pd.api.types.is_numeric_dtype(rows[column])
    desktop_config = {
        label: (
            column_config.NumberColumn(label, format="%d", alignment="left")
            if numeric_label else column_config.TextColumn(label)
        ),
        "Top-tier hits": column_config.TextColumn("Top-tier hits", alignment="right", help=_HITS_HELP),
        "Sleeper hits": column_config.TextColumn("Sleeper hits", alignment="right"),
        "Avg miss": column_config.NumberColumn("Avg miss", format="%.2f", help=_MISS_HELP),
        "Sleeper miss": column_config.NumberColumn("Sleeper miss", format="%.2f"),
        "Rank corr": column_config.NumberColumn("Rank corr", format="%.2f", help=_CORR_HELP),
        "Sleeper corr": column_config.NumberColumn("Sleeper corr", format="%.2f"),
    }
    phone_config = {
        label: (
            column_config.NumberColumn(label, format="%d", width=44, alignment="left")
            if numeric_label else column_config.TextColumn(label, width=56)
        ),
        "Who": column_config.TextColumn("Who", width=56),
        "Top-tier hits": column_config.TextColumn(
            "Top-tier hits", width=82, alignment="right", help=_HITS_HELP
        ),
        "Avg miss": column_config.NumberColumn("Avg miss", format="%.2f", width=60, help=_MISS_HELP),
        "Rank corr": column_config.NumberColumn("Rank corr", format="%.2f", width=68, help=_CORR_HELP),
    }
    dataframe_phone_desktop(
        fantasy_accuracy.scorecard_display(rows, label=label, column=column),
        fantasy_accuracy.scorecard_display_phone(
            rows, label=label, column=column, newest_first=newest_first
        ),
        slug=slug,
        hide_index=True,
        width="stretch",
        height="content",
        column_config=desktop_config,
        phone_column_config=phone_config,
        key=f"wf_{slug}",
    )


def _render_ranking_accuracy(card: pd.DataFrame) -> None:
    """Week scorecard under the Results banner: ours beside Sleeper's, same players."""
    st.markdown("#### How the rankings did")
    total = card.loc[card["position"] == fantasy_accuracy.ALL_LABEL].iloc[0]
    hits = fantasy_accuracy.hits_text
    with st.container(horizontal=True):
        st.metric(
            "Top-tier hits",
            hits(total["our_hits"], total["k"]),
            f"Sleeper {hits(total['slp_hits'], total['k'])}",
            delta_color="off", delta_arrow="off", border=True, help=_HITS_HELP,
        )
        st.metric(
            "Average miss",
            f"{_two_decimals(total['our_mae'])} pts",
            f"Sleeper {_two_decimals(total['slp_mae'])} pts",
            delta_color="off", delta_arrow="off", border=True, help=_MISS_HELP,
        )
        st.metric(
            "Rank correlation",
            _two_decimals(total["our_rho"]),
            f"Sleeper {_two_decimals(total['slp_rho'])}",
            delta_color="off", delta_arrow="off", border=True, help=_CORR_HELP,
        )
    st.write(fantasy_accuracy.week_summary(card))
    _accuracy_table(card, label="Position", column="position", slug="accuracy-week")
    st.caption(_accuracy_caption(total))


def _graded_week_paths(season: int) -> tuple[tuple[int, str], ...]:
    """(week, graded CSV) for each completely graded week of a season.

    Same build choice as the board: the latest published build per week, and
    only when that build's own grading is complete.
    """
    latest: dict[int, dict] = {}
    for build in published_builds(
        "fantasy", manifest=page_common.load_release_manifest(), root=_HERE
    ):
        try:
            if int(build["season"]) == int(season):
                latest[int(build["week"])] = build
        except (KeyError, TypeError, ValueError):
            continue
    paths = []
    for week, build in sorted(latest.items()):
        if not (build.get("grading") or {}).get("complete"):
            continue
        path = resolve_build_artifact(build, root=_HERE, prefer_graded=True)
        if path is not None and path.is_file():
            paths.append((week, str(path)))
    return tuple(paths)


@st.cache_data(ttl=3600, max_entries=8)
def _season_accuracy_table(
    season: int, graded_paths: tuple[tuple[int, str], ...]
) -> pd.DataFrame:
    """Keyed on the graded artifact paths, which carry immutable build IDs."""
    weeks = [
        (week, eligible_board_rows(_load_proj_csv(path), season, week))
        for week, path in graded_paths
    ]
    return fantasy_accuracy.season_table(weeks)


# Dataviz categorical slots 1 and 2 (dark step), validated on the site's dark surface.
_ACCURACY_OURS_COLOR = "#3987e5"
_ACCURACY_SLEEPER_COLOR = "#d95926"
_SITE_SURFACE = "#0B0F14"


def _season_accuracy_figure(weekly: pd.DataFrame):
    """Rank correlation by week, all positions: ours against Sleeper's."""
    import plotly.graph_objects as go

    weekly = weekly.sort_values("week")
    weeks = weekly["week"].astype(int).tolist()
    ours = weekly["our_rho"].round(2).tolist()
    theirs = weekly["slp_rho"].round(2).tolist()
    # The higher line's end label sits above its marker and the lower line's
    # below, so the labels cannot collide when the lines finish close together.
    ours_on_top = not (ours[-1] < theirs[-1])
    fig = go.Figure()
    for name, values, color, symbol, label_at in (
        ("Ours", ours, _ACCURACY_OURS_COLOR, "circle",
         "top right" if ours_on_top else "bottom right"),
        ("Sleeper", theirs, _ACCURACY_SLEEPER_COLOR, "diamond",
         "bottom right" if ours_on_top else "top right"),
    ):
        fig.add_trace(go.Scatter(
            x=weeks, y=values, name=name, mode="lines+markers+text",
            line=dict(color=color, width=2),
            marker=dict(size=9, color=color, symbol=symbol,
                        line=dict(color=_SITE_SURFACE, width=2)),
            text=[""] * (len(weeks) - 1) + [name], textposition=label_at,
            textfont=dict(color="#C9D1DC", size=12), cliponaxis=False,
            hovertemplate="%{y:.2f}<extra>" + name + "</extra>",
        ))
    plotted = [value for value in ours + theirs if value == value]
    fig.update_layout(
        height=280,
        margin=dict(l=48, r=64, t=28, b=44),
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#E7ECF3", size=12),
        legend=dict(orientation="h", x=0, y=1.0, xanchor="left", yanchor="bottom", title_text=""),
        hovermode="x unified",
        hoverlabel=dict(bgcolor="#17202b", font_color="#ffffff"),
        dragmode=False,
    )
    fig.update_xaxes(
        title_text="Week", dtick=1 if len(weeks) <= 9 else 2,
        range=[min(weeks) - 0.5, max(weeks) + 0.5],
        gridcolor="rgba(255,255,255,.08)", zeroline=False, fixedrange=True,
        tickfont=dict(color="#9AA4B2"),
    )
    fig.update_yaxes(
        title_text="Rank correlation", dtick=0.1, tickformat=".1f",
        range=[max(-1.0, math.floor((min(plotted) - 0.05) * 10) / 10) if plotted else 0,
               min(1.0, math.ceil((max(plotted) + 0.05) * 10) / 10) if plotted else 1],
        gridcolor="rgba(255,255,255,.08)", zeroline=False, fixedrange=True,
        tickfont=dict(color="#9AA4B2"),
    )
    return fig


def _accuracy_unavailable(err: Exception, note: str) -> None:
    """The postgame scorecard is an add-on: any failure in it shows one line, never a crash."""
    import logging as _logging
    _logging.warning("Weekly Fantasy ranking accuracy skipped: %r", err)
    st.info(note)


def _render_season_to_date(season: int) -> None:
    """Week-by-week view of every completely graded week of the season so far."""
    with st.expander("Season to date", expanded=False):
        try:
            table = _season_accuracy_table(int(season), _graded_week_paths(season))
            weekly = table.loc[table["position"] == fantasy_accuracy.ALL_LABEL]
            if weekly.empty:
                st.info("No graded weeks yet this season.")
                return
            st.caption("Rank correlation by week, all positions. Higher is better.")
            st.plotly_chart(
                _season_accuracy_figure(weekly), width="stretch",
                config={"displayModeBar": False, "scrollZoom": False},
            )
            _accuracy_table(
                weekly, label="Week", column="week", slug="accuracy-season", newest_first=True
            )
            st.write(fantasy_accuracy.season_summary(table))
            st.caption(
                "All positions combined, with the same definitions as the week scorecard. "
                "Each week is scored from its own completed grade."
            )
        except Exception as err:
            _accuracy_unavailable(err, "Season ranking accuracy is not available right now.")


def render():
    st.title("Weekly fantasy projections")
    st.caption(
        "Player rankings by scoring format, independent stat estimates when published, "
        "and postgame actuals."
    )
    available = available_projection_files()
    default = page_common.release_default_selection(
        "fantasy", (DEMO_SEASON, DEMO_WEEK)
    )
    season, week = _fantasy_season_week_controls(available, default)
    release_state = page_common.render_release_status("fantasy", season, week)
    selected_metadata, selected_grading = _selected_build_details(
        release_state, season=season, week=week
    )
    has_board = (season, week) in available
    if int(season) < LIVE_FROM_SEASON and has_board:
        st.badge("DEMO", icon=":material/science:", color="orange")
    public_note = (selected_metadata.get("release_review") or {}).get("public_note")
    if public_note:
        st.warning(str(public_note))
    published_at = release_state.get("published_at") if release_state else None
    last_updated = _format_last_updated(selected_grading.get("graded_at") or published_at)
    status_bits = []
    if int(season) >= LIVE_FROM_SEASON and has_board:
        if selected_grading.get("complete"):
            status_bits.append("Postgame")
        elif selected_grading.get("final_games"):
            status_bits.append("Partial results")
        else:
            status_bits.append("Pregame")
    if last_updated:
        status_bits.append(last_updated)
    if status_bits:
        st.caption(" · ".join(status_bits))
    if selected_metadata.get("first_release_excluded_games") == ["2026_13_KC_LA"]:
        st.warning(
            "KC at LAR is not on this board. It kicked off before the first Week 13 "
            "release, so no projections were made for either team."
        )
    scoring = DEFAULT_SCORING
    if has_board:
        scoring = st.segmented_control(
            "Scoring format", list(SCORING_MODES), default=DEFAULT_SCORING,
            key="wf_scoring", help="Choose how reception points are counted.",
        ) or DEFAULT_SCORING
        st.caption(
            f"Scoring view: **{scoring}**. Projection points recalculate from receptions; "
            "some receptions are estimated by position."
        )

    st.subheader(f"Week {week} · {season} season")

    if (season, week) not in available:
        if int(season) >= LIVE_FROM_SEASON:
            st.info(_coming_soon_copy(int(season), int(week)))
        else:
            listed = ", ".join(
                f"W{w}" for (s, w) in sorted(available) if s == season
            ) or "none for this season"
            st.info(
                f"No fantasy projections for Season {season} Week {week}. "
                f"Available weeks: {listed}. "
                "2025 on this page is a demo."
            )
    else:
        live_format_preview = (int(season), int(week)) == LIVE_FORMAT_PREVIEW
        if int(season) >= LIVE_FROM_SEASON:
            st.success(
                "Live 2026. Our model scores the players. Settled weeks add a scorecard "
                "comparing our rankings with Sleeper's. Completed releases show settled "
                "fantasy points, and later revisions change future games only."
            )
        elif live_format_preview:
            st.info(
                "2025 Week 17 demo: these are the frozen projections from the previous "
                "weekly model, shown in the 2026 layout. Rankings are simple by default; "
                "turn on More info for the full matchup and stat context. The source CSV "
                "has not been changed."
            )
        elif int(season) == DEMO_SEASON:
            st.info(f"This is the 2025 Week {week} demo from the previous weekly model.")
        preview_layout = _uses_preview_layout(season, week)

        _projection_source = _load_proj_csv(str(available[(season, week)]))
        manual_qb_rows = _projection_source.loc[_manual_qb_default(_projection_source)]
        manual_out_rows = manual_qb_rows.loc[
            _ruled_out_by_injury(manual_qb_rows)
            & _pregame_game_mask(manual_qb_rows)
        ]
        if not manual_out_rows.empty:
            names = ", ".join(
                f"{row.player_display_name} ({public_team_abbr(row.team)})"
                for row in manual_out_rows.itertuples(index=False)
            )
            st.warning(
                f"Manual QB default(s) included despite the source Out label: {names}. "
                "The Health marker still reflects the source report; this is a starter assumption, not clearance."
            )

        # Actual results (available after week is played). Complete graded
        # releases carry settled half-PPR points, so the public page can stay
        # postgame even when the external stats feed is unavailable.
        _actuals       = load_actual_stats(season, week)
        _graded_actuals = _actuals_from_graded_projection(_projection_source)
        if _graded_actuals:
            # Prefer settled release points over a cached, partial live feed.
            # Keep live stat components for the detailed actual-yards columns.
            _actuals = {**_actuals, **_graded_actuals}
        actuals_in     = bool(_actuals.get('half_ppr'))
        _half_ppr_dict     = _actuals.get('half_ppr',    {})
        actual_qb_pass_yds = _actuals.get('qb_pass_yds', {})
        actual_qb_rush_yds = _actuals.get('qb_rush_yds', {})
        actual_rush_yds    = _actuals.get('rb_rush_yds', {})
        actual_rb_rec_yds  = _actuals.get('rb_rec_yds',  {})
        actual_wr_rec_yds  = _actuals.get('wr_rec_yds',  {})
        actual_wr_recs     = _actuals.get('wr_recs',     {})
        actual_te_rec_yds  = _actuals.get('te_rec_yds',  {})
        actual_te_recs     = _actuals.get('te_recs',     {})
        actual_qb_recs     = _actuals.get('qb_recs',     {})
        actual_rb_recs     = _actuals.get('rb_recs',     {})
        actual_detail_available = any(
            _actuals.get(key)
            for key in (
                "qb_pass_yds", "qb_rush_yds", "rb_rush_yds", "rb_rec_yds",
                "wr_rec_yds", "wr_recs", "te_rec_yds", "te_recs",
                "qb_recs", "rb_recs",
            )
        )

        played_ids = (
            {str(pid) for pid in _half_ppr_dict} if actuals_in else None
        )
        unavailable_ids = (
            frozenset() if actuals_in else unavailable_roster_ids(season, week)
        )
        proj_df = eligible_board_rows(
            _projection_source,
            season,
            week,
            played_ids=played_ids,
            unavailable_ids=unavailable_ids,
        )

        tuesday_signal_rows = proj_df.loc[
            _tuesday_sleeper_projection_signal(proj_df)
            & _ruled_out_by_injury(proj_df)
            & _pregame_game_mask(proj_df)
        ]
        if not tuesday_signal_rows.empty:
            st.warning(
                f"Tuesday Sleeper signal: {len(tuesday_signal_rows)} provisional "
                f"{'projection' if len(tuesday_signal_rows) == 1 else 'projections'} in the rankings. "
                "Sleeper lists these players as Out or Doubtful but also projects points for them this week. "
                "That projection does not confirm they will play. Check the injury report before kickoff."
            )

        if _provisional_players(proj_df).any():
            st.caption(
                "**[Q] Provisional** means the player is questionable. "
                "Points assume he plays. Check the inactive list before kickoff."
            )

        _review_hidden_rows = eligible_board_rows(
            _projection_source, season, week, played_ids=played_ids,
            unavailable_ids=unavailable_ids, include_review_hidden=True,
        )
        _review_hidden_rows = _review_hidden_rows.loc[_review_hidden(_review_hidden_rows)]
        if not _review_hidden_rows.empty:
            with st.expander(
                f"Held out for role review ({len(_review_hidden_rows)})", expanded=False,
                icon=":material/rule:",
            ):
                st.caption(
                    "These players were active in their team's last game with no offensive snaps "
                    "or touches, or their availability data is missing. They are hidden from the "
                    "rankings until reviewed. This is a role flag, not an injury. The original "
                    "projection is shown for reference."
                )
                _held = _review_hidden_rows.rename(columns={
                    "player_display_name": "Player", "position": "Pos", "team": "Team",
                    "review_status": "Status", "review_reason": "Reason",
                    "review_original_projected_pts": "Original proj",
                })
                if "Team" in _held.columns:
                    _held["Team"] = _held["Team"].map(public_team_abbr)
                for column, labels in (("Status", _REVIEW_STATUS_LABELS),
                                       ("Reason", _REVIEW_REASON_LABELS)):
                    if column in _held.columns:
                        _held[column] = _held[column].map(lambda v, m=labels: _review_label(v, m))
                _held_cols = [c for c in ("Player", "Pos", "Team", "Status", "Reason", "Original proj")
                              if c in _held.columns]
                st.dataframe(_held[_held_cols].sort_values("Original proj", ascending=False)
                             if "Original proj" in _held_cols else _held[_held_cols],
                             hide_index=True)

        # Postgame ranking accuracy needs a completely graded 2026+ release. A
        # partial grade or a 2025 demo week shows nothing new.
        accuracy_card = rank_lookup = accuracy_error = None
        if (
            actuals_in
            and int(season) >= LIVE_FROM_SEASON
            and selected_grading.get("complete")
            and "actual_half_ppr" in _projection_source.columns
        ):
            try:
                ranked = fantasy_accuracy.rank_frame(
                    eligible_board_rows(_projection_source, season, week)
                )
                accuracy_card = fantasy_accuracy.position_scorecard(ranked)
                rank_lookup = _rank_lookup(ranked)
                rank_counts = ranked["position"].value_counts()
            except Exception as err:
                accuracy_card = rank_lookup = None
                accuracy_error = err
        accuracy_ready = accuracy_card is not None and not accuracy_card.empty
        _dnp_note = _actual_players_note(settled=bool(_graded_actuals), scored=accuracy_ready)
        # Ranks are graded in half-PPR, so under another format they would contradict Proj
        # and Actual Pts. Show them only in half-PPR and explain under the table.
        ranks_shown = accuracy_ready and scoring == DEFAULT_SCORING

        # The preview exercises the live 2026 surface, which has no legacy agent cards.
        fantasy_analysis = None
        if not live_format_preview:
            fa_path = str(_HERE / "fantasy" / f"agent_analysis_{season}_week{week}.json")
            try:
                if os.path.exists(fa_path):
                    with open(fa_path) as _f:
                        fantasy_analysis = json.load(_f)
            except (IOError, json.JSONDecodeError):
                fantasy_analysis = None

        if actuals_in:
            st.success(
                f"Results are in! Settled fantasy points are now shown alongside "
                f"projections for Week {week}."
            )
            if accuracy_ready:
                try:
                    _render_ranking_accuracy(accuracy_card)
                except Exception as err:
                    _accuracy_unavailable(err, "Ranking accuracy is not available for this release.")
                _render_season_to_date(season)
            elif accuracy_error is not None:
                _accuracy_unavailable(
                    accuracy_error, "Ranking accuracy is not available for this release."
                )
        else:
            st.caption("Actual stats appear after the week's results are in.")

        if _show_sleeper_comparison(season, week, actuals_in=actuals_in):
            st.info(
                "**Week 1 shows Sleeper's projection beside ours.** For start/sit "
                "ordering, use Sleeper where the two disagree this week.",
                icon=":material/compare_arrows:",
            )
            with st.expander("Why Sleeper is included for Week 1", expanded=False):
                st.markdown(
                    "Week 1 is the model's weakest week: with no current-season games "
                    "yet, every player's form comes from his last four games of last "
                    "season, which is mostly noise across an eight-month gap. Measured on 2025 "
                    "Week 1, our average error was smaller than Sleeper's at every "
                    "position, but our ordering was worse at every position (rank "
                    "correlation 0.73 against 0.78, and 0.70 against 0.83 at running "
                    "back). A start/sit board is a ranking, so Sleeper is the better bet "
                    "where the two disagree. The comparison column comes off in Week 2, "
                    "when the window fills with current-season games."
                )

        st.divider()

        show_more_info = False
        if preview_layout:
            detail_available = _preview_detail_available(proj_df)
            show_more_info = bool(st.toggle(
                "More info: projected yards for player props",
                value=False,
                key="wf_more_info",
                disabled=not detail_available,
                help=(
                    "Show projected pass, rush, and receiving yards by position, plus "
                    "last-four offensive EPA rank, implied team total, and health."
                ),
            )) and detail_available
            if detail_available:
                st.caption(
                    "Enable **More info** to compare our projected yardage with sportsbook "
                    "player-prop over/under lines. These are model estimates, not sportsbook "
                    "lines or betting recommendations."
                )
            else:
                st.caption(
                    "Player-prop yardage estimates will unlock here when the weekly release "
                    "includes component stat and matchup fields."
                )

        player_search = st.text_input(
            "Search player",
            placeholder="e.g. Mahomes, Jefferson, Kelce",
            key="fantasy_search"
        )

        ptab_qb, ptab_rb, ptab_wr, ptab_te = st.tabs(
            ["QB", "RB", "WR", "TE"],
            key="wf_position_tabs",
            on_change="rerun",
        )

        def injury_icon(score):
            if score >= 0.9:   return "✅"
            if score >= 0.5:   return "🟡"
            if score > 0:      return "⚠️"
            return "❌"

        def ordinal(n):
            if pd.isna(n):
                return "—"
            n = int(n)
            if 11 <= (n % 100) <= 13:
                return f"{n}th"
            return f"{n}{['th','st','nd','rd','th'][min(n % 10, 4)]}"

        def rank_color(rank, total=32):
            if pd.isna(rank):
                return ""
            ratio = (total - int(rank)) / (total - 1)
            r = int(255 * (1 - ratio))
            g = int(82 + 118 * ratio)
            return f"color: rgb({r},{g},82); font-weight: 600"

        def total_color(val, lo=16.0, hi=30.0):
            ratio = max(0.0, min(1.0, (val - lo) / (hi - lo)))
            r = int(255 * (1 - ratio))
            g = int(82 + 118 * ratio)
            return f"color: rgb({r},{g},82); font-weight: 600"

        def make_style_table(display_df):
            def _style(df):
                styles = pd.DataFrame("", index=df.index, columns=df.columns)
                if "Off EPA" in df.columns or "EPA Rank" in df.columns:
                    for i, rank in enumerate(display_df["off_epa_rank"]):
                        if "Off EPA" in df.columns:
                            styles.iloc[i, df.columns.get_loc("Off EPA")] = rank_color(rank)
                        if "EPA Rank" in df.columns:
                            styles.iloc[i, df.columns.get_loc("EPA Rank")] = rank_color(rank)
                if "Team Total" in df.columns:
                    for i, val in enumerate(display_df["implied_team_total"]):
                        styles.iloc[i, df.columns.get_loc("Team Total")] = total_color(val)
                styles["Proj Pts"] = "font-weight: 700; font-size: 15px"
                if "Actual Pts" in df.columns:
                    styles["Actual Pts"] = "font-weight: 700; font-size: 15px"
                if "Rk Δ" in df.columns:
                    styles["Rk Δ"] = df["Rk Δ"].map(_rank_delta_style)
                return styles
            return _style

        _early_req = ["position", "projected_pts"]
        _early_missing = [c for c in _early_req if c not in proj_df.columns]
        if _early_missing:
            st.warning(f"Projection CSV is missing columns: {_early_missing}.")
            st.stop()

        proj_df = proj_df.copy()
        proj_df = apply_weekly_scoring(proj_df, scoring)

        for ptab, pos in zip([ptab_qb, ptab_rb, ptab_wr, ptab_te], ["QB", "RB", "WR", "TE"]):
            if not ptab.open:
                continue
            with ptab:
                pos_subset = proj_df[proj_df["position"] == pos]
                if pos == "QB" and "depth_chart_position" in pos_subset.columns:
                    pos_subset = pos_subset[pos_subset["depth_chart_position"] == 1]
                    pos_subset = pos_subset.sort_values("_scoring_pts", ascending=False).drop_duplicates(subset="team")
                # Rows shown per position tab (the same pool the postgame scorecard compares).
                top_n = fantasy_accuracy.BOARD_TOP_N.get(pos, 20)
                pos_df = pos_subset.sort_values("_scoring_pts", ascending=False)
                if player_search:
                    mask = pos_df["player_display_name"].str.contains(player_search, case=False, na=False, regex=False)
                    pos_df = pos_df[mask]
                elif (
                    _show_sleeper_comparison(season, week, actuals_in=actuals_in)
                    and "_sleeper_scoring_pts" in pos_df.columns
                    and pos_df["_sleeper_scoring_pts"].notna().any()
                ):
                    # Week 1 only: show the UNION of our top N and Sleeper's top N.
                    # Our week-1 ordering is the weaker of the two (rank correlation
                    # 0.73 against 0.78), so cutting the board at our own top N hides
                    # players Sleeper ranks as startable. Measured on this slate that
                    # was 26 players, including Mark Andrews, Jayden Daniels and
                    # Jaylen Waddle, most of them on new teams whose windows still
                    # describe their old role. Rows stay sorted by our projection so
                    # the disagreement is visible rather than resolved silently.
                    ours = pos_df.head(top_n)
                    theirs = pos_df.nlargest(top_n, "_sleeper_scoring_pts")
                    pos_df = (
                        pd.concat([ours, theirs])
                        .drop_duplicates(subset="player_id")
                        .sort_values("_scoring_pts", ascending=False)
                    )
                else:
                    pos_df = pos_df.head(top_n)
                pos_df = pos_df.reset_index(drop=True)
                pos_df.index += 1

                has_qb_stats = pos == "QB" and "pred_qb_pass_yards" in pos_df.columns
                has_rb_yds   = pos == "RB" and "pred_rush_yards" in pos_df.columns
                has_wr_stats = pos == "WR" and "pred_wr_rec_yards" in pos_df.columns
                has_te_stats = pos == "TE" and "pred_te_rec_yards" in pos_df.columns

                _core_cols = ["player_id", "player_display_name", "team", "opponent_team",
                              "projected_pts"]
                _missing_req = [c for c in _core_cols if c not in pos_df.columns]
                if _missing_req:
                    st.warning(f"Projection CSV is missing columns: {_missing_req}.")
                    continue
                keep = list(_core_cols)
                for extra in ("injury_status_score", "is_home", "off_epa_roll4",
                              "off_epa_rank", "implied_team_total", "slp_proj"):
                    if extra in pos_df.columns:
                        keep.append(extra)
                display = pos_df[keep].copy()
                if preview_layout:
                    empty_stat = pd.Series(float("nan"), index=pos_df.index)
                    display["Proj Pass Yds"] = (
                        pd.to_numeric(pos_df["pred_qb_pass_yards"], errors="coerce")
                        if pos == "QB" and "pred_qb_pass_yards" in pos_df else empty_stat
                    )
                    if pos == "QB" and "pred_qb_rush_yards" in pos_df:
                        display["Proj Rush Yds"] = pd.to_numeric(
                            pos_df["pred_qb_rush_yards"], errors="coerce"
                        )
                    elif pos == "RB" and "pred_rush_yards" in pos_df:
                        display["Proj Rush Yds"] = pd.to_numeric(
                            pos_df["pred_rush_yards"], errors="coerce"
                        )
                    else:
                        display["Proj Rush Yds"] = empty_stat
                    if pos == "RB" and "pred_rec_yards" in pos_df:
                        display["Proj Rec Yds"] = pd.to_numeric(
                            pos_df["pred_rec_yards"], errors="coerce"
                        )
                    elif pos == "WR" and "pred_wr_rec_yards" in pos_df:
                        display["Proj Rec Yds"] = pd.to_numeric(
                            pos_df["pred_wr_rec_yards"], errors="coerce"
                        )
                    elif pos == "TE" and "pred_te_rec_yards" in pos_df:
                        display["Proj Rec Yds"] = pd.to_numeric(
                            pos_df["pred_te_rec_yards"], errors="coerce"
                        )
                    else:
                        display["Proj Rec Yds"] = empty_stat
                else:
                    if has_qb_stats:
                        display["Proj Pass Yds"] = pos_df["pred_qb_pass_yards"].fillna(0).round(0).astype(int)
                        display["Proj Rush Yds"] = pos_df["pred_qb_rush_yards"].fillna(0).round(0).astype(int)
                    if has_rb_yds:
                        display["Proj Rush Yds"] = pos_df["pred_rush_yards"].fillna(0).round(0).astype(int)
                        display["Proj Rec Yds"]  = pos_df["pred_rec_yards"].fillna(0).round(0).astype(int)
                    if has_wr_stats:
                        display["Proj Receptions"] = pos_df["pred_wr_receptions"].fillna(0).round(1)
                        display["Proj Rec Yds"]    = pos_df["pred_wr_rec_yards"].fillna(0).round(0).astype(int)
                    if has_te_stats:
                        display["Proj Receptions"] = pos_df["pred_te_receptions"].fillna(0).round(1)
                        display["Proj Rec Yds"]    = pos_df["pred_te_rec_yards"].fillna(0).round(0).astype(int)

                display["team"] = display["team"].map(public_team_abbr)
                display["opponent_team"] = display["opponent_team"].map(public_team_abbr)
                display["Player"] = display["player_display_name"] + " - " + display["team"]
                provisional = _provisional_players(pos_df)
                display.loc[provisional, "Player"] = "[Q] " + display.loc[provisional, "Player"]
                if "is_home" in display.columns:
                    sep = display["is_home"].map(lambda h: "vs" if h in (1, True, 1.0) else "@")
                    display["Opponent"] = sep + " " + display["opponent_team"].astype(str)
                else:
                    display["Opponent"] = display["opponent_team"]
                display["Proj Pts"] = pos_df["_scoring_pts"].round(1).to_numpy()
                has_health = "injury_status_score" in display.columns
                has_epa_value = "off_epa_roll4" in display.columns
                has_epa_rank = "off_epa_rank" in display.columns
                has_epa = has_epa_value and has_epa_rank
                has_total = "implied_team_total" in display.columns
                if has_health:
                    display["Health"] = display["injury_status_score"].map(injury_icon)
                if has_epa_value:
                    display["Off EPA"] = display["off_epa_roll4"].round(3)
                if has_epa_rank:
                    display["EPA Rank"] = display["off_epa_rank"].map(ordinal)
                if has_total:
                    display["Team Total"] = display["implied_team_total"].round(1)

                _show_slp = (
                    _show_sleeper_comparison(season, week, actuals_in=actuals_in)
                    and "slp_proj" in display.columns
                    and display["slp_proj"].notna().any()
                )
                if _show_slp:
                    display["Sleeper"] = pd.to_numeric(
                        pos_df.loc[display.index, "_sleeper_scoring_pts"], errors="coerce"
                    ).round(1)
                if preview_layout:
                    base_cols = _preview_table_columns(
                        pos, show_more_info, actuals_in=False, show_sleeper=_show_slp
                    )
                else:
                    extra_stat = []
                    if has_qb_stats:
                        extra_stat = ["Proj Pass Yds", "Proj Rush Yds"]
                    elif has_rb_yds:
                        extra_stat = ["Proj Rush Yds", "Proj Rec Yds"]
                    elif has_wr_stats or has_te_stats:
                        extra_stat = ["Proj Receptions", "Proj Rec Yds"]
                    tail = []
                    if has_epa:
                        tail.extend(["Off EPA", "EPA Rank"])
                    if has_total:
                        tail.append("Team Total")
                    if has_health:
                        tail.append("Health")
                    base_cols = ["Player", "Opponent", "Proj Pts"] + extra_stat + tail

                if actuals_in:
                    _actual_raw = display["player_id"].map(_half_ppr_dict)
                    _actual_recs = {"QB": actual_qb_recs, "RB": actual_rb_recs,
                                    "WR": actual_wr_recs, "TE": actual_te_recs}[pos]
                    display["Actual Pts"] = points_from_half_ppr(
                        _actual_raw, display["player_id"].map(_actual_recs), scoring
                    ).round(1)
                    if ranks_shown:
                        keys = display["player_id"].astype(str)
                        for column, source in (
                            ("Our Rk", "our_rank"), ("Finish", "finish_rank"),
                            ("Rk Δ", "rank_delta"),
                        ):
                            display[column] = keys.map(rank_lookup[source]).round().astype("Int64")
                    if preview_layout and actual_detail_available:
                        display["Actual Pass Yds"] = pd.to_numeric(
                            display["player_id"].map(actual_qb_pass_yds if pos == "QB" else {}),
                            errors="coerce",
                        )
                        if pos == "QB":
                            rush_actuals = actual_qb_rush_yds
                        elif pos == "RB":
                            rush_actuals = actual_rush_yds
                        else:
                            rush_actuals = {}
                        display["Actual Rush Yds"] = pd.to_numeric(
                            display["player_id"].map(rush_actuals), errors="coerce"
                        )
                        if pos == "RB":
                            rec_actuals = actual_rb_rec_yds
                        elif pos == "WR":
                            rec_actuals = actual_wr_rec_yds
                        elif pos == "TE":
                            rec_actuals = actual_te_rec_yds
                        else:
                            rec_actuals = {}
                        display["Actual Rec Yds"] = pd.to_numeric(
                            display["player_id"].map(rec_actuals), errors="coerce"
                        )
                        tbl_cols = _preview_table_columns(
                            pos,
                            show_more_info,
                            actuals_in=True,
                            actual_detail=True,
                            rank_columns=ranks_shown,
                        )
                    elif actual_detail_available and has_qb_stats:
                        display["Actual Pass Yds"] = pd.to_numeric(display["player_id"].map(actual_qb_pass_yds), errors="coerce")
                        display["Actual Rush Yds"] = pd.to_numeric(display["player_id"].map(actual_qb_rush_yds), errors="coerce")
                        tbl_cols = base_cols + ["Actual Pts", "Actual Pass Yds", "Actual Rush Yds"]
                    elif actual_detail_available and has_rb_yds:
                        display["Actual Rush Yds"] = pd.to_numeric(display["player_id"].map(actual_rush_yds),    errors="coerce")
                        display["Actual Rec Yds"]  = pd.to_numeric(display["player_id"].map(actual_rb_rec_yds),  errors="coerce")
                        tbl_cols = base_cols + ["Actual Pts", "Actual Rush Yds", "Actual Rec Yds"]
                    elif actual_detail_available and has_wr_stats:
                        display["Actual Receptions"] = pd.to_numeric(display["player_id"].map(actual_wr_recs),    errors="coerce")
                        display["Actual Rec Yds"]    = pd.to_numeric(display["player_id"].map(actual_wr_rec_yds), errors="coerce")
                        tbl_cols = base_cols + ["Actual Pts", "Actual Receptions", "Actual Rec Yds"]
                    elif actual_detail_available and has_te_stats:
                        display["Actual Receptions"] = pd.to_numeric(display["player_id"].map(actual_te_recs),    errors="coerce")
                        display["Actual Rec Yds"]    = pd.to_numeric(display["player_id"].map(actual_te_rec_yds), errors="coerce")
                        tbl_cols = base_cols + ["Actual Pts", "Actual Receptions", "Actual Rec Yds"]
                    else:
                        tbl_cols = base_cols + ["Actual Pts"]
                        if ranks_shown:
                            tbl_cols += PREVIEW_RANK_COLUMNS
                else:
                    tbl_cols = base_cols

                tbl = display[tbl_cols].copy()
                # Row counter for the table as currently sorted/searched — a reading aid only.
                tbl.insert(0, "#", range(1, len(tbl) + 1))
                style_fn = make_style_table(display)

                col_config = {
                    "#":          st.column_config.NumberColumn("#", format="%d", width=50, pinned=True,   # grid minimum; pinned = grow 0, so it keeps that exact width
                                      help="Row number in this table as currently sorted and filtered — a counter to keep your place, not a ranking."),
                    "Player":     st.column_config.TextColumn("Player",
                                      width=200 if accuracy_ready else None,   # room for the longest "Name - TEAM"
                                      help="Player name and NFL team."),
                    "Opponent":   st.column_config.TextColumn("Opponent",
                                      help="This week's opponent. '@' = away game, 'vs' = home game. Note: column sorts alphabetically — meaningful numeric sort not available for matchup labels."),
                    "EPA Rank":   st.column_config.TextColumn("EPA Rank",
                                      help="Team's last-four-game offensive EPA rank among all 32 NFL teams (1 = best offense, 32 = worst). Green is better; red is worse. Note: this text column sorts alphabetically."),
                    "Health":     st.column_config.TextColumn("Health",
                                      help="Player's status label from Sleeper. Tuesday labels can lag the upcoming week; a numeric current-week Sleeper projection lets an Out or Doubtful player remain on the board provisionally, but does not confirm they will play. IR, PUP, suspended, inactive, and players blocked by current roster data remain excluded. The marker still reflects Sleeper's label.\n\n✅ Healthy  🟡 Questionable\n\nNote: sorts alphabetically due to a Streamlit limitation."),
                    "Proj Pts":   st.column_config.NumberColumn("Proj Pts",   format="%.1f",
                                      help=f"Projected {scoring} fantasy points for this week. Standard = 0 points per reception, Half-PPR = 0.5, PPR = 1.0; yardage and touchdown scoring stays unchanged."),
                    "Sleeper":    st.column_config.NumberColumn("Sleeper",    format="%.1f",
                                      help=f"Sleeper's own {scoring} projection for this week, shown for comparison in week 1 only. On 2025 week 1 Sleeper ranked players better than we did at every position, so where the two disagree this week, theirs is the better bet. Not an input to our model."),
                    "Off EPA":    st.column_config.NumberColumn("Off EPA",    format="%+.3f",
                                      help="Team's offensive Expected Points Added (EPA) per play, averaged over the last 4 games. EPA measures how many points each play is worth above expectation. Higher = more efficient offense."),
                    "Team Total": st.column_config.NumberColumn("Team Total", format="%.1f",
                                      help="Vegas implied team total — the number of points Vegas expects this team to score. Derived by splitting the game over/under based on the point spread. Higher = Vegas expects more scoring, which generally means more fantasy opportunity."),
                }
                if preview_layout:
                    if show_more_info:
                        col_config["Proj Pass Yds"] = st.column_config.NumberColumn(
                            "Proj Pass Yds", format="%.1f",
                            help="Independent weekly passing-yards estimate. Blank when not applicable."
                        )
                        col_config["Proj Rush Yds"] = st.column_config.NumberColumn(
                            "Proj Rush Yds", format="%.1f",
                            help="Independent weekly rushing-yards estimate. Blank when not applicable."
                        )
                        col_config["Proj Rec Yds"] = st.column_config.NumberColumn(
                            "Proj Rec Yds", format="%.1f",
                            help="Independent weekly receiving-yards estimate. Blank when not applicable."
                        )
                else:
                    if has_qb_stats:
                        col_config["Proj Pass Yds"] = st.column_config.NumberColumn("Proj Pass Yds", format="%d",
                                          help="Projected passing yards for this game, from a separate XGBoost model trained specifically on QB passing stats. Useful as a reference for pass yards prop bets.")
                        col_config["Proj Rush Yds"] = st.column_config.NumberColumn("Proj Rush Yds", format="%d",
                                          help="Projected rushing yards for this game, from a separate XGBoost model trained on QB rushing stats. Useful as a reference for rush yards prop bets.")
                    if has_rb_yds:
                        col_config["Proj Rush Yds"] = st.column_config.NumberColumn("Proj Rush Yds", format="%d",
                                          help="Projected rushing yards for this game, from a separate XGBoost model trained on RB rushing stats. Useful as a reference for rush yards prop bets.")
                        col_config["Proj Rec Yds"]  = st.column_config.NumberColumn("Proj Rec Yds",  format="%d",
                                          help="Projected receiving yards for this game, from a separate XGBoost model trained on RB receiving stats. Useful as a reference for receiving yards prop bets.")
                    if has_wr_stats or has_te_stats:
                        col_config["Proj Receptions"] = st.column_config.NumberColumn("Proj Receptions", format="%.1f",
                                          help="Projected number of receptions for this game, from a separate XGBoost model. Useful as a reference for receptions prop bets.")
                        col_config["Proj Rec Yds"]    = st.column_config.NumberColumn("Proj Rec Yds",    format="%d",
                                          help="Projected receiving yards for this game, from a separate XGBoost model. Useful as a reference for receiving yards prop bets.")
                if actuals_in:
                    col_config["Actual Pts"]        = st.column_config.NumberColumn("Actual Pts",        format="%.1f",
                                      help=f"Actual half-PPR fantasy points scored in this game. {_dnp_note}")
                    if actual_detail_available:
                        col_config["Actual Pass Yds"]   = st.column_config.NumberColumn("Actual Pass Yds",   format="%d",
                                          help=f"Actual passing yards recorded in this game. {_dnp_note}")
                        col_config["Actual Rush Yds"]   = st.column_config.NumberColumn("Actual Rush Yds",   format="%d",
                                          help=f"Actual rushing yards recorded in this game. {_dnp_note}")
                        col_config["Actual Rec Yds"]    = st.column_config.NumberColumn("Actual Rec Yds",    format="%d",
                                          help=f"Actual receiving yards recorded in this game. {_dnp_note}")
                        col_config["Actual Receptions"] = st.column_config.NumberColumn("Actual Receptions", format="%.1f",
                                          help=f"Actual number of receptions recorded in this game. {_dnp_note}")
                    if ranks_shown:
                        col_config["Our Rk"] = st.column_config.NumberColumn("Our Rk", format="%d",
                                          help=f"Where we ranked him at {pos} this week, by our half-PPR projection. 1 = highest projection.")
                        col_config["Finish"] = st.column_config.NumberColumn("Finish", format="%d",
                                          help=_finish_help(pos, int(rank_counts.get(pos, 0))))
                        col_config["Rk Δ"] = st.column_config.NumberColumn("Rk Δ", format="%+d",
                                          help=_RK_DELTA_HELP)

                if preview_layout:
                    phone_keep = _preview_phone_columns(
                        tbl.columns, show_sleeper=_show_slp, postgame=accuracy_ready,
                    )
                else:
                    phone_keep = [col for col in LEGACY_PHONE_COLUMNS if col in tbl.columns]
                if "Actual Pts" in phone_keep or provisional.any():
                    # A provisional marker needs the counter's space beside a long name.
                    phone_keep = [col for col in phone_keep if col != "#"]
                phone_config = _phone_column_config(
                    phone_keep, col_config, postgame=accuracy_ready and preview_layout,
                )
                if provisional.any() and "Actual Pts" not in phone_keep:
                    phone_config["Player"]["width"] += _WF_PHONE_WIDTHS["#"]
                dataframe_phone_desktop(
                    tbl.style.apply(style_fn, axis=None),
                    tbl[phone_keep].style.apply(style_fn, axis=None),
                    slug=f"wf-{pos.lower()}",
                    hide_index=True,
                    width="stretch",
                    height=TABLE_HEIGHT,
                    column_config=col_config,
                    phone_column_config=phone_config,
                    key=(
                        f"wf_grid_{pos}_{season}_{week}_{player_search}_{len(tbl)}_"
                        f"{scoring}_{'detail' if show_more_info else 'simple'}"
                    ),
                )
                if accuracy_ready and not ranks_shown:
                    st.caption(_RANK_COLUMNS_NOTE)
                st.caption("Health: ✅ healthy · 🟡 questionable · ⚠️ doubtful · ❌ out (Sleeper status label).")

                # ── Agent Analysis ────────────────────────────────────────────
                if fantasy_analysis and pos in fantasy_analysis:
                    pa = fantasy_analysis[pos]
                    st.markdown("#### 🤖 Agent Analysis")

                    # Headers row
                    # jsa-ff-head / jsa-ff-pair are inert on desktop. The card rows below are
                    # a raw CSS grid that does NOT stack on a phone, so mobile.py keeps these
                    # two headers side by side with it rather than letting st.columns stack
                    # them away from the cards they label.
                    h1, h2 = st.columns(2)
                    h1.markdown(
                        "<div class='jsa-ff-head' style='background:#0d2b0d;border:1px solid #00c853;"
                        "border-radius:8px;padding:10px 16px'>"
                        "<span style='color:#00c853;font-weight:700;font-size:13px;"
                        "letter-spacing:1px'>📈 LIKELY TO OUTPERFORM</span></div>",
                        unsafe_allow_html=True
                    )
                    h2.markdown(
                        "<div class='jsa-ff-head' style='background:#2b0d0d;border:1px solid #ff5252;"
                        "border-radius:8px;padding:10px 16px'>"
                        "<span style='color:#ff5252;font-weight:700;font-size:13px;"
                        "letter-spacing:1px'>📉 LIKELY TO UNDERPERFORM</span></div>",
                        unsafe_allow_html=True
                    )

                    # Paired rows so each card pair shares the same height
                    ups = pa.get("upside", [])
                    dns = pa.get("downside", [])
                    for up, dn in _it.zip_longest(ups, dns):
                        card_style = "display:flex;flex-direction:column;justify-content:space-between;" \
                                     "border-radius:4px;padding:10px 14px;height:100%"
                        up_html = (
                            f"<div style='background:#1a2a1a;border-left:3px solid #00c853;{card_style}'>"
                            f"<b style='color:#e8e8e8'>{_html.escape(up['player'])}</b> "
                            f"<span style='color:#888;font-size:12px'>({_html.escape(public_team_abbr(up['team']))})</span><br>"
                            f"<span style='color:#aaa;font-size:13px'>{_html.escape(up['reason'])}</span>"
                            f"</div>"
                        ) if up else "<div></div>"
                        dn_html = (
                            f"<div style='background:#2a1a1a;border-left:3px solid #ff5252;{card_style}'>"
                            f"<b style='color:#e8e8e8'>{_html.escape(dn['player'])}</b> "
                            f"<span style='color:#888;font-size:12px'>({_html.escape(public_team_abbr(dn['team']))})</span><br>"
                            f"<span style='color:#aaa;font-size:13px'>{_html.escape(dn['reason'])}</span>"
                            f"</div>"
                        ) if dn else "<div></div>"
                        row_html = (
                            "<div class='jsa-ff-pair' style='display:grid;"
                            "grid-template-columns:1fr 1fr;"
                            "gap:8px;align-items:stretch;margin-top:8px'>"
                            + up_html + dn_html +
                            "</div>"
                        )
                        st.markdown(row_html, unsafe_allow_html=True)
                elif not preview_layout:
                    st.info("No agent notes for this week.")
