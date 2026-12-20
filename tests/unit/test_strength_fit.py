"""The strength FIT encoder writes files Garmin's FIT profile can read back."""
import datetime
import io

import fitparse
import pytest

from garmin_mcp.strength_fit import (
    UNKNOWN_EXERCISE,
    build_strength_fit,
    exercise_ids,
    parse_sets,
)

CHICAGO = datetime.timezone(datetime.timedelta(hours=-6))
START = datetime.datetime(2026, 12, 19, 18, 0, tzinfo=CHICAGO)


def _messages(data, name):
    fit = fitparse.FitFile(io.BytesIO(data))
    return [{f.name: f.value for f in m} for m in fit.get_messages(name)]


def test_time_only_session_is_strength_training():
    data = build_strength_fit(START, 3600)
    (session,) = _messages(data, "session")
    assert session["sport"] == "training"
    assert session["sub_sport"] == "strength_training"
    assert session["total_elapsed_time"] == 3600
    assert session["start_time"] == datetime.datetime(2026, 12, 20, 0, 0)  # UTC
    assert _messages(data, "set") == []
    (file_id,) = _messages(data, "file_id")
    assert file_id["type"] == "activity"
    (activity,) = _messages(data, "activity")
    assert activity["num_sessions"] == 1


def test_sets_carry_exercise_reps_weight_and_rest():
    sets = parse_sets([
        {"category": "squat", "exercise_name": "barbell_back_squat", "reps": 5,
         "weight_lb": 225, "duration_seconds": 40, "rest_seconds": 120},
        {"category": "BENCH_PRESS", "reps": 8, "weight_kg": 60},
    ])
    data = build_strength_fit(START, 1800, sets)
    rows = _messages(data, "set")
    assert [r["set_type"] for r in rows] == ["active", "rest", "active"]
    squat, rest, bench = rows
    assert squat["category"] == "squat"
    assert squat["repetitions"] == 5
    assert squat["weight"] == pytest.approx(102.06, abs=0.07)
    assert squat["duration"] == 40
    assert rest["duration"] == 120
    assert bench["category"] == "bench_press"
    assert bench["weight"] == 60
    assert [r["message_index"] for r in rows] == [0, 1, 2]


def test_unknown_exercise_keys_do_not_block_the_file():
    assert exercise_ids("NOT_A_CATEGORY", None) == (UNKNOWN_EXERCISE, UNKNOWN_EXERCISE)
    cat, sub = exercise_ids("SQUAT", "NOT_AN_EXERCISE")
    assert cat == 28 and sub == UNKNOWN_EXERCISE
    data = build_strength_fit(START, 600, parse_sets([{"category": "made_up", "reps": 3}]))
    (row,) = _messages(data, "set")
    assert row["repetitions"] == 3


@pytest.mark.parametrize("bad", [
    {"reps": 5},
    {"category": "SQUAT", "weight_kg": 1, "weight_lb": 2},
    {"category": "SQUAT", "reps": -1},
    {"category": "SQUAT", "reps": 2.5},
    {"category": "SQUAT", "rest_seconds": -5},
])
def test_bad_sets_are_refused(bad):
    with pytest.raises(ValueError):
        parse_sets([bad])


def test_start_needs_a_time_zone_and_duration_is_bounded():
    with pytest.raises(ValueError):
        build_strength_fit(START.replace(tzinfo=None), 600)
    with pytest.raises(ValueError):
        build_strength_fit(START, 0)
