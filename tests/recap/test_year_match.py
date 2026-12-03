from datetime import UTC, datetime

from aoe4replay.recap import stats, year_match

from .games import ME, year_of_games

END = datetime(2027, 1, 1, tzinfo=UTC)


def recap():
    return stats.build_recap(ME, year_of_games(), END, tz=UTC)


def summary(game_id, **own):
    return {
        "gameId": game_id,
        "duration": 900,
        "players": [
            {"profileId": ME, "apm": 123.4, **own},
            {"profileId": 3000, "resources": {"timestamps": [0, 60], "total": [0, 500]}},
        ],
    }


def test_valid_summary_needs_the_game_and_the_player():
    assert year_match.valid_summary(summary(5), 5, ME)
    assert not year_match.valid_summary(summary(5), 6, ME)
    assert not year_match.valid_summary(summary(5), 5, 42)
    assert not year_match.valid_summary(None, 5, ME)


def test_without_a_summary_the_brief_page_is_used():
    base = recap()
    card = year_match.append_year_match(base, ME, None).cards[-1]
    assert card.template == "last10-brief"
    values = dict(card.rows)
    assert values[year_match.YOU] == "player1001"
    assert values[year_match.OPPONENT_MMR] == "1,128"
    assert values[year_match.MMR_GAP] == "22"
    assert values[year_match.ELO_GAINED] == "+10"
    assert values[year_match.DATE] == "Mar 29, 2026"
    assert card.civilization_flags == ("english", "french")


def test_record_labels_drop_a_trailing_zero():
    assert year_match.record_labels((1, 1)) == ("2 games", "50%")
    assert year_match.record_labels((2, 1)) == ("3 games", "66.7%")
    assert year_match.record_labels((0, 0)) == ("—", "—")


def test_a_summary_makes_the_detail_page():
    base = recap()
    data = summary(
        base.match.game_id,
        actions={"feudalAge": [301, 400], "castle_age": [722]},
        buildOrder=[
            {"type": "Unit", "name": "Villager", "finished": [10, 20, 30]},
            {"type": "Unit", "name": "Spearman 2", "finished": [100, 110]},
            {"type": "Unit", "name": "Spearman 3", "finished": [200]},
            {"type": "Unit", "name": "Archer", "finished": [150]},
        ],
        resources={"timestamps": [0, 60, 120], "total": [0, 300, 900]},
    )
    card = year_match.append_year_match(base, ME, data).cards[-1]
    assert card.template == "last10-detail"
    stats_by_name = dict(card.year_match.stats)
    assert stats_by_name["APM"] == "123"
    assert stats_by_name["Most produced unit"] == "Spearman · 3"  # villagers don't count
    assert stats_by_name["Feudal Age"] == "5:01"
    assert stats_by_name["Castle Age"] == "12:02"
    assert stats_by_name["Imperial Age"] == "—"
    assert card.year_match.scores[0] == ((0, 0), (60, 300), (120, 900))
    assert card.year_match.scores[1] == ((0, 0), (60, 500))  # the opponent's line
    assert card.year_match.duration == 900


def test_no_eligible_win_still_closes_the_deck():
    base = stats.build_recap(ME, year_of_games(), END, tz=UTC)
    from dataclasses import replace

    card = year_match.append_year_match(replace(base, match=None), ME, None).cards[-1]
    assert card.hero == "No eligible win"
    assert card.template == "last10-brief"


def test_an_empty_recap_gets_no_year_match_page():
    empty = stats.Recap("x", ())
    assert year_match.append_year_match(empty, ME, None).cards == ()
