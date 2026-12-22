"""Draft Board page for the multipage site (site revamp Batch 2).

The flagship page: site orientation + page-purpose, the pre-season banner, then the board
itself rendered via draft_board_2026.render(). The board is the exact 180-player independent
v6 publication universe, with live Sleeper, ESPN, and Yahoo ADP and frozen Model Proj. All board
copy/logic lives in draft_board_2026; this module adds only the flagship strings.
"""
from datetime import timedelta

import streamlit as st

import dashboard_chrome as chrome
import draft_board_2026 as board
from seasonal_config import app_today, board_refresh_season_start

# Ratified 4d copy (verbatim).
ORIENTATION = ("I build machine-learning models for NFL betting and fantasy, run them "
               "live, and show my work: the numbers, the honest track record, and the "
               "code on my GitHub.")
PURPOSE_LEAD = ("My pre-season draft board: my model's exact 180-player 2026 "
                "projection universe. ")
PRESEASON_PURPOSE = PURPOSE_LEAD + (
    "Sleeper ADP (default), ESPN ADP, Yahoo ADP, or Model Draft Rank, Sleeper projections, "
    "and both rank gaps refresh through kickoff, then show the latest pre-kickoff "
    "snapshot; Model Proj points and ranks stay frozen by design.")


def render():
    # Lead with the title, then the byline + purpose, then (pre-season) the notice.
    st.title("2026 draft board")
    st.caption(ORIENTATION)
    _ss = board_refresh_season_start()
    preseason = app_today() < _ss
    last_update = _ss - timedelta(days=1)
    stopped = f"ADP stopped updating on {last_update:%B} {last_update.day}, {last_update.year}."
    st.markdown(f"**{PRESEASON_PURPOSE if preseason else PURPOSE_LEAD + stopped}**")
    if preseason:
        # No page_link here — this IS the Draft Board page, so the link would be circular.
        chrome.render_preseason_banner(None, _ss.year)
    else:
        st.info(
            "Sleeper, ESPN, and Yahoo ADP and Sleeper projections show the final preseason "
            "snapshot. The 2026 Model Proj and its ranks remain frozen by design."
        )
    board.render()
