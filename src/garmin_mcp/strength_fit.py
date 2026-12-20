"""Build a FIT activity file for a strength session logged outside a watch.

Garmin Connect treats an uploaded FIT activity like one synced from a device,
so it is shared with connected partners (Strava and others) the same way.
The file holds only what the caller passes: start, duration and, optionally,
the sets. Nothing else (heart rate, GPS, calories) is invented.

Exercise ids come from Garmin's FIT profile (fit_exercises.json, generated
from the FIT SDK enums). A category or exercise name that the profile does
not know is written as "unknown" rather than refused, so a new exercise never
blocks the upload.
"""
from __future__ import annotations

import datetime
import json
import struct
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any, Dict, List, Optional, Sequence

FIT_EPOCH = 631065600  # 1989-12-31T00:00:00Z

# FIT base types: (base type byte, struct code, size, invalid value)
ENUM = (0x00, "B", 1, 0xFF)
UINT8 = (0x02, "B", 1, 0xFF)
UINT16 = (0x84, "H", 2, 0xFFFF)
UINT32 = (0x86, "I", 4, 0xFFFFFFFF)
UINT32Z = (0x8C, "I", 4, 0)

# Global message numbers
FILE_ID, LAP, SESSION, RECORD, EVENT, ACTIVITY, SET = 0, 19, 18, 20, 21, 34, 225

SPORT_TRAINING = 10
SUB_SPORT_STRENGTH = 20
MANUFACTURER_DEVELOPMENT = 255
FILE_TYPE_ACTIVITY = 4
EVENT_TIMER, EVENT_SESSION, EVENT_LAP, EVENT_ACTIVITY = 0, 8, 9, 26
EVENT_TYPE_START, EVENT_TYPE_STOP, EVENT_TYPE_STOP_ALL = 0, 1, 4
SET_REST, SET_ACTIVE = 0, 1
UNIT_KG, UNIT_LB = 1, 2
UNKNOWN_EXERCISE = 0xFFFE  # FIT "unknown" for category and exercise name

LB_TO_KG = 0.45359237


@lru_cache(maxsize=1)
def _exercises() -> Dict[str, Dict[str, Any]]:
    text = resources.files("garmin_mcp").joinpath("fit_exercises.json").read_text()
    return json.loads(text)


def exercise_ids(category: str, exercise_name: Optional[str]) -> tuple[int, int]:
    """FIT (category, category_subtype) ids for Garmin exercise keys."""
    cat = _exercises().get((category or "").strip().upper())
    if not cat:
        return UNKNOWN_EXERCISE, UNKNOWN_EXERCISE
    name = (exercise_name or "").strip().upper()
    if not name or name == (category or "").strip().upper():
        return cat["id"], UNKNOWN_EXERCISE
    return cat["id"], cat["names"].get(name, UNKNOWN_EXERCISE)


@dataclass
class StrengthSet:
    category: str
    exercise_name: Optional[str] = None
    reps: Optional[int] = None
    weight_kg: Optional[float] = None
    weight_unit: int = UNIT_KG
    duration_seconds: Optional[float] = None
    rest_seconds: Optional[float] = None


def parse_sets(sets: Sequence[Dict[str, Any]]) -> List[StrengthSet]:
    """Validate friendly set dicts (same shape as set_activity_exercise_sets)."""
    out: List[StrengthSet] = []
    for i, s in enumerate(sets, start=1):
        category = str(s.get("category") or "").strip().upper()
        if not category:
            raise ValueError(f"set {i}: category is required")
        if s.get("weight_kg") is not None and s.get("weight_lb") is not None:
            raise ValueError(f"set {i}: give weight_kg or weight_lb, not both")
        unit = UNIT_KG
        kg = None
        if s.get("weight_kg") is not None:
            kg = float(s["weight_kg"])
        elif s.get("weight_lb") is not None:
            kg = float(s["weight_lb"]) * LB_TO_KG
            unit = UNIT_LB
        if kg is not None and not 0 <= kg < 4096:
            raise ValueError(f"set {i}: weight must be between 0 and 4095 kg")
        reps = s.get("reps")
        if reps is not None and (int(reps) != reps or not 0 <= reps < 0xFFFF):
            raise ValueError(f"set {i}: reps must be a non-negative whole number")
        for key in ("duration_seconds", "rest_seconds"):
            v = s.get(key)
            if v is not None and float(v) < 0:
                raise ValueError(f"set {i}: {key} cannot be negative")
        out.append(StrengthSet(
            category=category,
            exercise_name=(str(s.get("exercise_name") or "").strip().upper() or None),
            reps=None if reps is None else int(reps),
            weight_kg=kg,
            weight_unit=unit,
            duration_seconds=None if s.get("duration_seconds") is None else float(s["duration_seconds"]),
            rest_seconds=None if s.get("rest_seconds") is None else float(s["rest_seconds"]),
        ))
    return out


class _Writer:
    """Minimal FIT writer: one local message type per global message."""

    def __init__(self) -> None:
        self.body = bytearray()
        self.local: Dict[tuple, int] = {}

    def write(self, global_num: int, fields: List[tuple]) -> None:
        # fields: (field number, base type, value)
        layout = (global_num, tuple((num, bt[0]) for num, bt, _ in fields))
        if layout not in self.local:
            if len(self.local) >= 16:
                raise ValueError("too many FIT message layouts")
            lt = len(self.local)
            self.local[layout] = lt
            self.body += struct.pack("<BBBHB", 0x40 | lt, 0, 0, global_num, len(fields))
            for num, bt, _ in fields:
                self.body += struct.pack("<BBB", num, bt[2], bt[0])
        self.body += struct.pack("<B", self.local[layout])
        for _, bt, value in fields:
            v = bt[3] if value is None else int(round(value))
            self.body += struct.pack("<" + bt[1], v)

    def finish(self) -> bytes:
        header = struct.pack("<BBHI4s", 14, 0x20, 2132, len(self.body), b".FIT")
        header += struct.pack("<H", _crc(header))
        data = header + bytes(self.body)
        return data + struct.pack("<H", _crc(data))


_CRC_TABLE = (0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
              0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400)


def _crc(data: bytes) -> int:
    crc = 0
    for byte in data:
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[byte & 0xF]
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[(byte >> 4) & 0xF]
    return crc


def _fit_time(dt: datetime.datetime) -> int:
    return int(dt.timestamp()) - FIT_EPOCH


def build_strength_fit(
    start: datetime.datetime,
    duration_seconds: float,
    sets: Optional[Sequence[StrengthSet]] = None,
    serial_number: int = 0x57A55,
) -> bytes:
    """FIT bytes for one strength session. ``start`` must be timezone-aware."""
    if start.tzinfo is None:
        raise ValueError("start must include a time zone")
    if not 0 < duration_seconds <= 24 * 3600:
        raise ValueError("duration_seconds must be between 1 second and 24 hours")
    t0 = _fit_time(start)
    t1 = t0 + int(round(duration_seconds))
    elapsed_ms = (t1 - t0) * 1000
    local_offset = int(start.utcoffset().total_seconds())

    w = _Writer()
    w.write(FILE_ID, [
        (0, ENUM, FILE_TYPE_ACTIVITY), (1, UINT16, MANUFACTURER_DEVELOPMENT),
        (2, UINT16, 0), (3, UINT32Z, serial_number), (4, UINT32, t0),
    ])
    w.write(EVENT, [(253, UINT32, t0), (0, ENUM, EVENT_TIMER), (1, ENUM, EVENT_TYPE_START)])
    # Timestamp-only records give Garmin and partners a timeline without
    # inventing sensor data.
    for t in range(t0, t1, 60):
        w.write(RECORD, [(253, UINT32, t)])
    w.write(RECORD, [(253, UINT32, t1)])

    if sets:
        cursor = float(t0)
        default_work = max(1.0, (t1 - t0) / max(1, len(sets)) / 2)
        index = 0
        for s in sets:
            work = s.duration_seconds if s.duration_seconds is not None else default_work
            cat, sub = exercise_ids(s.category, s.exercise_name)
            start_t = min(int(cursor), t1)
            w.write(SET, [
                (254, UINT32, start_t), (0, UINT32, work * 1000),
                (3, UINT16, s.reps), (4, UINT16, None if s.weight_kg is None else s.weight_kg * 16),
                (5, UINT8, SET_ACTIVE), (6, UINT32, start_t),
                (7, UINT16, cat), (8, UINT16, sub), (9, UINT16, s.weight_unit), (10, UINT16, index),
            ])
            index += 1
            cursor += work
            if s.rest_seconds:
                start_t = min(int(cursor), t1)
                w.write(SET, [
                    (254, UINT32, start_t), (0, UINT32, s.rest_seconds * 1000),
                    (3, UINT16, None), (4, UINT16, None),
                    (5, UINT8, SET_REST), (6, UINT32, start_t),
                    (7, UINT16, None), (8, UINT16, None), (9, UINT16, None), (10, UINT16, index),
                ])
                index += 1
                cursor += s.rest_seconds

    w.write(EVENT, [(253, UINT32, t1), (0, ENUM, EVENT_TIMER), (1, ENUM, EVENT_TYPE_STOP_ALL)])
    def summary(event: int) -> List[tuple]:
        return [
            (253, UINT32, t1), (0, ENUM, event), (1, ENUM, EVENT_TYPE_STOP),
            (2, UINT32, t0), (7, UINT32, elapsed_ms), (8, UINT32, elapsed_ms),
        ]

    w.write(LAP, summary(EVENT_LAP) + [(25, ENUM, SPORT_TRAINING), (39, ENUM, SUB_SPORT_STRENGTH)])
    w.write(SESSION, summary(EVENT_SESSION) + [
        (5, ENUM, SPORT_TRAINING), (6, ENUM, SUB_SPORT_STRENGTH),
        (25, UINT16, 0), (26, UINT16, 1),
    ])
    w.write(ACTIVITY, [
        (253, UINT32, t1), (0, UINT32, elapsed_ms), (1, UINT16, 1), (2, ENUM, 0),
        (3, ENUM, EVENT_ACTIVITY), (4, ENUM, EVENT_TYPE_STOP), (5, UINT32, t1 + local_offset),
    ])
    return w.finish()
