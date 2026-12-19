"""
WaffleSweat lifting tools: plan strength workouts in the athlete's own app.

WaffleSweat is the athlete's self-hosted workout tracker. Its lifting API
(``/api/lifts``) replaces StrengthLog: Claude writes dated plans there and the
iPhone app shows them on Today, the calendar and the Lift tab. These tools talk
to that API over HTTP; they never touch Garmin Connect.

Registered only when ``WAFFLESWEAT_URL`` is set (for example
``http://127.0.0.1:8787``). ``WAFFLESWEAT_TOKEN`` (or ``WAFFLESWEAT_TOKEN_FILE``)
is the server's bearer token, when it has one.

Units: every weight is in lb, every date is the athlete's local YYYY-MM-DD.
"""
import difflib
import json
import os
import re
import threading
import time
import uuid
from datetime import date as _date, timedelta
from typing import Any, Dict, List, Optional

import requests

from garmin_mcp import token_utils

TIMEOUT_SEC = 15
CACHE_TTL_SEC = 30
PLAN_PREFIX = "Duet · "

_base_url: Optional[str] = None
_token: Optional[str] = None
_cache: Dict[str, Any] = {"at": 0.0, "data": None}
_cache_lock = threading.Lock()

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SET_KINDS = ("working", "warmup", "drop")
_MUSCLES = ("chest", "back", "shoulders", "biceps", "triceps", "forearms", "quads", "hamstrings",
            "glutes", "calves", "abs", "full body", "cardio", "other")
_EQUIPMENT = ("barbell", "dumbbell", "machine", "cable", "bodyweight", "kettlebell", "band", "other")


class WaffleSweatError(Exception):
    """A failed WaffleSweat call, with a message fit to show the model."""


# --- configuration -----------------------------------------------------------

def is_configured() -> bool:
    return bool((os.getenv("WAFFLESWEAT_URL") or "").strip())


def configure(client=None, url: Optional[str] = None, token: Optional[str] = None):
    """Read WAFFLESWEAT_URL / WAFFLESWEAT_TOKEN. ``client`` (Garmin) is unused.

    Accepts the Garmin client positionally so the module fits the same
    configure/register_tools pattern as the others.
    """
    global _base_url, _token
    _base_url = (url if url is not None else os.getenv("WAFFLESWEAT_URL") or "").strip().rstrip("/") or None
    _token = token if token is not None else token_utils.read_secret_env("WAFFLESWEAT_TOKEN")
    _token = (_token or "").strip() or None
    invalidate_cache()


def register_if_configured(app):
    """Configure and register the tools only when WAFFLESWEAT_URL is set."""
    if not is_configured():
        return app
    configure()
    return register_tools(app)


def invalidate_cache():
    with _cache_lock:
        _cache["at"] = 0.0
        _cache["data"] = None


# --- HTTP ----------------------------------------------------------------------

def _request(method: str, path: str, body: Any = None) -> Any:
    if not _base_url:
        raise WaffleSweatError("WAFFLESWEAT_URL is not set on the MCP server.")
    headers = {"Accept": "application/json"}
    if _token:
        headers["Authorization"] = f"Bearer {_token}"
    url = _base_url + path
    try:
        resp = requests.request(method, url, json=body, headers=headers, timeout=TIMEOUT_SEC)
    except requests.exceptions.Timeout:
        hint = ""
        if method != "GET":
            hint = (" The change may or may not have been saved: check get_lift_plans before"
                    " retrying (saving a plan with the same plan_id is safe to repeat).")
        raise WaffleSweatError(f"WaffleSweat did not answer within {TIMEOUT_SEC} s.{hint}")
    except requests.exceptions.RequestException as exc:
        raise WaffleSweatError(f"Could not reach WaffleSweat at {_base_url}: {exc}")
    if resp.status_code >= 400:
        message = ""
        try:
            data = resp.json()
            if isinstance(data, dict):
                message = str(data.get("error") or "")
        except ValueError:
            message = (resp.text or "").strip()[:300]
        if resp.status_code == 401:
            message = (message or "unauthorized") + " (check WAFFLESWEAT_TOKEN)"
        raise WaffleSweatError(f"WaffleSweat returned HTTP {resp.status_code}: {message or resp.reason}")
    if not resp.content:
        return {}
    try:
        return resp.json()
    except ValueError:
        raise WaffleSweatError("WaffleSweat answered with something that is not JSON.")


def _lifts(force: bool = False) -> Dict[str, Any]:
    """GET /api/lifts, cached for CACHE_TTL_SEC within this process."""
    with _cache_lock:
        if not force and _cache["data"] is not None and time.monotonic() - _cache["at"] < CACHE_TTL_SEC:
            return _cache["data"]
    data = _request("GET", "/api/lifts")
    if not isinstance(data, dict):
        raise WaffleSweatError("WaffleSweat returned an unexpected /api/lifts response.")
    with _cache_lock:
        _cache["data"] = data
        _cache["at"] = time.monotonic()
    return data


def _write(method: str, path: str, body: Any = None) -> Any:
    try:
        return _request(method, path, body)
    finally:
        invalidate_cache()


# --- helpers -------------------------------------------------------------------

def _check_date(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise WaffleSweatError(f"{field} must be YYYY-MM-DD, got {value!r}.")
    value = value.strip()
    try:
        _date.fromisoformat(value)
    except ValueError:
        raise WaffleSweatError(f"{field} {value!r} is not a real date.")
    return value


def _opt_date(value: Optional[str], field: str) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _check_date(value, field)


def _key(name: Any) -> str:
    """Case-, space- and punctuation-insensitive key, like the backend's."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"['’]", "", str(name or "").lower()))


def _slug(name: str) -> str:
    s = re.sub(r"['’]", "", name.lower())
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def _num(n: Any) -> str:
    if n is None:
        return ""
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    if isinstance(n, float):
        return f"{n:.2f}".rstrip("0").rstrip(".")
    return str(n)


def _fmt_time(sec: Any) -> str:
    sec = int(sec or 0)
    h, rest = divmod(sec, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _defs_by_id(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {d.get("id"): d for d in data.get("exercises") or [] if isinstance(d, dict)}


def _load_text(weight: Any, def_kind: str) -> str:
    body = def_kind in ("bodyweight", "assisted")
    if weight is None or weight == 0:
        return "bw" if body else "0"
    if weight < 0:
        return f"bw-{_num(-weight)}"
    return f"bw+{_num(weight)}" if body else _num(weight)


def _set_text(st: Dict[str, Any], def_kind: str) -> str:
    """One logged set: "135×8", "bw×12", "bw+20×8", "1:30", with drop / f / @rpe marks."""
    if st.get("timeSec") is not None and st.get("reps") is None:
        text = _fmt_time(st.get("timeSec"))
        if st.get("weightLb"):
            text = f"{_load_text(st.get('weightLb'), def_kind)} for {text}"
    else:
        text = f"{_load_text(st.get('weightLb'), def_kind)}×{st.get('reps') or 0}"
    if st.get("kind") == "drop":
        text = "drop " + text
    if st.get("flag") == "fail":
        text += " f"
    elif st.get("flag") == "max":
        text += " max"
    if st.get("rpe") is not None:
        text += f" @{_num(st['rpe'])}"
    if st.get("rir") is not None:
        text += f" RiR{_num(st['rir'])}"
    return text


def _target_text(st: Dict[str, Any], def_kind: str) -> str:
    """One planned set from its target: "135×8-10", "bw×12", "0:45"."""
    t = st.get("target") or {}
    weight = t.get("weightLb", st.get("weightLb"))
    reps = t.get("reps", st.get("reps"))
    reps_max = t.get("repsMax")
    time_sec = t.get("timeSec", st.get("timeSec"))
    if time_sec is not None and reps is None:
        text = _fmt_time(time_sec)
        if weight:
            text = f"{_load_text(weight, def_kind)} for {text}"
    else:
        reps_txt = "?" if reps is None else str(reps)
        if reps_max is not None and reps is not None and reps_max != reps:
            reps_txt = f"{reps}-{reps_max}"
        text = f"{_load_text(weight, def_kind)}×{reps_txt}"
    kind = st.get("kind") or "working"
    if kind == "warmup":
        text = "warm-up " + text
    elif kind == "drop":
        text = "drop " + text
    return text


def _grouped(texts: List[str]) -> List[str]:
    out: List[List[Any]] = []
    for t in texts:
        if out and out[-1][0] == t:
            out[-1][1] += 1
        else:
            out.append([t, 1])
    return [t if n == 1 else f"{t} x{n}" for t, n in out]


def _plan_summary(plan: Dict[str, Any], defs: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    exercises = []
    for ex in plan.get("exercises") or []:
        kind = (defs.get(ex.get("exerciseId")) or {}).get("kind", "weight")
        row = {
            "exercise": ex.get("name"),
            "exercise_id": ex.get("exerciseId"),
            "sets": _grouped([_target_text(st, kind) for st in ex.get("sets") or []]),
        }
        if ex.get("note"):
            row["note"] = ex["note"]
        if ex.get("restSec") is not None:
            row["rest_sec"] = ex["restSec"]
        if ex.get("supersetGroup") is not None:
            row["superset_group"] = ex["supersetGroup"]
        exercises.append(row)
    out = {
        "id": plan.get("id"),
        "date": plan.get("date"),
        "name": plan.get("name"),
        "source": plan.get("source"),
        "status": plan.get("status"),
    }
    if plan.get("sessionId"):
        out["session_id"] = plan["sessionId"]
    if plan.get("comment"):
        out["comment"] = plan["comment"]
    if plan.get("source") == "strengthlog":
        out["read_only"] = True
    out["exercises"] = exercises
    return out


def _counted_sets(session: Dict[str, Any], ex: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Sets that happened: done ones (imported sets are always done)."""
    return [st for st in ex.get("sets") or [] if isinstance(st, dict) and st.get("done", True)]


def _epley(weight: float, reps: int) -> Optional[float]:
    if weight is None or weight <= 0 or not reps or reps < 1 or reps > 12:
        return None
    return float(weight) if reps == 1 else weight * (1 + reps / 30)


def _session_rows(data: Dict[str, Any]):
    for s in data.get("sessions") or []:
        if isinstance(s, dict):
            yield s


# --- exercise resolution -------------------------------------------------------

def _resolve(query: Any, defs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Match an exercise name or library id, case/space/punctuation-insensitively."""
    q = str(query or "").strip()
    if not q:
        return None
    by_id = {d.get("id"): d for d in defs}
    if q.lower() in by_id:
        return by_id[q.lower()]
    cleaned = re.sub(r"\s*\(per side\)", "", q, flags=re.I)
    k = _key(cleaned)
    if not k:
        return None
    for d in defs:
        if _key(d.get("name")) == k:
            return d
    for d in defs:
        if _key(d.get("id")) == k:
            return d
    return None


def _close_matches(query: Any, defs: List[Dict[str, Any]], n: int = 6) -> List[str]:
    q = str(query or "").strip()
    names = [d.get("name") for d in defs if d.get("name")]
    found = difflib.get_close_matches(q, names, n=n, cutoff=0.5)
    lowered = {nm.lower(): nm for nm in names}
    found += difflib.get_close_matches(q.lower(), list(lowered), n=n, cutoff=0.5)
    k = _key(q)
    words = [w for w in re.split(r"\W+", q.lower()) if len(w) > 2]
    for d in defs:
        nm = d.get("name") or ""
        if (k and len(k) > 2 and k in _key(nm)) or (words and all(w in nm.lower() for w in words)):
            found.append(nm)
    out: List[str] = []
    for nm in found:
        nm = lowered.get(nm, nm)
        label = f"{nm} ({next((d['id'] for d in defs if d.get('name') == nm), '')})"
        if label not in out:
            out.append(label)
    return out[:n]


def _exercise_matcher(query: str, data: Dict[str, Any]):
    """Predicate over a session exercise, plus a label for the exercise."""
    defs = data.get("exercises") or []
    d = _resolve(query, defs)
    if d:
        target_id, target_key = d.get("id"), _key(d.get("name"))
        return (lambda ex: ex.get("exerciseId") == target_id
                or _key(re.sub(r"\s*\(per side\)", "", str(ex.get("name") or ""), flags=re.I)) == target_key), d
    k = _key(query)
    return (lambda ex: bool(k) and k in _key(ex.get("name"))), None


# --- plan building -------------------------------------------------------------

def _int_field(spec: Dict[str, Any], key: str, where: str, lo: int, hi: int) -> Optional[int]:
    v = spec.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not v.is_integer()):
        raise WaffleSweatError(f"{where}.{key} must be a whole number, got {v!r}.")
    v = int(v)
    if v < lo or v > hi:
        raise WaffleSweatError(f"{where}.{key} must be between {lo} and {hi}, got {v}.")
    return v


def _build_sets(raw_sets: Any, where: str) -> List[Dict[str, Any]]:
    if not isinstance(raw_sets, list) or not raw_sets:
        raise WaffleSweatError(f"{where}.sets must be a non-empty list of sets.")
    out: List[Dict[str, Any]] = []
    for j, spec in enumerate(raw_sets):
        w = f"{where}.sets[{j}]"
        if not isinstance(spec, dict):
            raise WaffleSweatError(f"{w} must be an object like {{\"weight_lb\": 135, \"reps\": 8, \"count\": 3}}.")
        unknown = set(spec) - {"weight_lb", "reps", "reps_max", "time_sec", "kind", "count"}
        if unknown:
            raise WaffleSweatError(f"{w} has unknown key(s): {', '.join(sorted(unknown))}.")
        weight = spec.get("weight_lb")
        if weight is not None:
            if isinstance(weight, bool) or not isinstance(weight, (int, float)) or abs(weight) > 2000:
                raise WaffleSweatError(f"{w}.weight_lb must be a number of lb (negative = assisted), got {weight!r}.")
            weight = round(float(weight) * 100) / 100
            if weight.is_integer():
                weight = int(weight)
        reps = _int_field(spec, "reps", w, 0, 1000)
        reps_max = _int_field(spec, "reps_max", w, 0, 1000)
        time_sec = _int_field(spec, "time_sec", w, 1, 86400)
        count = _int_field(spec, "count", w, 1, 50) or 1
        kind = spec.get("kind") or "working"
        if kind == "warm-up":
            kind = "warmup"
        if kind not in _SET_KINDS:
            raise WaffleSweatError(f"{w}.kind must be one of working, warmup, drop, got {kind!r}.")
        if reps is None and time_sec is None:
            raise WaffleSweatError(f"{w} needs reps or time_sec.")
        if reps_max is not None:
            if reps is None:
                raise WaffleSweatError(f"{w}.reps_max needs reps (the bottom of the range).")
            if reps_max < reps:
                raise WaffleSweatError(f"{w}.reps_max ({reps_max}) is below reps ({reps}).")
            if reps_max == reps:
                reps_max = None
        for _ in range(count):
            out.append({
                "kind": kind,
                "weightLb": weight,
                "reps": reps,
                "timeSec": time_sec,
                "done": False,
                "target": {"weightLb": weight, "reps": reps, "repsMax": reps_max, "timeSec": time_sec},
            })
    if len(out) > 200:
        raise WaffleSweatError(f"{where} has {len(out)} sets; the limit is 200.")
    return out


def _plan_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise WaffleSweatError("name is required.")
    name = re.sub(r"\s+", " ", name.strip())
    if not name.lower().startswith("duet"):
        name = PLAN_PREFIX + name
    if len(name) > 200:
        raise WaffleSweatError("name is longer than 200 characters.")
    return name


def _native_plan(plan_id: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for p in data.get("plans") or []:
        if isinstance(p, dict) and p.get("id") == plan_id and p.get("source") != "strengthlog":
            return p
    return None


def _normalise_plan_id(plan_id: Any, data: Dict[str, Any]) -> str:
    """Accept the bare id, or the calendar's "wp<id>" item id."""
    pid = str(plan_id or "").strip()
    if pid.startswith("sp"):
        raise WaffleSweatError(
            f"Plan {pid} is a StrengthLog plan and is read-only here. Plan the session natively with "
            "plan_lift_workout (no plan_id) instead, and change or remove the StrengthLog one in StrengthLog."
        )
    if not _ID_RE.match(pid):
        raise WaffleSweatError(f"plan_id {pid!r} is not a valid id (use the id get_lift_plans shows).")
    if pid.startswith("wp") and not _native_plan(pid, data) and _native_plan(pid[2:], data):
        return pid[2:]
    return pid


# --- tools -----------------------------------------------------------------------

def register_tools(app):
    """Register the WaffleSweat lifting tools."""

    @app.tool()
    async def get_lift_plans(start_date: Optional[str] = None, end_date: Optional[str] = None) -> str:
        """List planned strength workouts in WaffleSweat (native plans and StrengthLog plans)

        Each plan has its id, date, name, source ("wafflesweat" = native, editable; "strengthlog" =
        read-only), status (planned / missed / done, with session_id when done) and exercises with
        target sets like "135×8-10 x3" (weights in lb; "bw" = bodyweight). StrengthLog plans only
        cover about today-7 .. today+14.

        Args:
            start_date: First date, YYYY-MM-DD (default: today)
            end_date: Last date, YYYY-MM-DD (default: no limit)
        """
        try:
            start = _opt_date(start_date, "start_date")
            end = _opt_date(end_date, "end_date")
            data = _lifts()
            start = start or data.get("today")
            defs = _defs_by_id(data)
            plans = [p for p in data.get("plans") or [] if isinstance(p, dict)
                     and (not start or p.get("date", "") >= start) and (not end or p.get("date", "") <= end)]
            plans.sort(key=lambda p: (p.get("date", ""), p.get("name", "")))
            return json.dumps({
                "today": data.get("today"),
                "count": len(plans),
                "plans": [_plan_summary(p, defs) for p in plans],
            }, indent=2, ensure_ascii=False)
        except WaffleSweatError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error getting lift plans: {e}"

    @app.tool()
    async def plan_lift_workout(
        date: str,
        name: str,
        exercises: List[Dict[str, Any]],
        comment: Optional[str] = None,
        plan_id: Optional[str] = None,
        create_custom: bool = False,
    ) -> str:
        """Create or replace a planned strength workout in WaffleSweat (shows on the athlete's iPhone)

        Without plan_id a new plan is created; with plan_id that native plan is replaced entirely
        (safe to repeat). The name gets the "Duet · " prefix if it lacks it. Weights are lb.

        Args:
            date: Day of the workout, YYYY-MM-DD
            name: Workout name, e.g. "Duet · Upper A"
            exercises: In order. Each: {"exercise": name or library id (see list_lift_exercises),
                "note": optional guidance shown in the app ("8 to 10 reps, last set to failure"),
                "rest_sec": optional rest after each set, "superset_group": optional int shared by
                exercises done as a superset (put them next to each other),
                "sets": [{"weight_lb": 135, "reps": 8, "reps_max": 10, "time_sec": 45,
                "kind": "working"|"warmup"|"drop", "count": 3}]}. Each set needs reps or time_sec;
                omit weight_lb for bodyweight, negative = assisted, reps_max makes a range, count
                repeats the set. Only when create_custom is true, an exercise may also give "muscle"
                and "equipment" for a new custom exercise.
            comment: Optional note for the whole workout
            plan_id: Id of a native plan to replace (from get_lift_plans). StrengthLog ids ("sp...")
                are read-only.
            create_custom: Create a custom exercise for any name not in the library (default false:
                unknown names are an error listing close matches)
        """
        try:
            day = _check_date(date, "date")
            plan_name = _plan_name(name)
            if comment is not None and not isinstance(comment, str):
                raise WaffleSweatError("comment must be text.")
            if isinstance(exercises, str):
                try:
                    exercises = json.loads(exercises)
                except ValueError:
                    raise WaffleSweatError("exercises must be a list of exercise objects.")
            if not isinstance(exercises, list) or not exercises:
                raise WaffleSweatError("exercises must be a non-empty list.")
            if len(exercises) > 100:
                raise WaffleSweatError("A plan can hold at most 100 exercises.")

            data = _lifts(force=True)
            defs = [d for d in data.get("exercises") or [] if isinstance(d, dict)]

            replaced = None
            if plan_id is not None and str(plan_id).strip():
                pid = _normalise_plan_id(plan_id, data)
                replaced = _native_plan(pid, data)
            else:
                pid = str(uuid.uuid4())

            # Resolve every exercise and build every set before writing anything.
            built, unknown, to_create = [], [], {}
            for i, ex in enumerate(exercises):
                where = f"exercises[{i}]"
                if not isinstance(ex, dict):
                    raise WaffleSweatError(f"{where} must be an object with \"exercise\" and \"sets\".")
                label = ex.get("exercise") or ex.get("name")
                if not isinstance(label, str) or not label.strip():
                    raise WaffleSweatError(f"{where}.exercise (a name or library id) is required.")
                label = label.strip()
                sets = _build_sets(ex.get("sets"), where)
                rest = _int_field(ex, "rest_sec", where, 0, 3600)
                group = _int_field(ex, "superset_group", where, 0, 1000)
                note = ex.get("note")
                if note is not None and not isinstance(note, str):
                    raise WaffleSweatError(f"{where}.note must be text.")
                d = _resolve(label, defs)
                if d is None:
                    cid = f"custom-{_slug(re.sub(r'(?i)\s*\(per side\)', '', label)) or 'exercise'}"
                    d = to_create.get(cid) or next((x for x in defs if x.get("id") == cid), None)
                    if d is None:
                        if not create_custom:
                            unknown.append((label, _close_matches(label, defs)))
                            continue
                        d = _custom_def(cid, label, ex, sets)
                        to_create[cid] = d
                built.append({
                    "exerciseId": d["id"],
                    "name": d.get("name") or label,
                    "note": (note or "").strip() or None,
                    "restSec": rest,
                    "supersetGroup": group,
                    "sets": sets,
                })
            if unknown:
                lines = []
                for label, close in unknown:
                    hint = f" Close matches: {', '.join(close)}." if close else " No close matches."
                    lines.append(f"- \"{label}\" is not in the exercise library.{hint}")
                return ("Error: nothing was saved.\n" + "\n".join(lines) +
                        "\nUse a listed name or id, or call again with create_custom=true to add a custom exercise.")

            created = []
            for cid, d in to_create.items():
                _write("PUT", f"/api/lifts/exercises/{cid}", d)
                created.append(d["name"])

            body = {"id": pid, "date": day, "name": plan_name, "comment": (comment or "").strip() or None,
                    "source": "wafflesweat", "exercises": built}
            result = _write("PUT", f"/api/lifts/plans/{pid}", body)
            saved = (result or {}).get("plan") or {**body, "status": "planned"}
            defs_by_id = _defs_by_id(data)
            defs_by_id.update(to_create)
            out = {
                "saved": True,
                "action": "replaced" if replaced else "created",
                "plan": _plan_summary(saved, defs_by_id),
            }
            if replaced and replaced.get("date") != day:
                out["moved_from"] = replaced.get("date")
            if created:
                out["custom_exercises_created"] = created
            return json.dumps(out, indent=2, ensure_ascii=False)
        except WaffleSweatError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error planning lift workout: {e}"

    @app.tool()
    async def move_lift_plan(plan_id: str, date: str) -> str:
        """Move a native WaffleSweat lift plan to another date

        Args:
            plan_id: The plan's id from get_lift_plans (StrengthLog "sp..." plans are read-only)
            date: New date, YYYY-MM-DD
        """
        try:
            day = _check_date(date, "date")
            data = _lifts(force=True)
            pid = _normalise_plan_id(plan_id, data)
            plan = _native_plan(pid, data)
            if plan is None:
                return f"Error: no native lift plan with id {pid}. Use get_lift_plans to find the id."
            old = plan.get("date")
            body = {k: plan.get(k) for k in ("id", "name", "comment", "exercises")}
            body.update({"date": day, "source": "wafflesweat"})
            result = _write("PUT", f"/api/lifts/plans/{pid}", body)
            saved = (result or {}).get("plan") or {**plan, "date": day}
            return json.dumps({
                "moved": True, "id": pid, "name": saved.get("name"), "from": old, "to": saved.get("date"),
                "status": saved.get("status"),
            }, indent=2, ensure_ascii=False)
        except WaffleSweatError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error moving lift plan: {e}"

    @app.tool()
    async def delete_lift_plan(plan_id: str) -> str:
        """Delete a native WaffleSweat lift plan (no undo; logged sessions are not touched)

        Args:
            plan_id: The plan's id from get_lift_plans (StrengthLog "sp..." plans are read-only)
        """
        try:
            data = _lifts(force=True)
            pid = _normalise_plan_id(plan_id, data)
            plan = _native_plan(pid, data)
            if plan is None:
                return f"Error: no native lift plan with id {pid}. Use get_lift_plans to find the id."
            _write("DELETE", f"/api/lifts/plans/{pid}")
            return json.dumps({"deleted": True, "id": pid, "name": plan.get("name"), "date": plan.get("date")},
                              indent=2, ensure_ascii=False)
        except WaffleSweatError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error deleting lift plan: {e}"

    @app.tool()
    async def get_lift_sessions(
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        exercise: Optional[str] = None,
        limit: int = 30,
    ) -> str:
        """Logged strength sessions from WaffleSweat (native and imported StrengthLog), newest first

        Each session: date, name, duration, and per exercise its sets like "135×8, 135×8, 135×7"
        (lb; "bw" = bodyweight, "bw+20" weighted, "bw-30" assisted, "drop" = drop set, "f" =
        failure, "@8" = RPE). Warm-ups are listed separately.

        Args:
            start_date: First date, YYYY-MM-DD (default: 30 days before end_date, or all time
                when exercise is given)
            end_date: Last date, YYYY-MM-DD (default: today)
            exercise: Only sessions with this exercise (name or library id), showing just it
            limit: Most sessions to return (default 30)
        """
        try:
            start = _opt_date(start_date, "start_date")
            end = _opt_date(end_date, "end_date")
            limit = max(1, min(int(limit or 30), 400))
            data = _lifts()
            end = end or data.get("today") or _date.today().isoformat()
            if not start and not exercise:
                start = (_date.fromisoformat(end) - timedelta(days=29)).isoformat()
            defs = _defs_by_id(data)
            match = _exercise_matcher(exercise, data)[0] if exercise else None
            rows, total = [], 0
            for s in _session_rows(data):
                d = s.get("date", "")
                if (start and d < start) or d > end:
                    continue
                exs = []
                for ex in s.get("exercises") or []:
                    if match and not match(ex):
                        continue
                    kind = (defs.get(ex.get("exerciseId")) or {}).get("kind", "weight")
                    sets = _counted_sets(s, ex)
                    work = [_set_text(st, kind) for st in sets if st.get("kind") != "warmup"]
                    warm = [_set_text(st, kind) for st in sets if st.get("kind") == "warmup"]
                    if not work and not warm:
                        continue
                    row = {"exercise": ex.get("name"), "sets": ", ".join(work)}
                    if warm:
                        row["warmup"] = ", ".join(warm)
                    if ex.get("comment"):
                        row["comment"] = ex["comment"]
                    exs.append(row)
                if match and not exs:
                    continue
                total += 1
                if len(rows) >= limit:
                    continue
                row = {"id": s.get("id"), "date": d, "name": s.get("name")}
                if s.get("durationMin") is not None:
                    row["duration_min"] = round(s["durationMin"])
                if s.get("source") == "strengthlog":
                    row["source"] = "strengthlog import"
                if not s.get("endedAt") and s.get("source") != "strengthlog":
                    row["in_progress"] = True
                if s.get("comment"):
                    row["comment"] = s["comment"]
                row["exercises"] = exs
                rows.append(row)
            out = {"start_date": start, "end_date": end, "count": len(rows), "sessions": rows}
            if total > len(rows):
                out["more"] = f"{total - len(rows)} older session(s) not shown; raise limit or narrow the dates."
            if exercise:
                out["exercise"] = exercise
            return json.dumps(out, indent=2, ensure_ascii=False)
        except WaffleSweatError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error getting lift sessions: {e}"

    @app.tool()
    async def get_lift_exercise_history(exercise: str, limit: int = 10) -> str:
        """Recent sessions of one exercise: sets, top set, best estimated 1RM and volume per session

        e1RM is Epley (weight × (1 + reps/30), 1-12 reps) over working sets; warm-ups excluded.

        Args:
            exercise: Exercise name or library id
            limit: Number of most recent sessions (default 10)
        """
        try:
            limit = max(1, min(int(limit or 10), 200))
            data = _lifts()
            match, d = _exercise_matcher(exercise, data)
            if d is None:
                return _no_history(exercise, data)
            defs = _defs_by_id(data)
            rows = []
            for s in _session_rows(data):
                for ex in s.get("exercises") or []:
                    if not match(ex):
                        continue
                    kind = (defs.get(ex.get("exerciseId")) or {}).get("kind", "weight")
                    sets = [st for st in _counted_sets(s, ex) if st.get("kind") != "warmup"]
                    if not sets:
                        continue
                    working = [st for st in sets if st.get("kind") == "working"]
                    best, top = None, None
                    for st in working:
                        e = _epley(st.get("weightLb"), st.get("reps"))
                        if e is not None and (best is None or e > best):
                            best = e
                        w = st.get("weightLb")
                        if w is not None and w > 0 and (st.get("reps") or 0) >= 1:
                            if top is None or (w, st["reps"]) > (top["weightLb"], top["reps"]):
                                top = st
                    volume = sum(st["weightLb"] * st["reps"] for st in sets
                                 if (st.get("weightLb") or 0) > 0 and (st.get("reps") or 0) > 0)
                    row = {"date": s.get("date"), "session": s.get("name"),
                           "sets": ", ".join(_set_text(st, kind) for st in sets)}
                    if top:
                        row["top_set"] = _set_text(top, kind)
                    if best is not None:
                        row["e1rm_lb"] = round(best, 1)
                    if volume:
                        row["volume_lb"] = round(volume)
                    rows.append(row)
                if len(rows) >= limit:
                    break
            if not rows:
                return _no_history(exercise, data)
            return json.dumps({"exercise": d.get("name") if d else exercise, "sessions": rows[:limit]},
                              indent=2, ensure_ascii=False)
        except WaffleSweatError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error getting exercise history: {e}"

    @app.tool()
    async def get_lift_records(exercise: str) -> str:
        """All-time records for one exercise: best e1RM, heaviest set, rep maxes 1-12, last sessions

        Working sets only (warm-ups and drop sets excluded). e1RM is Epley over 1-12 reps. A rep max
        for N is the heaviest weight lifted for at least N reps. Weights in lb.

        Args:
            exercise: Exercise name or library id
        """
        try:
            data = _lifts()
            match, d = _exercise_matcher(exercise, data)
            if d is None:
                return _no_history(exercise, data)
            defs = _defs_by_id(data)
            best_e1rm = heaviest = most_reps = longest = best_volume = None
            rep_max: Dict[int, Dict[str, Any]] = {}
            sessions, last = 0, []
            first_date = last_date = None
            kind = (d or {}).get("kind", "weight")
            for s in _session_rows(data):
                hit = False
                for ex in s.get("exercises") or []:
                    if not match(ex):
                        continue
                    kind = (defs.get(ex.get("exerciseId")) or {}).get("kind", kind)
                    sets = [st for st in _counted_sets(s, ex) if st.get("kind") != "warmup"]
                    if not sets:
                        continue
                    hit = True
                    if len(last) < 3:
                        last.append({"date": s.get("date"), "sets": ", ".join(_set_text(st, kind) for st in sets)})
                    vol = sum(st["weightLb"] * st["reps"] for st in sets
                              if (st.get("weightLb") or 0) > 0 and (st.get("reps") or 0) > 0)
                    if vol and (best_volume is None or vol > best_volume["volume_lb"]):
                        best_volume = {"volume_lb": round(vol), "date": s.get("date")}
                    for st in sets:
                        if st.get("kind") != "working":
                            continue
                        w, r, t = st.get("weightLb"), st.get("reps") or 0, st.get("timeSec")
                        when = s.get("date")
                        entry = {"set": _set_text(st, kind), "date": when}
                        e = _epley(w, r)
                        if e is not None and (best_e1rm is None or e > best_e1rm["e1rm_lb"]):
                            best_e1rm = {"e1rm_lb": round(e, 1), **entry}
                        if w is not None and w > 0 and r >= 1:
                            if heaviest is None or w > heaviest["weight_lb"]:
                                heaviest = {"weight_lb": w, **entry}
                            for n in range(1, min(r, 12) + 1):
                                if n not in rep_max or w > rep_max[n]["weight_lb"]:
                                    rep_max[n] = {"weight_lb": w, **entry}
                        if r and (most_reps is None or r > most_reps["reps"]):
                            most_reps = {"reps": r, **entry}
                        if t and not st.get("reps"):
                            if longest is None or t > longest["time_sec"]:
                                longest = {"time_sec": t, **entry}
                if hit:
                    sessions += 1
                    last_date = last_date or s.get("date")
                    first_date = s.get("date")
            if not sessions:
                return _no_history(exercise, data)
            out: Dict[str, Any] = {"exercise": d.get("name") if d else exercise, "sessions": sessions,
                                   "first_date": first_date, "last_date": last_date}
            if best_e1rm:
                out["best_e1rm"] = best_e1rm
            if heaviest:
                out["heaviest"] = heaviest
            if rep_max:
                out["rep_maxes"] = {str(n): f"{_num(v['weight_lb'])} ({v['set']}, {v['date']})"
                                    for n, v in sorted(rep_max.items())}
            if most_reps:
                out["most_reps"] = most_reps
            if longest:
                out["longest_time"] = {**longest, "time": _fmt_time(longest["time_sec"])}
            if best_volume:
                out["best_session_volume"] = best_volume
            out["last_sessions"] = last
            return json.dumps(out, indent=2, ensure_ascii=False)
        except WaffleSweatError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error getting lift records: {e}"

    @app.tool()
    async def list_lift_exercises(query: Optional[str] = None, muscle: Optional[str] = None) -> str:
        """WaffleSweat's exercise library plus custom exercises, as "id — Name (muscle, equipment)"

        Use these names or ids in plan_lift_workout.

        Args:
            query: Optional text to search names for (case-insensitive, fuzzy)
            muscle: Optional primary muscle: chest, back, shoulders, biceps, triceps, forearms,
                quads, hamstrings, glutes, calves, abs, full body, cardio, other
        """
        try:
            if muscle is not None and muscle.strip() and muscle.strip().lower() not in _MUSCLES:
                return f"Error: muscle must be one of: {', '.join(_MUSCLES)}."
            data = _lifts()
            defs = [d for d in data.get("exercises") or [] if isinstance(d, dict)]
            if muscle and muscle.strip():
                m = muscle.strip().lower()
                defs = [d for d in defs if d.get("muscle") == m]
            if query and query.strip():
                k = _key(query)
                words = [w for w in re.split(r"\W+", query.lower()) if w]
                hits = [d for d in defs if k in _key(d.get("name")) or k in _key(d.get("id"))
                        or (words and all(w in (d.get("name") or "").lower() for w in words))]
                if not hits:
                    close = set(difflib.get_close_matches(query.lower(), [(d.get("name") or "").lower() for d in defs],
                                                          n=8, cutoff=0.5))
                    hits = [d for d in defs if (d.get("name") or "").lower() in close]
                defs = hits
            if not defs:
                return "No exercises match."
            lines = []
            for d in defs:
                extra = ", ".join(x for x in (d.get("muscle"), d.get("equipment")) if x)
                tags = []
                if d.get("kind") and d.get("kind") != "weight":
                    tags.append(d["kind"])
                if d.get("perSide"):
                    tags.append("per side")
                if d.get("custom"):
                    tags.append("custom")
                tag = f" [{', '.join(tags)}]" if tags else ""
                lines.append(f"{d.get('id')} — {d.get('name')} ({extra}){tag}")
            return f"{len(lines)} exercise(s):\n" + "\n".join(lines)
        except WaffleSweatError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error listing lift exercises: {e}"

    return app


def _custom_def(cid: str, label: str, ex: Dict[str, Any], sets: List[Dict[str, Any]]) -> Dict[str, Any]:
    name = re.sub(r"\s+", " ", re.sub(r"(?i)\s*\(per side\)", "", label)).strip() or label.strip()
    muscle = str(ex.get("muscle") or "other").strip().lower()
    if muscle not in _MUSCLES:
        raise WaffleSweatError(f"muscle for \"{name}\" must be one of: {', '.join(_MUSCLES)}.")
    equipment = ex.get("equipment")
    if equipment is None:
        n = name.lower()
        equipment = "other"
        for pattern, eq in ((r"dumbbell|\bdb\b", "dumbbell"), (r"barbell|\bbar\b", "barbell"),
                            (r"cable|rope", "cable"), (r"machine|smith|sled", "machine"),
                            (r"kettlebell|\bkb\b", "kettlebell"), (r"band", "band")):
            if re.search(pattern, n):
                equipment = eq
                break
    equipment = str(equipment).strip().lower()
    if equipment not in _EQUIPMENT:
        raise WaffleSweatError(f"equipment for \"{name}\" must be one of: {', '.join(_EQUIPMENT)}.")
    if all(s["reps"] is None for s in sets):
        kind = "time"
    elif all(s["weightLb"] is None for s in sets):
        kind = "bodyweight"
    elif any((s["weightLb"] or 0) < 0 for s in sets):
        kind = "assisted"
    else:
        kind = "weight"
    return {"id": cid, "name": name, "muscle": muscle, "secondary": [], "equipment": equipment,
            "kind": kind, "perSide": bool(re.search(r"\(per side\)", label, re.I))}


def _no_history(exercise: str, data: Dict[str, Any]) -> str:
    defs = [d for d in data.get("exercises") or [] if isinstance(d, dict)]
    d = _resolve(exercise, defs)
    if d:
        return f"No logged sets of {d.get('name')} yet."
    close = _close_matches(exercise, defs)
    hint = f" Close matches: {', '.join(close)}." if close else ""
    return f"No logged sessions match \"{exercise}\".{hint}"
