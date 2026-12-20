"""Immutable task inputs. History is explanatory, never a competing state layer."""
from copy import deepcopy
import hashlib
import json

from .planning_constraints import merge_constraints


def requirement_revision(request):
    # Exclude execution metadata; include all user request fields and requirements.
    facts = {k: v for k, v in request.items() if k not in {
        "session_id", "planning_context", "requirement_snapshot", "previous_intent",
    }}
    canonical = json.dumps(facts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def make_requirement_snapshot(original, confirmed, changes=None):
    base = merge_constraints(original, confirmed)
    effective = merge_constraints(base, changes or {})
    effective.pop("requirement_snapshot", None)
    effective.pop("planning_context", None)
    return {"schema_version": 1, "base_revision": requirement_revision(base),
            "revision": requirement_revision(effective), "request": deepcopy(effective)}


def snapshot_request(snapshot):
    request = deepcopy(snapshot["request"])
    if requirement_revision(request) != snapshot["revision"]:
        raise ValueError("需求快照校验失败，请重新提出修改")
    request["requirement_snapshot"] = deepcopy(snapshot)
    return request
