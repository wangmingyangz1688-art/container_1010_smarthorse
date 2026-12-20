"""Offline regressions: no live user database, model or map calls."""
import asyncio
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.memory_write_store import MemoryWriteStore
from app.services.memory_write_worker import process_one
from app.services.memory_feedback import session_feedback
from app.services.planning_session_store import PlanningSessionStore
from app.services.planning_workflow import PlanningWorkflow


def proposal(**changes):
    return {"subject":"咖啡馆","dimension":"环境","value":"安静","description":"偏好安静的环境", "relation":"prefer", "scope":"scene", "condition":"", "lifetime":"uncertain", "source_quote":"安静", "durability_quote":"", "scope_quote":"", "conflicts_with":[], **changes}


class MemoryWriteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.store = MemoryWriteStore(Path(self.temp.name)/"memory.db")

    def event(self, **kw):
        return self.store.record(**{"user_id":"u","session_id":"s1","scenario":"couple_date","text":"我平时喜欢安静的咖啡馆", **kw})

    def extract(self, event=None, **kw):
        event = event or self.event()
        claimed = self.store.claim()
        self.assertEqual(claimed["id"],event["event_id"])
        self.store.finish(claimed,{"proposals":[proposal(**kw)]})
        return self.store.event_status(event["event_id"],"u",claimed["session_id"])

    def test_event_ack_has_no_preference_or_model_call(self):
        result = self.event()
        self.assertTrue(result["recorded"])
        self.assertEqual(self.store.preferences("u"),[])

    def test_click_without_reason_is_not_a_preference(self):
        self.event(text="",context={"attitude":"like","tags":["安静"]})
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.preferences("u"),[])

    def test_idempotence_and_payload_conflict(self):
        a=self.event(source_key="r1"); b=self.event(source_key="r1")
        self.assertEqual(a["event_id"],b["event_id"])
        self.assertTrue(b["duplicate"])
        with self.assertRaises(ValueError): self.event(source_key="r1",text="太吵")

    def test_candidate_not_read_and_scene_isolation(self):
        result=self.extract()
        memory=result["preferences"][0]
        self.assertEqual(memory["status"],"candidate")
        self.assertFalse(self.store.active_preferences("u","couple_date"))
        self.store.decide("u",memory["id"],"confirm")
        self.assertEqual(len(self.store.active_preferences("u","couple_date")),1)
        self.assertFalse(self.store.active_preferences("u","family_kid"))
        self.assertFalse(self.store.active_preferences("other","couple_date"))

    def test_stable_quote_required_and_general_scope_requires_evidence(self):
        result=self.extract(scope="user",lifetime="stable")
        self.assertEqual(result["preferences"][0]["scope"],"scene")
        self.assertEqual(result["preferences"][0]["status"],"candidate")

    def test_explicit_stable_preference_can_activate(self):
        result=self.extract(lifetime="stable",durability_quote="我平时喜欢")
        self.assertEqual(result["preferences"][0]["status"],"active")

    def test_global_explicit_and_conditions_preserved(self):
        result=self.extract(lifetime="stable",durability_quote="我平时喜欢",scope="user",scope_quote="我平时喜欢",condition="从学校出发")
        self.assertEqual(result["preferences"][0]["scope"],"user")
        self.assertEqual(result["preferences"][0]["condition"],"从学校出发")

    def test_temporary_not_written(self):
        self.assertFalse(self.extract(lifetime="temporary")["preferences"])
        self.event(context={"reuse":"once"})
        self.assertIsNone(self.store.claim())

    def test_no_assistant_context_as_evidence_atomic_rejection(self):
        self.event(context={"assistant":"这里亲子友好"})
        event=self.store.claim()
        with self.assertRaises(ValueError): self.store.finish(event,{"proposals":[proposal(),proposal(source_quote="亲子友好")]})
        self.assertFalse(self.store.preferences("u"))

    def test_claim_lease_retry_and_restart(self):
        self.event(); first=self.store.claim()
        self.assertIsNone(MemoryWriteStore(self.store.path).claim())
        with self.store.connect() as db: db.execute("UPDATE memory_v2_jobs SET lease_until=0")
        second=MemoryWriteStore(self.store.path).claim()
        self.assertNotEqual(first["token"],second["token"])
        self.assertFalse(self.store.finish(first,{"proposals":[proposal()]}))
        self.assertTrue(self.store.finish(second,{"proposals":[proposal()]}))

    def test_conflict_requires_explicit_replacement(self):
        old=self.extract(lifetime="stable",durability_quote="我平时喜欢")["preferences"][0]
        new=self.extract(relation="avoid",lifetime="stable",durability_quote="我平时喜欢")["preferences"][0]
        self.assertEqual(new["status"],"candidate")
        with self.assertRaises(ValueError): self.store.decide("u",new["id"],"confirm")
        with self.assertRaises(ValueError): self.store.decide("other",new["id"],"confirm",[old["id"]])
        self.store.decide("u",new["id"],"confirm",[old["id"]])
        active=self.store.active_preferences("u","couple_date")
        self.assertEqual([m["id"] for m in active],[new["id"]])

    def test_cross_scene_promotes_only_candidate_and_tracks_sources(self):
        first=self.extract(lifetime="stable",durability_quote="我平时喜欢")["preferences"][0]
        self.extract(self.event(session_id="s2",scenario="family_kid"),lifetime="stable",durability_quote="我平时喜欢")
        parent=next(m for m in self.store.preferences("u") if m["scope"]=="user")
        self.assertEqual(parent["status"],"candidate")
        self.assertEqual(len(parent["derived_from"]),2)
        self.store.decide("u",parent["id"],"confirm")
        self.store.decide("u",first["id"],"delete")
        self.assertFalse([m for m in self.store.active_preferences("u","solo_fun") if m["scope"]=="user"])

    def test_same_session_is_not_independent_cross_scene_evidence(self):
        self.extract(lifetime="stable",durability_quote="我平时喜欢")
        self.extract(self.event(scenario="family_kid"),lifetime="stable",durability_quote="我平时喜欢")
        self.assertFalse([m for m in self.store.preferences("u") if m["scope"]=="user"])

    def test_rejected_candidate_not_resurrected(self):
        memory=self.extract()["preferences"][0]
        self.store.decide("u",memory["id"],"reject")
        self.extract(lifetime="stable",durability_quote="我平时喜欢")
        self.assertFalse(self.store.preferences("u"))

    def test_no_duplicate_evidence_on_job_replay(self):
        self.event(); event=self.store.claim()
        self.store.finish(event,{"proposals":[proposal(),proposal()]})
        self.store.finish(event,{"proposals":[proposal()]})
        self.assertEqual(len(self.store.preferences("u")[0]["evidence_ids"]),1)

    def test_candidate_expiry(self):
        self.extract()
        with self.store.connect() as db: db.execute("UPDATE memory_v2_preferences SET expires_at=0")
        self.assertFalse(self.store.preferences("u"))

    def test_legacy_migration_preserves_old_table_without_activating(self):
        path=Path(self.temp.name)/"legacy.db"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE scenario_memory(id TEXT,user_id TEXT,scenario TEXT,key TEXT,value TEXT,relation TEXT)")
            db.execute("INSERT INTO scenario_memory VALUES('old','u','couple_date','tag','安静','PREFERS')")
        migrated=MemoryWriteStore(path); MemoryWriteStore(path)
        self.assertFalse(migrated.active_preferences("u","couple_date"))
        self.assertEqual(len(migrated.preferences("u",("legacy_unverified",))),1)
        with migrated.connect() as db: self.assertEqual(db.execute("SELECT COUNT(*) FROM scenario_memory").fetchone()[0],1)

    def test_parent_owned_by_same_user_and_session(self):
        parent=self.event(text="")
        with self.assertRaises(ValueError): self.event(user_id="other",parent_id=parent["event_id"])
        with self.assertRaises(ValueError): self.event(session_id="other",parent_id=parent["event_id"])

    def test_worker_timeout_retries_without_losing_event(self):
        result=self.event()
        async def slow(*args): await asyncio.sleep(1)
        asyncio.run(process_one(self.store,slow,timeout=.01))
        status=self.store.event_status(result["event_id"],"u","s1")
        self.assertEqual(status["job"]["status"],"queued")
        self.assertEqual(status["job"]["error_code"],"extraction_timeout")
        self.assertTrue(status["recorded"])

    def test_failed_job_retry_limit(self):
        result=self.event()
        for _ in range(3):
            claimed=self.store.claim(); self.store.fail(claimed,"provider_unavailable")
            with self.store.connect() as db: db.execute("UPDATE memory_v2_jobs SET available_at=0")
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.event_status(result["event_id"],"u","s1")["job"]["status"],"failed")

    def test_feedback_targets_original_version_not_latest_plan(self):
        sessions=PlanningSessionStore(Path(self.temp.name)/"sessions.db")
        session=sessions.create_session(user_id="u",original_request={"message":"约会"})
        plan={"plan_id":"p1","scenario":{"primary":"couple_date"},"timeline":[{"item_id":"i1","activity_type":"play","venue_name":"原咖啡馆"}]}
        version=sessions.append_plan_version(session_id=session.session_id,plan=plan)
        workflow=PlanningWorkflow(sessions,llm_call=lambda *args: self.fail("Feedback must not invoke planning"))
        with patch("app.services.memory_feedback.get_memory_write_store",return_value=self.store):
            first=session_feedback(workflow,session.session_id,{"request_id":"r1","item_id":"i1","plan_version_id":version.version_id,"attitude":"like"})
            sessions.append_plan_version(session_id=session.session_id,plan={**plan,"plan_id":"p2","timeline":[]})
            reply=session_feedback(workflow,session.session_id,{"request_id":"r2","parent_event_id":first["event_id"],"message":"喜欢安静"})
            self.assertEqual(reply["context"]["target_name"],"原咖啡馆")
            self.assertEqual(reply["context"]["plan_version_id"],version.version_id)
        self.assertFalse(sessions.get_session(session.session_id).pending_change_id)


if __name__ == '__main__': unittest.main()
