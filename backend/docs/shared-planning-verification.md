# Shared planning verification and recovery

This change does not add a main-agent scheduler or weaken user constraints.
The existing workflow remains in charge of confirmation, execution and commit.

## Address resolution

`geocode_result.py` parses both native AMap `geocodes` and the installed MCP
server's `return` payload. Verified coordinates are returned, rather than discarded.
Empty results, coarse/ambiguous results, invalid payloads and provider errors stay
distinct. Address refinement uses the existing waiting-input form. No city-centre
coordinate or invented route is substituted for an unresolved address.

## Activities

The capability catalog remains the inexpensive first check. For an unresolved
activity, `activity_evidence.py` fetches at most four provider details and submits
at most eight goal/place pairs in one bounded (8-second, no automatic retry) model
call. A supported result requires exact quotations from provider fields and the
same POI identity. Names alone, generated itinerary prose, search terms and model
world knowledge do not constitute the new detail evidence.

This is a semantic review of supplied facts, not a proof that the provider is
always correct. Sparse details, timeout or invalid citations remain `unknown`.
It does not establish live opening hours, tickets, trail safety or reservations.
Evidence is bound to goal/capability and POI ID, and appears in requirement checks.
Initial planning, repair validation and replacement use the same service. Local
replacement retries reuse a short-lived verification cache.

## Spatial requirements

`PlanningRequirement(kind="spatial")` separates:

- `anchor_name`: a user-backed reference location, resolved using the map service;
- `metric`: `straight_line_m`, `route_m` or `travel_minutes`;
- `relation`: `prefer_near`, `within` or `closer_than_current`;
- `limit`: only a user-specified numeric upper bound;
- `mode`: explicit walking/driving mode for route/time measurements;
- existing `scope`, `strength` and `source_text` fields.

“Nearby” without a boundary is a soft ranking preference, not a guessed radius.
Both fast and agent generation receive the final anchored candidate pool. Current
spatial ranking follows memory ranking so historical preferences cannot reorder it;
a single-stop scope does not reorder unrelated pools. Agent text includes the anchor
and final candidates even when no memory was selected, without repeating the pool.
Anchored search and coordinate ranking assist candidate retrieval; straight-line
ranking does not prove a walking/driving limit. Final checks use the specified
metric; comparative requests measure the old and new stop from the same anchor.
Missing routes remain unknown, never zero. Route verification is capped at eight
calls per assessment. Unchanged unrelated spatial receipts can survive a local
edit; changed requirements/POIs/coordinates invalidate them.

## Replacement recovery

- Successful primary search is kept fast; refusal triggers one supplementary
  search pass within the original requirements.
- Invalid model-selected IDs or costs get one format correction, then a distinct
  service error; valid refusal reasons are retained in the checkpoint.
- Up to three candidates can be tried after route or requirement rejection.
- The last specific diagnosis is retained when the pool is exhausted.
- The assistant distinguishes a decision from a service failure, and discussion
  options carry the original request and failure reason back into the input box.
- Neither budget nor activity requirements are relaxed automatically; the formal
  plan is unchanged until the user accepts a preview.

## Offline regression commands

From `apps/smart-horse/backend`:

```sh
PYTHONPATH=tests:. .venv/bin/python -m unittest tests.test_spatial_context_integration tests.test_planning_evidence_recovery tests.test_shared_verification_pipeline tests.test_replacement_implicit_routes tests.test_planning_route_input tests.test_planning_workflow tests.test_requirement_contract tests.test_semantic_capabilities tests.test_session_requirements tests.test_requirement_unification tests.test_visit_requirements tests.test_amap_service tests.test_memory_read_pipeline tests.test_planner_nodes tests.test_planner_harness -q
```

From `apps/smart-horse/frontend`:

```sh
npm test
npm run build
```

These tests use provider/model fixtures. They establish workflow behavior, not
the current availability or factual completeness of live AMap/model services.
