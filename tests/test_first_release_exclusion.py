"""The published 2026 Week 13 first release omits only KC@LA, and nothing else can."""
import json
from pathlib import Path

import pandas as pd
import pytest

from publishing.validators import ValidationReport, _validate_fantasy

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "data/releases/builds/fantasy/2026/week13/fantasy-2026w13-5507696facab"
SCHEDULE = [("2026_13_KC_LA", "LA", "KC", "2026-12-03", "20:15"),
            ("2026_13_DET_ATL", "ATL", "DET", "2026-12-06", "13:00")]


def _inputs():
    frame = pd.read_csv(BUILD / "artifact.csv")
    frame = frame[frame.game_id.eq("2026_13_DET_ATL")].reset_index(drop=True)
    meta = json.loads((BUILD / "metadata.json").read_text(encoding="utf-8"))
    for key in list(meta):
        if key.startswith("expected_") or key in ("position_counts", "team_position_counts"):
            meta.pop(key)
    schedule = pd.DataFrame(
        [(g, h, a, d, t, 2026, 13, "REG") for g, h, a, d, t in SCHEDULE],
        columns=["game_id", "home_team", "away_team", "gameday", "gametime", "season", "week", "game_type"],
    )
    return frame, meta, schedule


def _errors(frame, meta, schedule):
    report = ValidationReport(product="fantasy")
    _validate_fantasy(report, frame, meta, schedule)
    # Two-game toy slate: position minimums and sidecar hashes are out of scope.
    return " | ".join(report.errors)


def test_approved_exclusion_clears_schedule_and_kickoff_checks():
    errors = _errors(*_inputs())
    assert "schedule team coverage" not in errors
    assert "post-kickoff" not in errors
    assert "first-release" not in errors


def test_without_the_flag_the_missing_game_still_fails():
    frame, meta, schedule = _inputs()
    meta.pop("first_release_excluded_games")
    errors = _errors(frame, meta, schedule)
    assert "schedule team coverage" in errors and "post-kickoff" in errors


def test_started_remaining_game_still_fails():
    frame, meta, schedule = _inputs()
    meta["produced_at"] = "2026-12-06T19:00:00Z"
    assert "post-kickoff" in _errors(frame, meta, schedule)


@pytest.mark.parametrize("change", [{"week": 14}, {"first_release_excluded_games": ["2026_13_DET_ATL"]},
                                    {"rolling_refresh": {"x": 1}}])
def test_other_cases_are_rejected(change):
    frame, meta, schedule = _inputs()
    meta.update(change)
    schedule["week"] = meta["week"]
    assert "first-release" in _errors(frame, meta, schedule)
