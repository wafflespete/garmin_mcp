"""
Integration tests for the WaffleSweat lifting tools.

The WaffleSweat HTTP API is faked in-process (requests.request is patched), so
no server or network is used.
"""
import json

import pytest
import requests
from mcp.server.fastmcp import FastMCP

from garmin_mcp import wafflesweat

BASE = "http://ws.test:8787"


def _defs():
    return [
        {"id": "bench-press", "name": "Bench Press", "muscle": "chest", "secondary": [], "equipment": "barbell",
         "kind": "weight", "perSide": False, "custom": False},
        {"id": "incline-bench-press", "name": "Incline Bench Press", "muscle": "chest", "secondary": [],
         "equipment": "barbell", "kind": "weight", "perSide": False, "custom": False},
        {"id": "pull-up", "name": "Pull-Up", "muscle": "back", "secondary": [], "equipment": "bodyweight",
         "kind": "bodyweight", "perSide": False, "custom": False},
        {"id": "plank", "name": "Plank", "muscle": "abs", "secondary": [], "equipment": "bodyweight",
         "kind": "time", "perSide": False, "custom": False},
        {"id": "custom-one-arm-landmine-press", "name": "One-Arm Landmine Press", "muscle": "shoulders",
         "secondary": [], "equipment": "barbell", "kind": "weight", "perSide": False, "custom": True},
    ]


def _st(w, r, kind="working", done=True, **kw):
    return {"id": None, "kind": kind, "weightLb": w, "reps": r, "timeSec": kw.get("t"), "done": done,
            "flag": kw.get("flag"), "rpe": kw.get("rpe"), "rir": None, "comment": None, "target": None}


def _sessions():
    return [
        {"id": "s3", "date": "2026-12-17", "name": "Upper B", "startedAt": "2026-12-17T17:00:00-06:00",
         "endedAt": "2026-12-17T18:00:00-06:00", "durationMin": 61.2, "source": "wafflesweat", "comment": None,
         "exercises": [
             {"id": "s3-e1", "exerciseId": "bench-press", "name": "Bench Press",
              "sets": [_st(45, 10, "warmup"), _st(155, 5), _st(155, 5), _st(155, 4, flag="fail"),
                       _st(135, 8, "drop"), _st(155, 5, done=False)]},
             {"id": "s3-e2", "exerciseId": "pull-up", "name": "Pull-Up",
              "sets": [_st(None, 10), _st(25, 6), _st(-30, 8)]},
         ]},
        {"id": "sl-2026-12-10-upper-a", "date": "2026-12-10", "name": "Upper A", "startedAt": "2026-12-10T00:00:00-06:00",
         "endedAt": None, "durationMin": 50, "source": "strengthlog", "comment": "form 7/10",
         "exercises": [
             {"id": "e1", "exerciseId": "bench-press", "name": "Bench Press",
              "sets": [_st(135, 10), _st(150, 6, rpe=8), _st(150, 6)]},
             {"id": "e2", "exerciseId": "plank", "name": "Plank", "sets": [_st(None, None, t=60)]},
         ]},
        {"id": "sl-2025-01-02-push", "date": "2025-01-02", "name": "Push", "startedAt": "2025-01-02T00:00:00-06:00",
         "endedAt": None, "durationMin": None, "source": "strengthlog", "comment": None,
         "exercises": [
             {"id": "e1", "exerciseId": "bench-press", "name": "Bench Press", "sets": [_st(185, 1), _st(95, 20)]},
         ]},
    ]


def _plans():
    return [
        {"id": "11111111-2222-3333-4444-555555555555", "date": "2026-12-19", "name": "Duet · Upper C",
         "comment": None, "source": "wafflesweat", "status": "planned", "sessionId": None,
         "exercises": [{"id": "p-e1", "exerciseId": "bench-press", "name": "Bench Press", "note": "8 to 10 reps",
                        "restSec": 150, "supersetGroup": None,
                        "sets": [{"id": "x", "kind": "working", "weightLb": 135, "reps": 8, "timeSec": None,
                                  "done": False, "target": {"weightLb": 135, "reps": 8, "repsMax": 10,
                                                            "timeSec": None}}] * 3}]},
        {"id": "sp123", "date": "2026-12-20", "name": "Lower A", "comment": None, "source": "strengthlog",
         "status": "planned", "sessionId": None, "exercises": []},
        {"id": "old-plan", "date": "2026-12-01", "name": "Duet · Old", "comment": None, "source": "wafflesweat",
         "status": "missed", "sessionId": None, "exercises": []},
    ]


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = self.content.decode()
        self.reason = "Bad" if status >= 400 else "OK"

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakeWaffleSweat:
    """A tiny in-memory /api/lifts server."""

    def __init__(self):
        self.data = {"today": "2026-12-19", "settings": {}, "exercises": _defs(), "sessions": _sessions(),
                     "templates": [], "plans": _plans()}
        self.calls = []
        self.fail = None  # (method, status, error) or an exception instance

    def __call__(self, method, url, json=None, headers=None, timeout=None):
        assert url.startswith(BASE)
        assert timeout == 15
        path = url[len(BASE):]
        self.calls.append((method, path, json, headers))
        if isinstance(self.fail, Exception):
            raise self.fail
        if self.fail and self.fail[0] in (method, "*"):
            return FakeResponse(self.fail[1], {"error": self.fail[2]})
        if method == "GET" and path == "/api/lifts":
            return FakeResponse(200, self.data)
        if method == "PUT" and path.startswith("/api/lifts/plans/"):
            pid = path.rsplit("/", 1)[1]
            plan = {**json, "status": "planned", "sessionId": None}
            self.data["plans"] = [p for p in self.data["plans"] if p["id"] != pid] + [plan]
            return FakeResponse(200, {"ok": True, "plan": plan})
        if method == "DELETE" and path.startswith("/api/lifts/plans/"):
            pid = path.rsplit("/", 1)[1]
            self.data["plans"] = [p for p in self.data["plans"] if p["id"] != pid]
            return FakeResponse(200, {"ok": True})
        if method == "PUT" and path.startswith("/api/lifts/exercises/"):
            self.data["exercises"].append({**json, "custom": True})
            return FakeResponse(200, {"ok": True, "exercise": json})
        return FakeResponse(404, {"error": "not found"})

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def server(monkeypatch):
    fake = FakeWaffleSweat()
    monkeypatch.setattr(wafflesweat.requests, "request", fake)
    return fake


@pytest.fixture
def app(server, monkeypatch):
    monkeypatch.setenv("WAFFLESWEAT_URL", BASE + "/")
    monkeypatch.setenv("WAFFLESWEAT_TOKEN", "secret")
    monkeypatch.delenv("WAFFLESWEAT_TOKEN_FILE", raising=False)
    return wafflesweat.register_if_configured(FastMCP("Test WaffleSweat"))


async def _call(app, name, args=None):
    result = await app.call_tool(name, args or {})
    return result[0][0].text


async def _json(app, name, args=None):
    text = await _call(app, name, args)
    try:
        return json.loads(text)
    except ValueError:
        pytest.fail(f"not JSON: {text}")


def _plan_args(**over):
    args = {
        "date": "2026-12-22",
        "name": "Upper A",
        "exercises": [
            {"exercise": "bench press", "note": "8 to 10 reps", "rest_sec": 150,
             "sets": [{"weight_lb": 95, "reps": 8, "kind": "warmup"},
                      {"weight_lb": 145, "reps": 8, "reps_max": 10, "count": 3}]},
            {"exercise": "PULL-UP", "superset_group": 1, "sets": [{"reps": 8, "count": 2}]},
        ],
    }
    args.update(over)
    return args


# --- registration -------------------------------------------------------------

def test_not_registered_without_url(monkeypatch):
    monkeypatch.delenv("WAFFLESWEAT_URL", raising=False)
    app = FastMCP("No WaffleSweat")
    assert wafflesweat.register_if_configured(app) is app
    import asyncio
    assert asyncio.run(app.list_tools()) == []


def test_blank_url_counts_as_unset(monkeypatch):
    monkeypatch.setenv("WAFFLESWEAT_URL", "   ")
    assert wafflesweat.is_configured() is False


@pytest.mark.asyncio
async def test_registers_all_tools(app):
    names = {t.name for t in await app.list_tools()}
    assert names == {"get_lift_plans", "plan_lift_workout", "move_lift_plan", "delete_lift_plan",
                     "get_lift_sessions", "get_lift_exercise_history", "get_lift_records", "list_lift_exercises"}


# --- get_lift_plans -------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_lift_plans_defaults_to_today_onward(app, server):
    out = await _json(app, "get_lift_plans")
    assert [p["id"] for p in out["plans"]] == ["11111111-2222-3333-4444-555555555555", "sp123"]
    first = out["plans"][0]
    assert first["exercises"][0]["sets"] == ["135×8-10 x3"]
    assert first["exercises"][0]["rest_sec"] == 150
    assert out["plans"][1]["read_only"] is True
    # bearer token sent
    assert server.calls[0][3]["Authorization"] == "Bearer secret"


@pytest.mark.asyncio
async def test_get_lift_plans_date_range_and_cache(app, server):
    out = await _json(app, "get_lift_plans", {"start_date": "2026-11-01", "end_date": "2026-12-19"})
    assert [p["id"] for p in out["plans"]] == ["old-plan", "11111111-2222-3333-4444-555555555555"]
    await _call(app, "get_lift_plans")
    assert len([c for c in server.calls if c[0] == "GET"]) == 1  # cached


@pytest.mark.asyncio
async def test_get_lift_plans_errors(app, server):
    assert "YYYY-MM-DD" in await _call(app, "get_lift_plans", {"start_date": "12/19"})
    server.fail = ("GET", 401, "missing or invalid bearer token")
    text = await _call(app, "get_lift_plans")
    assert text.startswith("Error: WaffleSweat returned HTTP 401")
    assert "WAFFLESWEAT_TOKEN" in text


@pytest.mark.asyncio
async def test_unreachable_server(app, server):
    server.fail = requests.exceptions.ConnectionError("refused")
    text = await _call(app, "get_lift_plans")
    assert "Could not reach WaffleSweat" in text


# --- plan_lift_workout ------------------------------------------------------------

@pytest.mark.asyncio
async def test_plan_lift_workout_creates_plan_with_expanded_sets(app, server):
    out = await _json(app, "plan_lift_workout", _plan_args(comment="Easy week"))
    assert out["saved"] is True and out["action"] == "created"
    method, path, body, _ = server.writes()[0]
    assert method == "PUT"
    pid = path.rsplit("/", 1)[1]
    assert len(pid) == 36 and body["id"] == pid  # bare uuid
    assert body["name"] == "Duet · Upper A"
    assert body["date"] == "2026-12-22" and body["comment"] == "Easy week"
    bench, pull = body["exercises"]
    assert bench["exerciseId"] == "bench-press" and bench["name"] == "Bench Press"
    assert bench["restSec"] == 150 and bench["note"] == "8 to 10 reps"
    assert len(bench["sets"]) == 4
    assert bench["sets"][0]["kind"] == "warmup"
    working = bench["sets"][1]
    assert working == {"kind": "working", "weightLb": 145, "reps": 8, "timeSec": None, "done": False,
                       "target": {"weightLb": 145, "reps": 8, "repsMax": 10, "timeSec": None}}
    assert pull["exerciseId"] == "pull-up" and pull["supersetGroup"] == 1 and len(pull["sets"]) == 2
    assert pull["sets"][0]["weightLb"] is None
    assert out["plan"]["exercises"][0]["sets"] == ["warm-up 95×8", "145×8-10 x3"]
    assert out["plan"]["exercises"][1]["sets"] == ["bw×8 x2"]


@pytest.mark.asyncio
async def test_plan_lift_workout_resolves_ids_and_keeps_duet_name(app, server):
    args = _plan_args(name="Duet · Upper C", plan_id="11111111-2222-3333-4444-555555555555",
                      exercises=[{"exercise": "incline-bench-press", "sets": [{"weight_lb": 115, "reps": 10}]},
                                 {"exercise": "plank", "sets": [{"time_sec": 45, "count": 3}]}])
    out = await _json(app, "plan_lift_workout", args)
    assert out["action"] == "replaced" and out["moved_from"] == "2026-12-19"
    body = server.writes()[0][2]
    assert body["name"] == "Duet · Upper C"
    assert server.writes()[0][1] == "/api/lifts/plans/11111111-2222-3333-4444-555555555555"
    assert [e["exerciseId"] for e in body["exercises"]] == ["incline-bench-press", "plank"]
    assert out["plan"]["exercises"][1]["sets"] == ["0:45 x3"]


@pytest.mark.asyncio
async def test_plan_lift_workout_accepts_calendar_item_id(app, server):
    out = await _json(app, "plan_lift_workout",
                      _plan_args(plan_id="wp11111111-2222-3333-4444-555555555555"))
    assert out["action"] == "replaced"
    assert server.writes()[0][1] == "/api/lifts/plans/11111111-2222-3333-4444-555555555555"


@pytest.mark.asyncio
async def test_plan_lift_workout_unknown_exercise_lists_close_matches(app, server):
    args = _plan_args(exercises=[{"exercise": "Bench Pres", "sets": [{"weight_lb": 135, "reps": 5}]},
                                 {"exercise": "Zercher Squat", "sets": [{"weight_lb": 135, "reps": 5}]}])
    text = await _call(app, "plan_lift_workout", args)
    assert text.startswith("Error: nothing was saved.")
    assert "Bench Press (bench-press)" in text
    assert "Zercher Squat" in text and "create_custom=true" in text
    assert server.writes() == []


@pytest.mark.asyncio
async def test_plan_lift_workout_create_custom(app, server):
    args = _plan_args(create_custom=True,
                      exercises=[{"exercise": "Zercher Squat", "muscle": "quads",
                                  "sets": [{"weight_lb": 135, "reps": 5, "count": 3}]},
                                 {"exercise": "one arm landmine press", "sets": [{"weight_lb": 45, "reps": 10}]}])
    out = await _json(app, "plan_lift_workout", args)
    writes = server.writes()
    assert writes[0][0:2] == ("PUT", "/api/lifts/exercises/custom-zercher-squat")
    assert writes[0][2]["muscle"] == "quads" and writes[0][2]["kind"] == "weight"
    assert writes[1][1].startswith("/api/lifts/plans/")
    assert [e["exerciseId"] for e in writes[1][2]["exercises"]] == ["custom-zercher-squat",
                                                                     "custom-one-arm-landmine-press"]
    assert out["custom_exercises_created"] == ["Zercher Squat"]


@pytest.mark.asyncio
async def test_plan_lift_workout_refuses_strengthlog_id(app, server):
    text = await _call(app, "plan_lift_workout", _plan_args(plan_id="sp123"))
    assert "StrengthLog plan" in text and "read-only" in text
    assert server.writes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("over, needle", [
    ({"date": "2026-02-30"}, "not a real date"),
    ({"date": "tomorrow"}, "YYYY-MM-DD"),
    ({"name": "  "}, "name is required"),
    ({"exercises": []}, "non-empty list"),
    ({"exercises": [{"exercise": "Bench Press", "sets": [{"weight_lb": 135}]}]}, "needs reps or time_sec"),
    ({"exercises": [{"exercise": "Bench Press", "sets": [{"reps": 10, "reps_max": 8}]}]}, "below reps"),
    ({"exercises": [{"exercise": "Bench Press", "sets": [{"reps": 5, "kind": "amrap"}]}]}, "kind must be"),
    ({"exercises": [{"exercise": "Bench Press", "sets": [{"reps": 5, "count": 0}]}]}, "count must be"),
    ({"exercises": [{"exercise": "Bench Press", "sets": [{"reps": 5, "weight": 100}]}]}, "unknown key"),
])
async def test_plan_lift_workout_validation(app, server, over, needle):
    text = await _call(app, "plan_lift_workout", _plan_args(**over))
    assert text.startswith("Error") and needle in text
    assert server.writes() == []


@pytest.mark.asyncio
async def test_plan_lift_workout_server_rejects(app, server):
    server.fail = ("PUT", 400, "exercises[0].name is required")
    text = await _call(app, "plan_lift_workout", _plan_args())
    assert text == "Error: WaffleSweat returned HTTP 400: exercises[0].name is required"


@pytest.mark.asyncio
async def test_write_timeout_explains_retry(app, server, monkeypatch):
    await _call(app, "get_lift_plans")  # warm the cache so only the PUT times out

    def flaky(method, url, **kw):
        if method == "PUT":
            raise requests.exceptions.ReadTimeout("slow")
        return FakeWaffleSweat.__call__(server, method, url, **kw)

    monkeypatch.setattr(wafflesweat.requests, "request", flaky)
    text = await _call(app, "plan_lift_workout", _plan_args())
    assert "did not answer within 15 s" in text and "plan_id" in text


@pytest.mark.asyncio
async def test_writes_invalidate_cache(app, server):
    await _call(app, "get_lift_plans")
    await _call(app, "plan_lift_workout", _plan_args())
    out = await _json(app, "get_lift_plans")
    assert any(p["name"] == "Duet · Upper A" for p in out["plans"])


# --- move / delete ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_move_lift_plan(app, server):
    out = await _json(app, "move_lift_plan",
                      {"plan_id": "11111111-2222-3333-4444-555555555555", "date": "2026-12-21"})
    assert out == {"moved": True, "id": "11111111-2222-3333-4444-555555555555", "name": "Duet · Upper C",
                   "from": "2026-12-19", "to": "2026-12-21", "status": "planned"}
    body = server.writes()[0][2]
    assert body["date"] == "2026-12-21" and body["exercises"][0]["exerciseId"] == "bench-press"
    assert "status" not in body


@pytest.mark.asyncio
async def test_move_lift_plan_errors(app, server):
    assert "read-only" in await _call(app, "move_lift_plan", {"plan_id": "sp123", "date": "2026-12-21"})
    assert "no native lift plan" in await _call(app, "move_lift_plan", {"plan_id": "nope", "date": "2026-12-21"})
    assert "YYYY-MM-DD" in await _call(app, "move_lift_plan", {"plan_id": "old-plan", "date": "21 Dec"})
    assert server.writes() == []


@pytest.mark.asyncio
async def test_delete_lift_plan(app, server):
    out = await _json(app, "delete_lift_plan", {"plan_id": "old-plan"})
    assert out == {"deleted": True, "id": "old-plan", "name": "Duet · Old", "date": "2026-12-01"}
    assert server.writes()[0][:2] == ("DELETE", "/api/lifts/plans/old-plan")


@pytest.mark.asyncio
async def test_delete_lift_plan_refuses_strengthlog_and_unknown(app, server):
    text = await _call(app, "delete_lift_plan", {"plan_id": "sp123"})
    assert "StrengthLog plan" in text
    assert "no native lift plan" in await _call(app, "delete_lift_plan", {"plan_id": "missing"})
    assert server.writes() == []


@pytest.mark.asyncio
async def test_delete_lift_plan_server_error(app, server):
    server.fail = ("DELETE", 500, "internal error")
    text = await _call(app, "delete_lift_plan", {"plan_id": "old-plan"})
    assert text == "Error: WaffleSweat returned HTTP 500: internal error"


# --- sessions, history, records ------------------------------------------------------

@pytest.mark.asyncio
async def test_get_lift_sessions_defaults_to_last_30_days(app, server):
    out = await _json(app, "get_lift_sessions")
    assert [s["id"] for s in out["sessions"]] == ["s3", "sl-2026-12-10-upper-a"]
    upper = out["sessions"][0]
    assert upper["duration_min"] == 61
    bench = upper["exercises"][0]
    assert bench["sets"] == "155×5, 155×5, 155×4 f, drop 135×8"  # undone set dropped
    assert bench["warmup"] == "45×10"
    assert upper["exercises"][1]["sets"] == "bw×10, bw+25×6, bw-30×8"
    sl = out["sessions"][1]
    assert sl["source"] == "strengthlog import"
    assert sl["exercises"][0]["sets"] == "135×10, 150×6 @8, 150×6"
    assert sl["exercises"][1]["sets"] == "1:00"


@pytest.mark.asyncio
async def test_get_lift_sessions_exercise_filter_all_time(app, server):
    out = await _json(app, "get_lift_sessions", {"exercise": "bench", "limit": 2})
    assert [s["date"] for s in out["sessions"]] == ["2026-12-17", "2026-12-10"]
    assert all(len(s["exercises"]) == 1 for s in out["sessions"])
    assert "1 older session" in out["more"]


@pytest.mark.asyncio
async def test_get_lift_sessions_error(app, server):
    assert "not a real date" in await _call(app, "get_lift_sessions", {"end_date": "2026-13-01"})
    server.fail = ("GET", 503, "busy")
    assert "HTTP 503" in await _call(app, "get_lift_sessions")


@pytest.mark.asyncio
async def test_get_lift_exercise_history(app, server):
    out = await _json(app, "get_lift_exercise_history", {"exercise": "Bench Press", "limit": 5})
    assert out["exercise"] == "Bench Press"
    first = out["sessions"][0]
    assert first["date"] == "2026-12-17"
    assert first["top_set"] == "155×5"
    assert first["e1rm_lb"] == round(155 * (1 + 5 / 30), 1)
    assert first["volume_lb"] == 155 * 5 * 2 + 155 * 4 + 135 * 8  # warm-up excluded, drop counted
    assert "45×10" not in first["sets"]
    assert out["sessions"][2]["e1rm_lb"] == 185.0  # 95×20 is beyond 12 reps


@pytest.mark.asyncio
async def test_get_lift_exercise_history_unknown_and_error(app, server):
    text = await _call(app, "get_lift_exercise_history", {"exercise": "Incline Bench Press"})
    assert text == "No logged sets of Incline Bench Press yet."
    server.fail = requests.exceptions.ConnectionError("down")
    wafflesweat.invalidate_cache()
    assert "Could not reach" in await _call(app, "get_lift_exercise_history", {"exercise": "x"})


@pytest.mark.asyncio
async def test_get_lift_records(app, server):
    out = await _json(app, "get_lift_records", {"exercise": "bench-press"})
    assert out["sessions"] == 3 and out["first_date"] == "2025-01-02" and out["last_date"] == "2026-12-17"
    assert out["best_e1rm"]["e1rm_lb"] == 185.0 and out["best_e1rm"]["date"] == "2025-01-02"
    assert out["heaviest"]["weight_lb"] == 185
    assert out["rep_maxes"]["1"].startswith("185 ")
    assert out["rep_maxes"]["5"].startswith("155 (155×5")
    assert out["rep_maxes"]["6"].startswith("150 ")
    assert out["rep_maxes"]["12"].startswith("95 (95×20")
    assert out["most_reps"]["reps"] == 20
    assert len(out["last_sessions"]) == 3


@pytest.mark.asyncio
async def test_get_lift_records_bodyweight_and_timed(app, server):
    pull = await _json(app, "get_lift_records", {"exercise": "pull up"})
    assert pull["most_reps"]["reps"] == 10
    assert pull["heaviest"]["weight_lb"] == 25  # assisted (negative) never counts
    plank = await _json(app, "get_lift_records", {"exercise": "Plank"})
    assert plank["longest_time"]["time"] == "1:00"
    assert "best_e1rm" not in plank


@pytest.mark.asyncio
async def test_get_lift_records_error(app, server):
    text = await _call(app, "get_lift_records", {"exercise": "Benchpres"})
    assert "Close matches" in text and "Bench Press" in text
    server.fail = ("GET", 401, "nope")
    wafflesweat.invalidate_cache()
    assert "HTTP 401" in await _call(app, "get_lift_records", {"exercise": "bench"})


# --- list_lift_exercises ------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_lift_exercises(app, server):
    text = await _call(app, "list_lift_exercises")
    assert text.startswith("5 exercise(s):")
    assert "bench-press — Bench Press (chest, barbell)" in text
    assert "custom-one-arm-landmine-press — One-Arm Landmine Press (shoulders, barbell) [custom]" in text
    assert "plank — Plank (abs, bodyweight) [time]" in text


@pytest.mark.asyncio
async def test_list_lift_exercises_filters(app, server):
    text = await _call(app, "list_lift_exercises", {"query": "BENCH", "muscle": "chest"})
    assert text.startswith("2 exercise(s):")
    assert "Pull-Up" not in text
    assert "No exercises match." == await _call(app, "list_lift_exercises", {"query": "zzzz"})


@pytest.mark.asyncio
async def test_list_lift_exercises_errors(app, server):
    assert "muscle must be one of" in await _call(app, "list_lift_exercises", {"muscle": "lats"})
    server.fail = ("GET", 500, "internal error")
    wafflesweat.invalidate_cache()
    assert "HTTP 500" in await _call(app, "list_lift_exercises")
