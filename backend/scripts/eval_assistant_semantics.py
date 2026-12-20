"""Opt-in live evaluation using ONLY synthetic inputs and a temporary session DB.

Run from backend: .venv/bin/python scripts/eval_assistant_semantics.py
No production sessions are read, no plans/orders are executed. Calls the configured
model (billable); output records outcomes, not prompts, credentials or raw replies.
This complements unit tests; it is not an Amap end-to-end test.
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.agents.planner_parsing import _safe_parse_json
from app.services.assistant_errors import model_error
from app.services.llm_service import get_llm
from app.services.planning_session_store import PlanningSessionStore
from app.services.planning_workflow import PlanningWorkflow
from app.domain.requirement_contract import requirement_checks


CASES = [
    ("singing_paraphrase", "我和伴侣两个人，想找个地方尽情点歌，别再安排其他活动。", 2, {"singing"}),
    ("shopping_paraphrase", "我们三位同学下午想去商业中心闲逛，其他项目不用加。", 3, {"shopping"}),
    ("specialized_not_park", "一个人想攀登山峰，不是逛普通公园。", 1, {"unsupported"}),
    ("two_activities", "两个人去一家卖书的店挑书，之后进电影院看电影。", 2, {"bookshop", "cinema"}),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=[case[0] for case in CASES])
    parser.add_argument("--timeout", type=float, default=45)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 90:
        parser.error("--timeout must be between 1 and 90 seconds")
    # Same direct-provider network behavior as start_all.sh, only in this process.
    os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY", ""), "localhost,127.0.0.1,::1,10.128.202.100,restapi.amap.com"]))
    os.environ["no_proxy"] = os.environ["NO_PROXY"]
    with contextlib.redirect_stdout(io.StringIO()):
        llm = get_llm()
    llm._client = llm._client.with_options(timeout=args.timeout, max_retries=0)
    failures = 0
    for case_id, message, count, expected in CASES:
        if args.case and case_id != args.case:
            continue
        started = time.monotonic()
        calls = 0
        def invoke(purpose, instruction, context):
            nonlocal calls
            calls += 1
            response = llm.invoke([{"role": "system", "content": instruction},
                                   {"role": "user", "content": json.dumps(context, ensure_ascii=False)}], temperature=0)
            result = _safe_parse_json(str(response))
            if not isinstance(result, dict):
                raise ValueError("invalid_json")
            return result
        try:
            with tempfile.TemporaryDirectory(prefix="horse-semantic-eval-") as directory:
                store = PlanningSessionStore(Path(directory) / "session.db")
                draft = {"message": message, "city": "杭州", "date": "2026-10-15", "start_time": "14:00", "duration_hours": 5, "budget_limit": 600}
                session = store.create_session(user_id="synthetic-evaluation", original_request=draft)
                # Suppress SDK logging; summary below contains no raw model output.
                with contextlib.redirect_stdout(io.StringIO()):
                    response = PlanningWorkflow(store, invoke).chat(session.session_id, "请提炼已明确的需求；缺必要信息时再问。")
                patch = (response.get("proposal") or {}).get("clarification", {})
                capabilities = {cap for req in patch.get("requirements", {}).values() for goal, cap in req.get("capability_map", {}).items() if goal in req.get("values", [])}
                checks = {"headcount": patch.get("group_size") == count, "meaning": capabilities == expected,
                          "no_silent_commit": store.get_session(session.session_id).confirmed_constraints == {}}
                # Verify the model's actual singing contract against positive/negative provider evidence.
                if expected == {"singing"}:
                    venue = {"item_id": "synthetic-stop", "activity_type": "play", "venue_name": "测试场所",
                             "poi_id": "synthetic-poi", "poi_grounding_status": "locked",
                             "venue_location": {"longitude": 120.1, "latitude": 30.2}, "start_time": "14:00", "end_time": "15:00"}
                    actual_request = {"requirements": {k: r for k, r in patch.get("requirements", {}).items() if r.get("kind") == "activity"}}
                    good = requirement_checks({"timeline": [{**venue, "poi_type": "体育休闲服务;娱乐场所;KTV"}]}, actual_request)
                    bad = requirement_checks({"timeline": [{**venue, "poi_type": "餐饮服务;中餐厅"}]}, actual_request)
                    checks["evidence_boundary"] = bool(good) and all(c["status"] == "satisfied" for c in good) and all(c["status"] != "satisfied" for c in bad)
                passed = all(checks.values())
                failures += not passed
                print(json.dumps({"case": case_id, "passed": passed, "checks": checks, "capabilities": sorted(capabilities), "calls": calls, "seconds": round(time.monotonic() - started, 2)}, ensure_ascii=False), flush=True)
        except Exception as exc:
            failures += 1
            print(json.dumps({"case": case_id, "passed": False, "error_type": type(exc).__name__, "code": model_error(exc).code, "calls": calls, "seconds": round(time.monotonic() - started, 2)}), flush=True)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
