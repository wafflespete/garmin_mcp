"""
High-level workout builders for Garmin Connect MCP Server.

These tools construct the internal Garmin Connect JSON internally and delegate
to the existing upload_workout / schedule_workout endpoints.
"""
import json
import re
from typing import Any, Dict, List, Optional

# The garmin_client will be set by the main file
garmin_client = None


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


# =============================================================================
# JSON BUILDERS
# =============================================================================

HR_ZONE_MAP = {
    "Z1": 1,
    "Z2": 2,
    "Z3": 3,
    "Z4": 4,
    "Z5": 5,
}


def _require_minimum(minimum: int, **fields: int) -> None:
    """Reject durations/counts that cannot describe the requested workout."""
    for field, value in fields.items():
        if value < minimum:
            raise ValueError(f"{field} must be >= {minimum}")


def _zone_number(zone: str) -> int:
    """Resolve a human-friendly zone string like 'Z3' to Garmin's zoneNumber."""
    zone_upper = zone.strip().upper()
    if zone_upper in HR_ZONE_MAP:
        return HR_ZONE_MAP[zone_upper]
    # Fallback: if user passed a digit directly
    try:
        z = int(zone_upper)
        if 1 <= z <= 5:
            return z
    except ValueError:
        pass
    raise ValueError(f"Invalid hr_zone '{zone}'. Use Z1-Z5 or 1-5.")


def _hr_target(
    hr_zone: str,
    hr_min: Optional[int],
    hr_max: Optional[int],
    prefix: str = "",
) -> tuple:
    """Resolve HR target fields and a short description suffix.

    Returns (target_extra_fields, description_suffix). If hr_min/hr_max are
    both given, builds a custom bpm-range target (targetValueOne/targetValueTwo)
    instead of a named Garmin zone. A custom range and a named zone are mutually
    exclusive -- if a range is given, hr_zone is ignored. prefix names the
    caller's parameters in errors (e.g. "recovery_" for recovery_hr_min).
    """
    if hr_min is not None or hr_max is not None:
        if hr_min is None or hr_max is None:
            raise ValueError(
                f"{prefix}hr_min and {prefix}hr_max must both be provided together."
            )
        if hr_min >= hr_max:
            raise ValueError(
                f"{prefix}hr_min ({hr_min}) must be less than "
                f"{prefix}hr_max ({hr_max})."
            )
        return (
            {"targetValueOne": float(hr_min), "targetValueTwo": float(hr_max)},
            f"{hr_min}-{hr_max}bpm",
        )
    zone = _zone_number(hr_zone)
    return ({"zoneNumber": zone}, f"Z{zone}")


def _timed_phase_step(step_type_id: int, step_type_key: str, label: str, minutes: int) -> dict:
    """A no-target timed warmup or cooldown step."""
    return {
        "type": "ExecutableStepDTO",
        "stepType": {"stepTypeId": step_type_id, "stepTypeKey": step_type_key},
        "description": f"{label} {minutes} min",
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
        "endConditionValue": float(minutes * 60),
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
    }


def _number_steps(steps: List[dict], start: int = 1) -> int:
    """Assign stepOrder depth-first across steps and nested repeat groups.

    Garmin numbers a workout with one counter: a repeat group takes its own
    order and its children continue from there. Returns the next free order.
    """
    order = start
    for step in steps:
        step["stepOrder"] = order
        order += 1
        if "workoutSteps" in step:
            order = _number_steps(step["workoutSteps"], order)
    return order


def _framed_steps(warmup_min: int, main_steps: List[dict], cooldown_min: int) -> List[dict]:
    """Wrap main steps in warmup/cooldown, omitting a phase whose minutes are 0."""
    steps: List[dict] = []
    if warmup_min > 0:
        steps.append(_timed_phase_step(1, "warmup", "Warmup", warmup_min))
    steps.extend(main_steps)
    if cooldown_min > 0:
        steps.append(_timed_phase_step(2, "cooldown", "Cooldown", cooldown_min))
    _number_steps(steps)
    return steps


def _framed_description(warmup_min: int, main: str, cooldown_min: int) -> str:
    parts = []
    if warmup_min > 0:
        parts.append(f"{warmup_min}m warmup")
    parts.append(main)
    if cooldown_min > 0:
        parts.append(f"{cooldown_min}m cooldown")
    return " + ".join(parts)


def build_run_json(
    name: str,
    run_seconds: int,
    warmup_min: int,
    cooldown_min: int,
    hr_zone: str = "Z3",
    hr_min: Optional[int] = None,
    hr_max: Optional[int] = None,
) -> dict:
    """Build the Garmin Connect JSON for a continuous run workout.

    Targets a named heart-rate zone (hr_zone) by default. Pass hr_min and
    hr_max together to target an exact custom bpm range instead (e.g. a
    136-148 bpm range that doesn't line up with any single Garmin zone).
    """
    _require_minimum(1, run_seconds=run_seconds)
    _require_minimum(0, warmup_min=warmup_min, cooldown_min=cooldown_min)
    hr_target_fields, hr_desc = _hr_target(hr_zone, hr_min, hr_max)
    run_display = (
        f"{run_seconds // 60}m" if run_seconds % 60 == 0 else f"{run_seconds}s"
    )
    return {
        "workoutName": name,
        "description": _framed_description(
            warmup_min, f"{run_display} run {hr_desc}", cooldown_min
        ),
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
            "workoutSteps": _framed_steps(warmup_min, [
                {
                    "type": "ExecutableStepDTO",
                    "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                    "description": f"Run {run_seconds}s {hr_desc}",
                    "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                    "endConditionValue": float(run_seconds),
                    "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"},
                    **hr_target_fields,
                },
            ], cooldown_min),
        }],
    }


def build_run_interval_json(
    name: str,
    repeats: int,
    rep_seconds: int,
    recovery_seconds: int,
    warmup_min: int,
    cooldown_min: int,
    hr_zone: str = "Z4",
    hr_min: Optional[int] = None,
    hr_max: Optional[int] = None,
    recovery_hr_min: Optional[int] = None,
    recovery_hr_max: Optional[int] = None,
) -> dict:
    """Build the Garmin Connect JSON for a repeat-based interval run workout.

    Structure: warmup -> repeats x [work interval + jog recovery] -> cooldown.

    The work intervals target a named heart-rate zone (hr_zone) by default;
    pass hr_min and hr_max together to target an exact custom bpm range
    instead. Named zones are usually too wide for interval work -- a
    lactate-threshold session at 172-180 bpm sits inside a Z3 that may span
    158-184, so the watch would report "in range" for efforts well below and
    above the intended one.

    Recovery steps carry no target unless recovery_hr_min/max are given.
    A capped recovery alerts continuously for the first minute or two after
    a hard rep, because heart rate lags the effort -- usually noise rather
    than signal.
    """
    _require_minimum(1, repeats=repeats, rep_seconds=rep_seconds)
    _require_minimum(0, recovery_seconds=recovery_seconds, warmup_min=warmup_min, cooldown_min=cooldown_min)

    hr_target_fields, hr_desc = _hr_target(hr_zone, hr_min, hr_max)
    rec_fields = None
    if recovery_hr_min is not None or recovery_hr_max is not None:
        rec_fields, rec_desc = _hr_target(
            None, recovery_hr_min, recovery_hr_max, prefix="recovery_"
        )
        if recovery_seconds == 0:
            raise ValueError("recovery_hr_min/recovery_hr_max require recovery_seconds > 0")

    rep_display = f"{rep_seconds // 60}m" if rep_seconds % 60 == 0 else f"{rep_seconds}s"
    rec_display = (
        f"{recovery_seconds // 60}m"
        if recovery_seconds % 60 == 0
        else f"{recovery_seconds}s"
    )

    # Steps inside the repeat group. _framed_steps numbers the group and its
    # children with one depth-first counter; a mis-numbered child is the
    # usual cause of a workout that uploads cleanly but renders scrambled on
    # the watch.
    repeat_children = [
        {
            "type": "ExecutableStepDTO",
            "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
            "description": f"Rep {rep_seconds}s {hr_desc}",
            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
            "endConditionValue": float(rep_seconds),
            "targetType": {
                "workoutTargetTypeId": 4,
                "workoutTargetTypeKey": "heart.rate.zone",
            },
            **hr_target_fields,
        }
    ]

    if recovery_seconds > 0:
        recovery_step = {
            "type": "ExecutableStepDTO",
            "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
            "description": f"Jog {recovery_seconds}s",
            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
            "endConditionValue": float(recovery_seconds),
            "targetType": {
                "workoutTargetTypeId": 1,
                "workoutTargetTypeKey": "no.target",
            },
        }
        if rec_fields is not None:
            recovery_step["targetType"] = {
                "workoutTargetTypeId": 4,
                "workoutTargetTypeKey": "heart.rate.zone",
            }
            recovery_step.update(rec_fields)
            recovery_step["description"] = f"Jog {recovery_seconds}s {rec_desc}"
        repeat_children.append(recovery_step)

    interval_description = f"{repeats}x({rep_display} {hr_desc}"
    if recovery_seconds > 0:
        interval_description += f" / {rec_display} jog"
    interval_description += ")"

    return {
        "workoutName": name,
        "description": _framed_description(
            warmup_min, interval_description, cooldown_min
        ),
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSegments": [
            {
                "segmentOrder": 1,
                "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
                "workoutSteps": _framed_steps(warmup_min, [
                    {
                        "type": "RepeatGroupDTO",
                        "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                        "numberOfIterations": repeats,
                        "smartRepeat": False,
                        "endCondition": {
                            "conditionTypeId": 7,
                            "conditionTypeKey": "iterations",
                        },
                        "endConditionValue": float(repeats),
                        "workoutSteps": repeat_children,
                    },
                ], cooldown_min),
            }
        ],
    }


def build_walk_run_json(
    name: str,
    run_seconds: int,
    walk_seconds: int,
    repeats: int,
    warmup_min: int,
    cooldown_min: int,
    hr_zone: str = "Z3",
) -> dict:
    """Build the Garmin Connect JSON for a walk/run interval workout.

    Parameters match create_walk_run_workout exactly.

    stepOrder is one depth-first counter over the whole workout, the way
    Garmin Connect numbers its own workouts: with a warmup the repeat group
    takes 2, its children continue at 3 and 4, and the cooldown is 5. A
    warmup or cooldown of 0 minutes is omitted and the counter closes up.
    Restarting at 1 inside the group uploads cleanly but leaves duplicate
    step orders. The
    group also carries the explicit repeat stepType and iterations
    endCondition, as build_run_interval_json does.
    """
    _require_minimum(1, run_seconds=run_seconds, walk_seconds=walk_seconds, repeats=repeats)
    _require_minimum(0, warmup_min=warmup_min, cooldown_min=cooldown_min)
    zone = _zone_number(hr_zone)
    return {
        "workoutName": name,
        "description": _framed_description(
            warmup_min,
            f"{repeats}x({run_seconds}s run / {walk_seconds}s walk) Z{zone}",
            cooldown_min,
        ),
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
            "workoutSteps": _framed_steps(warmup_min, [
                {
                    "type": "RepeatGroupDTO",
                    "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                    "numberOfIterations": repeats,
                    "smartRepeat": False,
                    "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                    "endConditionValue": float(repeats),
                    "workoutSteps": [
                        {
                            "type": "ExecutableStepDTO",
                            "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                            "description": f"Run {run_seconds}s Z{zone}",
                            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                            "endConditionValue": float(run_seconds),
                            "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"},
                            "zoneNumber": zone,
                        },
                        {
                            "type": "ExecutableStepDTO",
                            "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
                            "description": f"Walk {walk_seconds}s Z{zone}",
                            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                            "endConditionValue": float(walk_seconds),
                            "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"},
                            "zoneNumber": zone,
                        },
                    ],
                },
            ], cooldown_min),
        }],
    }


def build_z2_walk_json(
    name: str,
    duration_min: int,
    hr_min: int,
    hr_max: int,
) -> dict:
    """Build the Garmin Connect JSON for a steady Z2 walking workout with absolute HR range."""
    _require_minimum(1, duration_min=duration_min)
    return {
        "workoutName": name,
        "description": f"Walk {duration_min} min at Z2 ({hr_min}-{hr_max} bpm)",
        "sportType": {"sportTypeId": 12, "sportTypeKey": "walking"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 12, "sportTypeKey": "walking"},
            "workoutSteps": [
                {
                    "type": "ExecutableStepDTO",
                    "stepOrder": 1,
                    "stepType": {"stepTypeId": 1, "stepTypeKey": "warmup"},
                    "description": "Warmup 5 min",
                    "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                    "endConditionValue": 300.0,
                    "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
                },
                {
                    "type": "ExecutableStepDTO",
                    "stepOrder": 2,
                    "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                    "description": f"Walk {duration_min} min Z2",
                    "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                    "endConditionValue": float(duration_min * 60),
                    "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"},
                    "zoneNumber": 2,
                },
                {
                    "type": "ExecutableStepDTO",
                    "stepOrder": 3,
                    "stepType": {"stepTypeId": 2, "stepTypeKey": "cooldown"},
                    "description": "Cooldown 5 min",
                    "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                    "endConditionValue": 300.0,
                    "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
                },
            ],
        }],
    }


def build_strength_json(
    name: str,
    exercises: List[Dict[str, Any]],
) -> dict:
    """Build the Garmin Connect JSON for a strength workout.

    Each exercise becomes a reps-based work step. When "sets" > 1 the exercise is
    emitted as a RepeatGroupDTO iterated that many times (work + rest per set), so
    Garmin shows the real set count — previously "sets" only ever reached the
    description text and every exercise displayed as 1 set. The name is preserved
    in the step "description", which is what survives the round trip. It is also
    sent as "exerciseName", but Garmin only retains that when it matches one of
    its own exercise keys (e.g. "FARMERS_CARRY"); any other value is accepted and
    then stored as an empty string.

    "category" is optional and only emitted when the caller supplies one, uppercased
    and otherwise passed through untouched. Garmin validates it against its own enum
    and rejects anything outside it, including "UNASSIGNED" and "OTHER"; omitting the
    key is accepted. Valid values come from Garmin's published catalog:
    https://connect.garmin.com/web-data/exercises/Exercises.json
    """
    steps: List[dict] = []
    step_order = 1

    for index, ex in enumerate(exercises):
        ex_name = ex.get("name", "Exercise")
        sets = int(ex.get("sets", 1))
        reps = int(ex.get("reps", 1))
        rest_seconds = int(ex.get("rest_seconds", 60))
        try:
            _require_minimum(1, sets=sets, reps=reps)
            _require_minimum(0, rest_seconds=rest_seconds)
        except ValueError as e:
            raise ValueError(f"exercise {ex_name!r}: {e}") from e

        # Work step
        step = {
            "type": "ExecutableStepDTO",
            "stepOrder": step_order,
            "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
            "description": f"{ex_name}: {sets} sets x {reps} reps",
            "endCondition": {"conditionTypeId": 10, "conditionTypeKey": "reps"},
            "endConditionValue": float(reps),
            "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
            "exerciseName": ex_name,
        }

        # Only set when the caller asked for it: Garmin rejects values outside its own
        # enum, and an absent category is accepted, so an unknown one stays absent
        # rather than being guessed into a wrong record.
        category = ex.get("category")
        if category is not None:
            if not isinstance(category, str) or not category.strip():
                raise ValueError(
                    f"category for exercise {ex_name!r} must be a non-empty string"
                )
            step["category"] = category.strip().upper()

        if sets > 1:
            # N sets = a repeat group iterated N times (work + rest per iteration).
            # The explicit stepTypeId 6 / endCondition "iterations" shape matches
            # what _sanitize_repeat_group enforces on the upload path: the Garmin
            # API silently corrupts a RepeatGroupDTO without a valid iterations
            # endCondition.
            # Children continue the workout-wide stepOrder count after the
            # group, as Garmin numbers its own workouts. Restarting at 1 in
            # every group gave each multi-set exercise the same 1/2 orders.
            group_steps = [{**step, "stepOrder": step_order + 1}]
            if rest_seconds > 0:
                group_steps.append({
                    "type": "ExecutableStepDTO",
                    "stepOrder": step_order + 2,
                    "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
                    "description": f"Rest {rest_seconds}s",
                    "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                    "endConditionValue": float(rest_seconds),
                    "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
                })
            steps.append({
                "type": "RepeatGroupDTO",
                "stepOrder": step_order,
                "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                "numberOfIterations": sets,
                "smartRepeat": False,
                "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                "endConditionValue": float(sets),
                "workoutSteps": group_steps,
            })
            step_order += 1 + len(group_steps)
            # The in-group rest after the final set already separates this exercise
            # from the next one — no extra inter-exercise rest step.
            continue

        steps.append(step)
        step_order += 1

        # Rest step (skip after last exercise). Compared by index, not by value:
        # two identical exercise dicts would otherwise make an earlier one look
        # like the last and lose its rest step.
        if rest_seconds > 0 and index != len(exercises) - 1:
            steps.append({
                "type": "ExecutableStepDTO",
                "stepOrder": step_order,
                "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
                "description": f"Rest {rest_seconds}s",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": float(rest_seconds),
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
            })
            step_order += 1

    return {
        "workoutName": name,
        "description": f"Strength: {len(exercises)} exercises",
        "sportType": {"sportTypeId": 5, "sportTypeKey": "strength_training"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 5, "sportTypeKey": "strength_training"},
            "workoutSteps": steps,
        }],
    }


# -----------------------------------------------------------------------------
# Pace / distance run builder
# -----------------------------------------------------------------------------

METERS_PER_MILE = 1609.344

# Display units for distance steps. Garmin runs the step by the meters in
# endConditionValue either way; the unit only decides how the watch and
# Connect show it.
_MILE_UNIT = {"unitId": 4, "unitKey": "mile", "factor": 160934.4}
_KILOMETER_UNIT = {"unitId": 2, "unitKey": "kilometer", "factor": 100000.0}
_METER_UNIT = {"unitId": 1, "unitKey": "meter", "factor": 100.0}

_PACE_STEP_TYPES = {
    "warmup": (1, "warmup"),
    "cooldown": (2, "cooldown"),
    "run": (3, "interval"),
    "interval": (3, "interval"),
    "recovery": (4, "recovery"),
    "rest": (5, "rest"),
}

_PACE_RE = re.compile(
    r"^\s*(\d{1,2}):([0-5]\d)\s*(?:-\s*(\d{1,2}):([0-5]\d))?\s*"
    r"(?:/\s*|per\s+)?(mi|mile|km|kilometer)?\s*$",
    re.IGNORECASE,
)
_DISTANCE_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(mi|mile|miles|km|kilometer|kilometers|m|meter|meters)\s*$",
    re.IGNORECASE,
)


def _parse_distance(text: str) -> tuple:
    """'1.5mi' -> (meters, display unit, short label)."""
    match = _DISTANCE_RE.match(str(text))
    if not match:
        raise ValueError(
            f"Invalid distance {text!r}; use a number with mi, km or m (e.g. '1.5mi', '800m')"
        )
    value = float(match.group(1))
    if value <= 0:
        raise ValueError(f"distance {text!r} must be greater than 0")
    unit = match.group(2).lower()
    label = f"{value:g}"
    if unit.startswith("mi"):
        return value * METERS_PER_MILE, _MILE_UNIT, f"{label}mi"
    if unit.startswith("k"):
        return value * 1000.0, _KILOMETER_UNIT, f"{label}km"
    return value, _METER_UNIT, f"{label}m"


def _pace_target(text: str, window_seconds: int) -> tuple:
    """Turn '7:30/mi' or '7:20-7:40/mi' into pace.zone step fields.

    Garmin stores a pace range as two speeds in meters per second and keeps
    them in the order given. Workouts that Garmin Connect partner apps (e.g.
    Runna) push put the faster speed in targetValueOne and the slower one in
    targetValueTwo, and those display correctly on the watch, so this builder
    does the same. A single pace gets a window of +/- window_seconds.
    """
    match = _PACE_RE.match(str(text))
    if not match:
        raise ValueError(
            f"Invalid pace {text!r}; use e.g. '7:30/mi', '4:40/km' or '7:20-7:40/mi'"
        )
    unit = (match.group(5) or "mi").lower()
    unit = "km" if unit.startswith("k") else "mi"
    meters = METERS_PER_MILE if unit == "mi" else 1000.0
    first = int(match.group(1)) * 60 + int(match.group(2))
    if match.group(3) is not None:
        second = int(match.group(3)) * 60 + int(match.group(4))
        fast_s, slow_s = sorted((first, second))
        label = text.strip()
    else:
        if window_seconds < 0 or window_seconds >= first:
            raise ValueError("pace_window_seconds must be >= 0 and smaller than the pace")
        fast_s, slow_s = first - window_seconds, first + window_seconds
        label = f"{first // 60}:{first % 60:02d}/{unit}"
    if fast_s <= 0:
        raise ValueError(f"pace {text!r} must be greater than 0:00")
    fields = {
        "targetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"},
        "targetValueOne": round(meters / fast_s, 7),
        "targetValueTwo": round(meters / slow_s, 7),
    }
    return fields, label


def _duration_label(seconds: int) -> str:
    if seconds % 60 == 0:
        return f"{seconds // 60}min"
    if seconds > 60:
        return f"{seconds // 60}:{seconds % 60:02d}"
    return f"{seconds}s"


def _build_pace_step(spec: Dict[str, Any], path: str, pace_window_seconds: int) -> dict:
    kind = str(spec.get("type", "run")).strip().lower()
    if kind not in _PACE_STEP_TYPES:
        raise ValueError(
            f"{path}.type {kind!r} is not one of: {', '.join(_PACE_STEP_TYPES)}"
        )
    step_type_id, step_type_key = _PACE_STEP_TYPES[kind]
    step: Dict[str, Any] = {
        "type": "ExecutableStepDTO",
        "stepType": {"stepTypeId": step_type_id, "stepTypeKey": step_type_key},
    }

    distance = spec.get("distance")
    seconds = spec.get("seconds")
    if distance is not None and seconds is not None:
        raise ValueError(f"{path} sets both distance and seconds; use one")
    if distance is not None:
        meters, unit, amount = _parse_distance(distance)
        step["endCondition"] = {"conditionTypeId": 3, "conditionTypeKey": "distance"}
        step["endConditionValue"] = round(meters, 3)
        step["preferredEndConditionUnit"] = dict(unit)
    elif seconds is not None:
        try:
            seconds = int(seconds)
        except (TypeError, ValueError):
            raise ValueError(f"{path}.seconds must be a whole number of seconds")
        _require_minimum(1, **{f"{path}.seconds": seconds})
        step["endCondition"] = {"conditionTypeId": 2, "conditionTypeKey": "time"}
        step["endConditionValue"] = float(seconds)
        amount = _duration_label(seconds)
    else:
        step["endCondition"] = {"conditionTypeId": 1, "conditionTypeKey": "lap.button"}
        step["endConditionValue"] = None
        amount = "until lap"

    pace = spec.get("pace")
    hr_min, hr_max = spec.get("hr_min"), spec.get("hr_max")
    if pace is not None and (hr_min is not None or hr_max is not None):
        raise ValueError(f"{path} sets both pace and heart rate; use one target")
    window = spec.get("pace_window_seconds", pace_window_seconds)
    if pace is not None:
        target_fields, target_label = _pace_target(pace, int(window))
        step.update(target_fields)
        target = f" at {target_label}"
    elif hr_min is not None or hr_max is not None:
        hr_fields, hr_label = _hr_target(None, hr_min, hr_max, prefix=f"{path}.")
        step["targetType"] = {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"}
        step.update(hr_fields)
        target = f" at {hr_label}"
    else:
        step["targetType"] = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
        target = ""

    default_names = {
        "warmup": "warm up", "cooldown": "cool down", "run": "run",
        "interval": "run", "recovery": "recovery jog", "rest": "rest",
    }
    description = spec.get("description")
    if description is None:
        description = f"{amount} {default_names[kind]}{target}"
    step["description"] = str(description)
    return step


def build_pace_run_json(
    name: str,
    steps: List[Dict[str, Any]],
    description: Optional[str] = None,
    pace_window_seconds: int = 15,
) -> dict:
    """Build the Garmin Connect JSON for a run described in miles/km and paces.

    Each step is a dict: type (warmup, run, cooldown, recovery, rest; default
    run), one of distance ('1.5mi', '5km', '800m') or seconds (int) or neither
    for a lap-button step, an optional target (pace like '7:30/mi' or
    '7:20-7:40/mi', or hr_min + hr_max), optional pace_window_seconds and an
    optional description. A repeat is {"repeat": N, "steps": [...]} and may
    not be nested.
    """
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list")
    built: List[dict] = []
    summary: List[str] = []
    for index, spec in enumerate(steps):
        path = f"steps[{index}]"
        if not isinstance(spec, dict):
            raise ValueError(f"{path} must be an object")
        if "repeat" in spec:
            try:
                times = int(spec["repeat"])
            except (TypeError, ValueError):
                raise ValueError(f"{path}.repeat must be a whole number")
            _require_minimum(1, **{f"{path}.repeat": times})
            children_specs = spec.get("steps")
            if not isinstance(children_specs, list) or not children_specs:
                raise ValueError(f"{path}.steps must be a non-empty list")
            children = []
            for child_index, child in enumerate(children_specs):
                child_path = f"{path}.steps[{child_index}]"
                if not isinstance(child, dict):
                    raise ValueError(f"{child_path} must be an object")
                if "repeat" in child:
                    raise ValueError(f"{child_path}: repeats cannot be nested")
                children.append(_build_pace_step(child, child_path, pace_window_seconds))
            built.append({
                "type": "RepeatGroupDTO",
                "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                "numberOfIterations": times,
                "smartRepeat": False,
                "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                "endConditionValue": float(times),
                "workoutSteps": children,
            })
            summary.append(f"{times} x ({', '.join(c['description'] for c in children)})")
        else:
            step = _build_pace_step(spec, path, pace_window_seconds)
            built.append(step)
            summary.append(step["description"])

    _number_steps(built)
    return {
        "workoutName": name,
        "description": description if description is not None else "\n".join(summary),
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
            "workoutSteps": built,
        }],
    }


# =============================================================================
# MCP TOOLS
# =============================================================================

def register_tools(app):
    """Register all high-level workout builder tools with the MCP server app"""

    @app.tool()
    async def create_swim_workout(name: str, steps: List[Dict[str, Any]], pool_length_m: float = 25,
                                  css_seconds_per_100m: Optional[float] = None) -> str:
        """Create a pool workout using typed SwimmingWorkout validation.

        steps are ExecutableStepDTO / RepeatGroupDTO objects, as in
        workout://templates/swim-pool. Orders are assigned automatically.
        CSS is an absolute seconds/100 m pace (120 = 2:00/100 m), applied
        to distance steps as pace.zone speeds; it is not a device CSS offset.
        Creates immediately when called; no confirm argument is required.
        """
        try:
            from garmin_mcp.swimming import build_swim_json
            payload = build_swim_json(name, steps, pool_length_m, css_seconds_per_100m)
            result = garmin_client.upload_workout(payload)
            return json.dumps({"status": "success", "workout_id": result.get("workoutId"),
                               "name": result.get("workoutName")})
        except Exception as e:
            return f"Error creating swim workout: {e}"

    @app.tool()
    async def create_walk_run_workout(
        name: str,
        run_seconds: int,
        walk_seconds: int,
        repeats: int,
        warmup_min: int,
        cooldown_min: int,
        hr_zone: str = "Z3",
    ) -> str:
        """Create a walk/run interval workout and upload it to Garmin Connect.

        Builds the internal Garmin JSON automatically and returns the new workout ID.

        Args:
            name: Workout name (e.g. "W3 Mié 2:2")
                Max 256 characters: Garmin SILENTLY TRUNCATES longer names.
            run_seconds: Duration of each run interval in seconds
            walk_seconds: Duration of each walk/recovery interval in seconds
            repeats: Number of run/walk repetitions
            warmup_min: Warmup duration in minutes
            cooldown_min: Cooldown duration in minutes
            hr_zone: Target heart-rate zone (Z1-Z5, default Z3)
        """
        try:
            workout_json = build_walk_run_json(
                name=name,
                run_seconds=run_seconds,
                walk_seconds=walk_seconds,
                repeats=repeats,
                warmup_min=warmup_min,
                cooldown_min=cooldown_min,
                hr_zone=hr_zone,
            )
            result = garmin_client.upload_workout(workout_json)

            if isinstance(result, dict):
                curated = {
                    "status": "success",
                    "workout_id": result.get("workoutId"),
                    "name": result.get("workoutName"),
                    "message": "Workout uploaded successfully",
                }
                curated = {k: v for k, v in curated.items() if v is not None}
                return json.dumps(curated, indent=2)
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error creating walk/run workout: {str(e)}"

    @app.tool()
    async def create_run_workout(
        name: str,
        run_seconds: int,
        warmup_min: int,
        cooldown_min: int,
        hr_zone: str = "Z3",
        hr_min: Optional[int] = None,
        hr_max: Optional[int] = None,
    ) -> str:
        """Create a continuous run workout and upload it to Garmin Connect.

        Builds a single uninterrupted run interval with warmup and cooldown walks.

        Targets a named Garmin heart-rate zone by default. Named zones (Z1-Z5)
        don't line up with every real training target -- e.g. a 136-148 bpm
        Zone 2 goal straddles Garmin's Z2 (118-137) and Z3 (138-157). Pass
        hr_min and hr_max together to target that exact bpm range instead;
        the watch will then show "in range" only for the range you actually
        want, not a whole zone that over- or under-shoots it.

        Args:
            name: Workout name (e.g. "Step 8 - 30min continuous")
                Max 256 characters: Garmin SILENTLY TRUNCATES longer names.
            run_seconds: Duration of the run in seconds
            warmup_min: Warmup walk duration in minutes
            cooldown_min: Cooldown walk duration in minutes
            hr_zone: Target heart-rate zone (Z1-Z5, default Z3). Ignored if hr_min/hr_max are given.
            hr_min: Optional custom target heart rate range, minimum bpm (must be given with hr_max)
            hr_max: Optional custom target heart rate range, maximum bpm (must be given with hr_min)
        """
        try:
            workout_json = build_run_json(
                name=name,
                run_seconds=run_seconds,
                warmup_min=warmup_min,
                cooldown_min=cooldown_min,
                hr_zone=hr_zone,
                hr_min=hr_min,
                hr_max=hr_max,
            )
            result = garmin_client.upload_workout(workout_json)

            if isinstance(result, dict):
                curated = {
                    "status": "success",
                    "workout_id": result.get("workoutId"),
                    "name": result.get("workoutName"),
                    "message": "Workout uploaded successfully",
                }
                curated = {k: v for k, v in curated.items() if v is not None}
                return json.dumps(curated, indent=2)
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error creating run workout: {str(e)}"

    @app.tool()
    async def create_run_interval_workout(
        name: str,
        repeats: int,
        rep_seconds: int,
        recovery_seconds: int,
        warmup_min: int,
        cooldown_min: int,
        hr_zone: str = "Z4",
        hr_min: Optional[int] = None,
        hr_max: Optional[int] = None,
        recovery_hr_min: Optional[int] = None,
        recovery_hr_max: Optional[int] = None,
    ) -> str:
        """Create a repeat-based interval run workout and upload it to Garmin Connect.

        Builds warmup -> repeats x [work interval + jog recovery] -> cooldown. Use this
        instead of create_run_workout whenever the session has more than one work
        interval (threshold reps, VO2 intervals, cruise intervals, strides).

        Work intervals target a named heart-rate zone by default, but named zones are
        usually far too wide for interval work: a threshold session at 172-180 bpm sits
        inside a Z3 that may span 158-184. Pass hr_min and hr_max together to target the
        exact bpm range, so the watch alerts as soon as the effort drifts off target.

        Recovery steps carry no target unless recovery_hr_min/max are given -- a capped
        recovery alerts constantly right after a hard rep, since heart rate lags effort.
        Recovery HR bounds require recovery_seconds > 0.

        Example -- 3 x 6 min at HR 172-180 with 3 min jogs, 12m warmup, 8m cooldown:
            repeats=3, rep_seconds=360, recovery_seconds=180,
            hr_min=172, hr_max=180, warmup_min=12, cooldown_min=8

        Args:
            name: Workout name (e.g. "Threshold 3x6min")
            repeats: Number of work intervals
            rep_seconds: Duration of each work interval in seconds
            recovery_seconds: Jog recovery between work intervals in seconds (0 to omit)
            warmup_min: Warmup duration in minutes
            cooldown_min: Cooldown duration in minutes
            hr_zone: Target zone for the work intervals (Z1-Z5, default Z4). Ignored if hr_min/hr_max are given.
            hr_min: Custom target HR range for the work intervals, minimum bpm (with hr_max)
            hr_max: Custom target HR range for the work intervals, maximum bpm (with hr_min)
            recovery_hr_min: Optional HR range for recovery jogs, minimum bpm (with recovery_hr_max)
            recovery_hr_max: Optional HR range for recovery jogs, maximum bpm (with recovery_hr_min)
        """
        try:
            workout_json = build_run_interval_json(
                name=name,
                repeats=repeats,
                rep_seconds=rep_seconds,
                recovery_seconds=recovery_seconds,
                warmup_min=warmup_min,
                cooldown_min=cooldown_min,
                hr_zone=hr_zone,
                hr_min=hr_min,
                hr_max=hr_max,
                recovery_hr_min=recovery_hr_min,
                recovery_hr_max=recovery_hr_max,
            )
            result = garmin_client.upload_workout(workout_json)  # noqa: F821

            if isinstance(result, dict):
                curated = {
                    "status": "success",
                    "workout_id": result.get("workoutId"),
                    "name": result.get("workoutName"),
                    "message": "Interval workout uploaded successfully",
                }
                curated = {k: v for k, v in curated.items() if v is not None}
                return json.dumps(curated, indent=2)
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error creating run interval workout: {str(e)}"

    @app.tool()
    async def create_pace_run_workout(
        name: str,
        steps: List[Dict[str, Any]],
        description: Optional[str] = None,
        pace_window_seconds: int = 15,
    ) -> str:
        """Create a run from distances, durations and paces and upload it to Garmin Connect.

        Use this for any run planned in miles/km or by pace: easy runs, tempo,
        track intervals, long runs with a fast finish, pyramids. Distances and
        paces are written the way a runner says them; the tool converts them to
        Garmin's meters and meters-per-second and shows distances on the watch in
        the unit you wrote. It only adds the workout to the library: schedule it
        with schedule_workout. For time + heart-rate sessions the simpler
        create_run_workout / create_run_interval_workout also work.

        Each step is an object with:
            type: "warmup", "run" (default), "cooldown", "recovery" (easy jog
                between reps) or "rest" (walking/standing rest)
            distance: e.g. "1.5mi", "5km", "800m"   -- or --
            seconds: duration, e.g. 90               -- or neither, for a step
                that lasts until the lap button is pressed
            pace (optional): "7:30/mi", "4:40/km", or a range "7:20-7:40/mi".
                A single pace becomes a window of +/- pace_window_seconds.
            hr_min + hr_max (optional, instead of pace): custom bpm range
            pace_window_seconds (optional): per-step override of the window
            description (optional): text shown on the watch; generated if omitted
        A step with no pace or heart rate has no target ("conversational" running).
        A repeat is {"repeat": N, "steps": [...]}; repeats can't be nested. Write
        ladders and pyramids (different distance each rep) as separate steps.

        Example -- 6 x 800m at 6:45/mi with 90 s walking rest:
            steps=[
              {"type": "warmup", "distance": "1.25mi"},
              {"repeat": 6, "steps": [
                {"distance": "800m", "pace": "6:45/mi"},
                {"type": "rest", "seconds": 90}]},
              {"type": "cooldown", "distance": "1mi"}]

        Args:
            name: Workout name. Max 256 characters: Garmin SILENTLY TRUNCATES longer names.
            steps: The steps, as described above.
            description: Workout description; defaults to one line per step.
            pace_window_seconds: Width of the target window either side of a single
                pace, in seconds per mile/km (default 15).
        """
        try:
            workout_json = build_pace_run_json(
                name=name,
                steps=steps,
                description=description,
                pace_window_seconds=pace_window_seconds,
            )
            result = garmin_client.upload_workout(workout_json)

            if isinstance(result, dict):
                curated = {
                    "status": "success",
                    "workout_id": result.get("workoutId"),
                    "name": result.get("workoutName"),
                    "description": workout_json["description"],
                    "message": "Workout uploaded successfully",
                }
                curated = {k: v for k, v in curated.items() if v is not None}
                return json.dumps(curated, indent=2)
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error creating pace run workout: {str(e)}"


    @app.tool()
    async def create_z2_walk_workout(
        name: str,
        duration_min: int,
        hr_min: int,
        hr_max: int,
    ) -> str:
        """Create a steady Z2 walking workout and upload it to Garmin Connect.

        Args:
            name: Workout name
                Max 256 characters: Garmin SILENTLY TRUNCATES longer names.
            duration_min: Main walking block duration in minutes
            hr_min: Minimum heart rate in bpm (used for description; target is Z2)
            hr_max: Maximum heart rate in bpm (used for description; target is Z2)
        """
        try:
            workout_json = build_z2_walk_json(
                name=name,
                duration_min=duration_min,
                hr_min=hr_min,
                hr_max=hr_max,
            )
            result = garmin_client.upload_workout(workout_json)

            if isinstance(result, dict):
                curated = {
                    "status": "success",
                    "workout_id": result.get("workoutId"),
                    "name": result.get("workoutName"),
                    "message": "Workout uploaded successfully",
                }
                curated = {k: v for k, v in curated.items() if v is not None}
                return json.dumps(curated, indent=2)
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error creating Z2 walk workout: {str(e)}"

    @app.tool()
    async def create_strength_workout(
        name: str,
        exercises: List[Dict[str, Any]],
    ) -> str:
        """Create a strength workout and upload it to Garmin Connect.

        Each exercise becomes a reps-based step; when sets > 1 the exercise is
        emitted as a repeat group of that many iterations (work + rest per set),
        so Garmin shows the real set count. The name is kept in the step
        description; it is also sent as exerciseName, which Garmin only retains when
        it matches one of its own exercise keys (e.g. "FARMERS_CARRY").

        Args:
            name: Workout name
                Max 256 characters: Garmin SILENTLY TRUNCATES longer names.
            exercises: List of dicts with keys: name, sets, reps, rest_seconds and an
                optional category. Category is omitted from the payload when not
                given; Garmin accepts that. When given it must be one of Garmin's
                exercise categories (e.g. SQUAT, DEADLIFT, PUSH_UP, CARRY, SLED) —
                anything else, including "UNASSIGNED" and "OTHER", is rejected with
                400 Invalid category. Full list:
                https://connect.garmin.com/web-data/exercises/Exercises.json
        """
        try:
            workout_json = build_strength_json(name=name, exercises=exercises)
            result = garmin_client.upload_workout(workout_json)

            if isinstance(result, dict):
                curated = {
                    "status": "success",
                    "workout_id": result.get("workoutId"),
                    "name": result.get("workoutName"),
                    "message": "Workout uploaded successfully",
                }
                curated = {k: v for k, v in curated.items() if v is not None}
                return json.dumps(curated, indent=2)
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error creating strength workout: {str(e)}"

    @app.tool()
    async def schedule_week(week: List[Dict[str, Any]]) -> str:
        """Schedule a list of workouts for the week in a single call.

        Idempotent: if a workout is already scheduled for that date, it is
        reported as already scheduled and the POST is skipped (avoids
        duplicating calendar entries).

        Each entry is handled on its own: an invalid or failing entry is
        reported with status "failed" or "error" and the rest still run.
        A successful entry includes scheduled_workout_id when Garmin returns
        the calendar-entry ID; pass it to unschedule_workout to remove the entry.

        Args:
            week: List of dicts with keys: date (YYYY-MM-DD), workout_id (int)
        """
        # Imported here (not at module top) to avoid any import-time ordering
        # surprises between sibling modules. Both modules share the same
        # garmin_client instance via configure() in __main__.
        from garmin_mcp.workouts import _is_already_scheduled, _validate_date

        results = []
        for item in week:
            calendar_date = item.get("date")
            workout_id = item.get("workout_id")

            # Validate here: _is_already_scheduled swallows a bad date, which
            # would then be POSTed to Garmin as-is.
            try:
                _validate_date(calendar_date, "date")
            except ValueError as e:
                results.append({
                    "date": calendar_date,
                    "workout_id": workout_id,
                    "status": "failed",
                    "message": str(e),
                })
                continue

            try:
                if workout_id is None:
                    raise ValueError("Missing required field: workout_id")
                workout_id = int(workout_id)
                if workout_id < 1:
                    raise ValueError("workout_id must be a positive integer")
            except (TypeError, ValueError):
                results.append({
                    "date": calendar_date,
                    "workout_id": workout_id,
                    "status": "failed",
                    "message": "workout_id is required and must be a positive integer",
                })
                continue

            # Handle errors per item: earlier items are already on the
            # calendar, and losing their results invites a retry that
            # double-books them.
            try:
                if _is_already_scheduled(workout_id, calendar_date):
                    results.append({
                        "date": calendar_date,
                        "workout_id": workout_id,
                        "status": "already_scheduled",
                        "idempotent": True,
                    })
                    continue

                # garminconnect 0.3.2 dropped the .garth attribute; use .client.
                url = f"workout-service/schedule/{workout_id}"
                response = garmin_client.client.post(
                    "connectapi", url, json={"date": calendar_date}
                )
                if 200 <= response.status_code < 300:
                    entry = {
                        "date": calendar_date,
                        "workout_id": workout_id,
                        "status": "scheduled",
                    }
                    try:
                        schedule_data = response.json()
                    except ValueError:
                        schedule_data = None
                    if isinstance(schedule_data, dict) and schedule_data.get("workoutScheduleId") is not None:
                        entry["scheduled_workout_id"] = schedule_data["workoutScheduleId"]
                    results.append(entry)
                else:
                    results.append({
                        "date": calendar_date,
                        "workout_id": workout_id,
                        "status": "failed",
                        "http_status": response.status_code,
                    })
            except Exception as e:
                results.append({
                    "date": calendar_date,
                    "workout_id": workout_id,
                    "status": "error",
                    "message": f"Error scheduling workout: {str(e)}",
                })
        return json.dumps({
            "status": "complete",
            "scheduled": results,
        }, indent=2)

    return app
