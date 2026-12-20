import tempfile
import unittest
from pathlib import Path
from app.services.memory_write_store import MemoryWriteStore


class MemorySceneBindingTests(unittest.TestCase):
    def test_preplanning_chat_waits_for_scene_without_rewriting_original(self):
        with tempfile.TemporaryDirectory() as temp:
            store = MemoryWriteStore(Path(temp)/'memory.db')
            receipt = store.record(user_id='u',session_id='s',source='chat',text='以后约会都喜欢安静点')
            self.assertIsNone(store.claim())
            store.bind_session_scene('other','s','family_kid')
            self.assertIsNone(store.claim())
            store.bind_session_scene('u','s','couple_date')
            event = store.claim()
            self.assertEqual(event['scenario'],'couple_date')
            self.assertEqual(store.event(receipt['event_id'],'u')['scenario'],'unknown')
            store.bind_session_scene('u','s','family_kid')
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT scenario FROM memory_v2_event_scenes').fetchone()[0],'couple_date')

    def test_known_scene_feedback_is_immediately_eligible_for_background_extraction(self):
        with tempfile.TemporaryDirectory() as temp:
            store = MemoryWriteStore(Path(temp)/'memory.db')
            store.record(user_id='u',session_id='s',source='feedback',scenario='family_kid',text='喜欢儿童座椅')
            self.assertEqual(store.claim()['scenario'],'family_kid')
