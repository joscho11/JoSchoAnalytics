"""Public UI for the reviewed DraftKings Classic optimizer."""
from __future__ import annotations

from io import BytesIO

import pandas as pd
import streamlit as st

import dfs_runtime as runtime
from dashboard_chrome import TABLE_HEIGHT, exact_table_height, dataframe_phone_desktop
from team_display import public_matchup_text, public_team_abbr

_LINEUP_PHONE_COLS = ["Slot", "Player", "Salary", "DK projection"]
_HISTORY_PHONE_COLS = ["Slot", "Player", "Salary", "Actual"]
# Neither phone table had an explicit phone column_config (dataframe_phone_desktop's
# fallback just filters the desktop config to these columns), so the grid auto-sized
# every column with no pinning and rendered two blank trailing rows worth of leftover
# width as dead space. Slot+Player pinned, explicit px widths sized to fit each
# column's own (unchanged) header text without ellipsis.
_LINEUP_PHONE_WIDTHS = {"Slot": 46, "Player": 130, "Salary": 64, "DK projection": 100}
_HISTORY_PHONE_WIDTHS = {"Slot": 46, "Player": 130, "Salary": 64, "Actual": 70}


def _player_labels(pool: pd.DataFrame) -> dict[str, str]:
    labels = {}
    for row in pool[pool["optimization_eligible"]].itertuples():
        labels[str(row.player_key)] = (
            f"{row.name} · {row.position} · {public_team_abbr(row.team)} · ${int(row.salary):,} · {row.dfs_proj_pts:.1f} pts"
        )
    return labels


def _render_pool_summary(pool: pd.DataFrame, summary: dict) -> None:
    eligible = pool[pool["optimization_eligible"]]
    salary_skill = pool[pool["salary_eligible"] & pool["position"].ne("DST")]
    coverage = 100.0 * float(salary_skill["used_model"].mean()) if len(salary_skill) else 0.0
    excluded = int((~pool["optimization_eligible"]).sum())

    with st.container(horizontal=True, key="jsa-metric-even-dfs"):
        st.metric("Players", f"{len(pool):,}", border=True)
        st.metric("Eligible", f"{len(eligible):,}", border=True)
        coverage_label = (
            "Projection coverage" if pool.attrs.get("projection_overrides") else "Model coverage"
        )
        st.metric(coverage_label, f"{coverage:.1f}%", border=True)
        st.metric("Excluded", f"{excluded:,}", border=True)
    games = public_matchup_text(", ".join(summary.get("games", []))) or "Game metadata unavailable"
    dst_note = pool.attrs.get("dst_caption", "DST: DraftKings average (no game line)")
    st.caption(f"{summary.get('n_games', 0)} games · {games} · {dst_note}.")

    n_review = int(pool.attrs.get("review_excluded_count", 0))
    if n_review:
        st.caption(
            f"{n_review} player(s) are held out pending role review: active last game with no "
            "offensive snaps or touches, or missing availability data. Their projections stay in "
            "the audit table below. This is a role flag, not an injury."
        )
    audit = pool[
        ["name", "position", "team", "salary", "status", "match", "match_name",
         "dfs_proj_pts", "optimization_eligible", "exclusion_reason"]
    ].rename(columns={
        "name": "Player", "position": "Pos", "team": "Team", "salary": "Salary",
        "status": "Status", "match": "Match", "match_name": "Projection player",
        "dfs_proj_pts": "DK projection", "optimization_eligible": "Eligible",
        "exclusion_reason": "Exclusion reason",
    })
    audit["Team"] = audit["Team"].map(public_team_abbr)
    with st.expander("Review projection matches", expanded=False, icon=":material/fact_check:"):
        st.dataframe(
            audit,
            hide_index=True,
            column_config={
                "Salary": st.column_config.NumberColumn(format="$%d"),
                "DK projection": st.column_config.NumberColumn(format="%.1f"),
                "Eligible": st.column_config.CheckboxColumn(),
            },
        )


def _render_lineup(pipeline, lineup: pd.DataFrame) -> None:
    salary = int(lineup["salary"].sum())
    projection = float(lineup["dfs_proj_pts"].sum())
    st.subheader("Optimized lineup")
    with st.container(horizontal=True, key="jsa-metric-even-dfs-lineup"):
        st.metric("Projected DK points", f"{projection:.1f}", border=True)
        st.metric("Salary used", f"${salary:,}", border=True)
        st.metric("Cap remaining", f"${50_000 - salary:,}", border=True)

    table = lineup[["Slot", "name", "position", "team", "salary", "dfs_proj_pts", "status"]].rename(
        columns={"name": "Player", "position": "Pos", "team": "Team", "salary": "Salary",
                 "dfs_proj_pts": "DK projection", "status": "Status"}
    )
    table["Team"] = table["Team"].map(public_team_abbr)
    col_config = {
        "Salary": st.column_config.NumberColumn(format="$%d"),
        "DK projection": st.column_config.NumberColumn(format="%.1f"),
    }
    phone_cols = [col for col in _LINEUP_PHONE_COLS if col in table.columns]
    phone_col_config = {
        "Slot": st.column_config.TextColumn("Slot", width=_LINEUP_PHONE_WIDTHS["Slot"], pinned=True),
        "Player": st.column_config.TextColumn("Player", width=_LINEUP_PHONE_WIDTHS["Player"], pinned=True),
        "Salary": st.column_config.NumberColumn(
            "Salary", format="$%d", width=_LINEUP_PHONE_WIDTHS["Salary"]),
        "DK projection": st.column_config.NumberColumn(
            "DK projection", format="%.1f", width=_LINEUP_PHONE_WIDTHS["DK projection"]),
    }
    phone_col_config = {k: v for k, v in phone_col_config.items() if k in phone_cols}
    dataframe_phone_desktop(
        table,
        table[phone_cols],
        slug="dfs-lineup",
        hide_index=True,
        width="stretch",
        height=exact_table_height(len(table)),
        column_config=col_config,
        phone_column_config=phone_col_config,
        key="dfs_lineup_grid",
    )
    st.download_button(
        "Download DraftKings lineup",
        data=pipeline.lineup_csv_text(lineup),
        file_name="dk_lineup.csv",
        mime="text/csv",
        type="primary",
        icon=":material/download:",
    )


def _history_table(lineup: dict) -> pd.DataFrame:
    """The lineup's nine rows plus a Total row, built from the published totals."""
    table = pd.DataFrame(lineup["players"]).rename(columns={
        "slot": "Slot", "player": "Player", "pos": "Pos", "team": "Team",
        "salary": "Salary", "ceiling": "Ceiling", "mean": "Mean",
        "actual": "Actual", "own": "Own",
    })[["Slot", "Player", "Pos", "Team", "Salary", "Ceiling", "Mean", "Actual", "Own"]]
    table["Team"] = table["Team"].map(public_team_abbr)
    total = {
        "Slot": "Total", "Player": "", "Pos": "", "Team": "",
        "Salary": lineup["salary"], "Ceiling": lineup["total_ceiling"],
        "Mean": lineup["total_mean"], "Actual": lineup["total_actual"], "Own": "",
    }
    return pd.concat([table, pd.DataFrame([total])], ignore_index=True)


def _bold_last_row(frame: pd.DataFrame):
    last = len(frame) - 1
    return frame.style.apply(
        lambda row: ["font-weight: 700" if row.name == last else "" for _ in row], axis=1
    )


def _render_history_lineup_table(lineup: dict, *, season: int, week: int) -> None:
    table = _history_table(lineup)
    col_config = {
        "Salary": st.column_config.NumberColumn(format="%d"),
        "Ceiling": st.column_config.NumberColumn(format="%.1f"),
        "Mean": st.column_config.NumberColumn(format="%.1f"),
        "Actual": st.column_config.NumberColumn(format="%.1f"),
    }
    phone_cols = [col for col in _HISTORY_PHONE_COLS if col in table.columns]
    phone_col_config = {
        "Slot": st.column_config.TextColumn("Slot", width=_HISTORY_PHONE_WIDTHS["Slot"], pinned=True),
        "Player": st.column_config.TextColumn("Player", width=_HISTORY_PHONE_WIDTHS["Player"], pinned=True),
        "Salary": st.column_config.NumberColumn(
            "Salary", format="%d", width=_HISTORY_PHONE_WIDTHS["Salary"]),
        "Actual": st.column_config.NumberColumn(
            "Actual", format="%.1f", width=_HISTORY_PHONE_WIDTHS["Actual"]),
    }
    phone_col_config = {k: v for k, v in phone_col_config.items() if k in phone_cols}
    dataframe_phone_desktop(
        _bold_last_row(table),
        _bold_last_row(table[phone_cols]),
        slug=f"dfs-history-{season}-{week}-{lineup['kind']}",
        hide_index=True,
        width="stretch",
        height=exact_table_height(len(table)),
        column_config=col_config,
        phone_column_config=phone_col_config,
        key=f"dfs_history_grid_{season}_{week}_{lineup['kind']}",
    )


def _render_history_week(payload: dict, *, season: int) -> None:
    week = int(payload["week"])
    field = payload.get("field") or {}
    field_parts = []
    if "median" in field:
        field_parts.append(f"field median {field['median']} pts")
    if "top" in field:
        field_parts.append(f"top score {field['top']} pts")
    if field_parts:
        st.caption(", ".join(field_parts).capitalize() + ".")
    lineups = payload.get("lineups", [])
    for lineup in lineups:
        with st.container(border=True, key=f"jsa-dfs-history-{season}-{week}-{lineup['kind']}"):
            if len(lineups) > 1 or lineup.get("hypothetical", False):
                st.markdown(f"**{lineup['label']}**")
            with st.container(horizontal=True, key=f"jsa-metric-even-dfs-history-{lineup['kind']}"):
                st.metric("Actual DK points", f"{lineup['total_actual']:.1f}", border=True)
                finish_label = "Hypothetical finish" if lineup.get("hypothetical", False) else "Finish"
                st.metric(finish_label, f"Top {lineup['top_pct']}%", border=True)
            _render_history_lineup_table(lineup, season=season, week=week)


def _render_history() -> None:
    st.subheader("History")
    st.caption(
        "Tournament lineups rebuilt after each week from the pre-kickoff projections, "
        "scored with official DraftKings points, percentile against every lineup in one "
        "large DraftKings tournament field."
    )
    seasons = runtime.history_seasons()
    if not seasons:
        st.info("No published History weeks yet.")
        return

    pick_season, pick_week = st.columns(2)
    season = pick_season.selectbox("Season", seasons, key="dfs_history_season")
    by_week = {int(payload["week"]): payload for payload in runtime.load_history(season)}
    week_numbers = sorted(by_week)
    # Keyed by season so switching seasons resets the week to that season's latest.
    week = pick_week.selectbox(
        "Week",
        week_numbers,
        index=len(week_numbers) - 1,
        format_func=lambda number: f"Week {number}",
        key=f"dfs_history_week_{season}",
    )
    _render_history_week(by_week[week], season=season)
    st.caption("One field per week is a small sample, not a win rate.")


def render():
    st.title("DFS optimizer")
    with st.container(horizontal=True, vertical_alignment="center"):
        st.badge("Beta", icon=":material/science:", color="orange")
        st.caption(
            "DraftKings NFL Classic. Projections converted to DK points. "
            "Integer lineup under the $50,000 cap."
        )
    st.warning(
        "Cash optimizes expected points; Tournament optimizes an "
        "85th-percentile player ceiling when ceiling data is published. Neither mode models "
        "stacking, ownership, or the full DraftKings player pool. Treat every lineup as a "
        "starting point, not a play.",
        icon=":material/science:",
    )
    with st.expander("What this beta does — and does not do", expanded=False):
        st.markdown(
            "Cash builds the highest-expected-score lineup from mean projections. "
            "Tournament swaps in a per-player 85th-percentile ceiling, which is the "
            "right direction for GPPs (first place usually needs about 4 points per "
            "$1,000 of salary, around 200 points), but a ceiling objective alone is not a GPP "
            "model. There is no stacking or ownership leverage yet, so the lineup "
            "ignores correlation between a quarterback and his receivers and ignores "
            "what the field will roster. Anyone we do not project is excluded, which "
            "mostly removes minimum-salary players.\n\n"
            "**Projection source, when using the published artifact:** Week 1 comes "
            "from Sleeper, mapped onto DraftKings Classic scoring with one calibration "
            "per position — Sleeper ranked players better than our own model at a "
            "season boundary on the 2025 check (Spearman 0.786 against 0.729), and "
            "our model has no in-season form yet in Week 1. From Week 2 the site's own "
            "half-PPR projections take over, calibrated the same way against actual DK "
            "points on 2025 out-of-sample predictions. Neither source is a model "
            "trained directly on DraftKings scoring."
        )

    view = st.segmented_control(
        "View",
        options=["Optimizer", "History"],
        default="Optimizer",
        key="dfs_view",
    )
    if view is None:
        view = "Optimizer"
    if view == "History":
        _render_history()
        return

    try:
        pipeline = runtime.load_pipeline()
    except runtime.DfsRuntimeUnavailable as exc:
        st.info(
            "DFS optimizer runtime is unavailable. Install the public site dependencies "
            "and reload this page."
        )
        st.caption(str(exc))
        return

    active_fantasy, _active_fantasy_path = runtime.active_fantasy_source()
    public_note = runtime.fantasy_release_note(active_fantasy)
    if public_note:
        st.warning(public_note)
    published_projection = runtime.active_projection_path(active_fantasy)
    published_metadata = (
        runtime.projection_metadata(published_projection) if published_projection else None
    )
    salary_upload = st.file_uploader(
        "DraftKings salary CSV",
        type=["csv"],
        key="dfs_salary_upload",
        help="Use the salary export from the NFL Classic contest you want to optimize.",
    )
    with st.expander("Advanced: override the projection artifact", expanded=False):
        projection_upload = st.file_uploader(
            "Direct-DK projection CSV",
            type=["csv"],
            key="dfs_projection_upload",
            help="Only needed to override the verified published artifact, or if none exists yet for this week.",
        )

    if salary_upload is None:
        st.info("Upload a DraftKings NFL Classic salary CSV to inspect the slate.", icon=":material/upload_file:")
        if active_fantasy is not None:
            season = int(active_fantasy["season"])
            week = int(active_fantasy["week"])
            if published_projection is not None:
                if published_metadata:
                    season = int(published_metadata["season"])
                    week = int(published_metadata["week"])
                st.caption(f"Verified DFS projections ready for {season} Week {week}.")
            else:
                st.caption(f"Fantasy projections are published for {season} Week {week}; DFS conversion is pending.")
        return

    salary_bytes = runtime.read_bytes(salary_upload)
    try:
        salary_frame = pipeline.salary_eligibility(
            pipeline.load_dk_salaries(BytesIO(salary_bytes))
        )
        salary_summary = pipeline.slate_summary(salary_frame)
        if not salary_summary["dates"]:
            raise ValueError("salary slate has no parsable Game Info date")
        if not salary_frame["salary_eligible"].any():
            raise ValueError("salary file contains no eligible NFL Classic players")
    except (KeyError, ValueError, pd.errors.ParserError) as exc:
        st.error(f"Salary validation failed: {exc}", icon=":material/error:")
        return

    dates = ", ".join(salary_summary["dates"])
    st.success(
        f"Salary slate accepted: {salary_summary['n_rows']:,} players · "
        f"{salary_summary['n_games']} games · {dates}."
    )

    if projection_upload is not None:
        projection_bytes = runtime.read_bytes(projection_upload)
        projection_label = projection_upload.name
    else:
        if published_projection is None:
            if active_fantasy is None:
                pending = "Direct-DK projections for this slate are not published yet."
            else:
                pending = (
                    f"{int(active_fantasy['season'])} Week {int(active_fantasy['week'])} "
                    "DFS projections are not published yet."
                )
            st.warning(
                f"Your salary file is valid. {pending} The optimizer cannot generate a lineup "
                "until a verified projection artifact is available. Upload a compatible direct-DK "
                "projection CSV or try again after the weekly sync completes."
            )
            return
        if not runtime.projection_matches_slate(
            published_projection, salary_frame, pipeline.norm_team
        ):
            st.warning(
                "Your salary file is valid, but the published DFS projections do not match its "
                "games and dates. Upload a compatible direct-DK projection CSV or use the salary "
                "export for the published week."
            )
            return
        projection_bytes = published_projection.read_bytes()
        projection_label = published_projection.name

    # Cash maximises the expected score. Tournaments pay the right tail, so they
    # optimise an 85th-percentile OUTCOME instead. Residuals are right skewed:
    # the median residual is negative at every position while the mean is zero,
    # so most players miss their projection and a few blow past it. A winning
    # GPP lineup is roughly 4x salary per $1000, about 200 points, which the
    # mean objective cannot reach by construction.
    _probe = pd.read_csv(BytesIO(projection_bytes))
    has_ceiling = "ceiling_pts" in _probe.columns and bool(_probe["ceiling_pts"].notna().any())
    if not has_ceiling:
        st.session_state["dfs_objective"] = "Cash (expected points)"
    objective = st.segmented_control(
        "Objective",
        options=["Cash (expected points)", "Tournament (ceiling)"],
        default="Tournament (ceiling)" if has_ceiling else "Cash (expected points)",
        key="dfs_objective",
        disabled=not has_ceiling,
        help=(
            "Cash builds the highest expected score. Tournament swaps in an "
            "85th-percentile outcome per player, which is what a first-place "
            "lineup actually needs. Ceiling models neither stacking nor "
            "ownership, so it is a starting point for a GPP, not a full one."
        ),
    ) or "Cash (expected points)"
    if not has_ceiling:
        st.caption(
            "Tournament mode is unavailable: this projection file has no upside (ceiling) "
            "projections, so the lineup is built on expected points."
        )
    use_ceiling = has_ceiling and objective.startswith("Tournament")
    if use_ceiling:
        _pf = pd.read_csv(BytesIO(projection_bytes))
        _pf["projected_pts"] = pd.to_numeric(_pf["ceiling_pts"], errors="coerce")
        projection_bytes = _pf.to_csv(index=False).encode("utf-8")
        projection_label = f"{projection_label} (ceiling)"

    source_key = runtime.source_digest(salary_bytes, projection_bytes)
    if st.session_state.get("dfs_input_key") != source_key:
        st.session_state["dfs_input_key"] = source_key
        st.session_state.pop("dfs_lineup", None)

    try:
        pool = pipeline.build_pool(BytesIO(salary_bytes), BytesIO(projection_bytes))
        summary = pipeline.slate_summary(pool)
        if projection_upload is None and published_metadata:
            pool.attrs["projection_overrides"] = published_metadata.get("projection_overrides", [])
    except (KeyError, ValueError, pd.errors.ParserError) as exc:
        st.error(f"Slate validation failed: {exc}", icon=":material/error:")
        return

    stale_team = pool["match"].eq("team_mismatch") & pool["optimization_eligible"]
    n_stale = int(stale_team.sum())
    if n_stale:
        exclude_stale = st.checkbox(
            f"Exclude {n_stale} player{'s' if n_stale != 1 else ''} matched on name only "
            "with a mismatched team (possibly stale opponent context)",
            value=True,
            key="dfs_exclude_stale_team",
            help="These rows matched a projection by name, but the projection's team "
                 "disagrees with the salary slate's team (a trade or a stale artifact). "
                 "Their opponent context may not reflect this week's actual matchup.",
        )
        if exclude_stale:
            pool = pool.copy()
            pool.loc[stale_team, "optimization_eligible"] = False
            pool.loc[stale_team, "exclusion_reason"] = "excluded:team_mismatch"

    st.caption(
        f"Projection source: {'your uploaded file' if projection_upload is not None else 'published weekly artifact'}"
        f"{' (ceiling)' if use_ceiling else ''} · "
        f"{pool.attrs['projection_season']} Week {pool.attrs['projection_week']} · direct DK points"
    )
    if projection_upload is None:
        projection_overrides = (published_metadata or {}).get("projection_overrides", [])
        if projection_overrides:
            override_notes = []
            for override in projection_overrides:
                source = (override.get("projection_source") or {}).get(
                    "name", "a sourced projection"
                )
                mean = pd.to_numeric(override.get("direct_dk_projection"), errors="coerce")
                ceiling = pd.to_numeric(override.get("ceiling_pts"), errors="coerce")
                if pd.notna(mean) and pd.notna(ceiling):
                    override_notes.append(
                        f"{override.get('player_display_name', 'Player')}: {mean:.1f} mean / "
                        f"{ceiling:.1f} ceiling DK points from {source}, calibrated to DK points"
                    )
            if override_notes:
                st.caption(
                    "Projection source note: " + "; ".join(override_notes)
                    + ". Other players use the published Weekly Fantasy model."
                )
        st.caption(
            "Using the published artifact. The \"What this beta does\" box above explains "
            "how Week 1 and later-week projections are built.",
            help="Full methodology, including the 2025 Sleeper-vs-model check, is in the expander at the top of the page.",
        )
    _render_pool_summary(pool, summary)
    labels = _player_labels(pool)
    eligible = pool[pool["optimization_eligible"]]
    position_counts = eligible["position"].value_counts().to_dict()
    required = {"QB": 1, "RB": 2, "WR": 3, "TE": 1, "DST": 1}
    missing = {pos: need - position_counts.get(pos, 0) for pos, need in required.items()
               if position_counts.get(pos, 0) < need}
    if missing or int(eligible["position"].isin(["RB", "WR", "TE"]).sum()) < 7:
        st.error(f"The eligible pool cannot form a Classic roster. Missing position depth: {missing}")
        return

    with st.form("dfs_optimize_form"):
        st.subheader("Lineup controls")
        with st.container(key="jsa-dfs-lock-exclude"):
            left, right = st.columns(2)
            locked = left.multiselect(
                "Lock players",
                options=list(labels),
                format_func=labels.get,
                key="dfs_locked",
            )
            excluded = right.multiselect(
                "Exclude players",
                options=list(labels),
                format_func=labels.get,
                key="dfs_excluded",
            )
        submitted = st.form_submit_button(
            "Optimize lineup",
            type="primary",
            icon=":material/auto_awesome:",
        )

    if submitted:
        st.session_state.pop("dfs_lineup", None)
        overlap = sorted(set(locked) & set(excluded))
        if overlap:
            st.error("A player cannot be both locked and excluded.")
        else:
            try:
                lineup = pipeline.solve_pool(pool, locked=locked, excluded=excluded)
            except (ValueError, RuntimeError) as exc:
                st.error(f"No legal lineup satisfies these locks and exclusions: {exc}")
            else:
                if lineup is None:
                    st.error("No legal lineup satisfies these locks and exclusions.")
                else:
                    st.session_state["dfs_lineup"] = lineup

    lineup = st.session_state.get("dfs_lineup")
    if isinstance(lineup, pd.DataFrame):
        _render_lineup(pipeline, lineup)

    st.caption(
        "Public optimizer preview. OUT/IR/D/PUP/SUSP/NFI and unmatched skill players are excluded by default; "
        "questionable players remain eligible. Verify late news and the DraftKings import preview before entry."
    )
    st.caption(
        "The optimizer maximizes this model's projections; historical diagnostics have not established a "
        "projection edge. Treat the output as research, not a performance claim."
    )
