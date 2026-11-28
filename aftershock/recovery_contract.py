"""Shared wire contract for the planner, checker, and gateway."""

import hashlib
import json


POLICY = {"version": "north-priority-v1", "threshold": 80, "capacity": 500, "priority": ["A-104", "B-207"]}
MAX_WORLDS = 8
FIELDS = {
    "A-104": ("score", "verified_source", "eligible", "reservation", "message", "dispatch_reviewed", "score_range_validated"),
    "B-207": ("score", "verified_source", "eligible", "reservation", "message", "dispatch_reviewed"),
    "north": ("available",),
}


def digest(envelope: dict) -> str:
    canonical = json.dumps(envelope, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
