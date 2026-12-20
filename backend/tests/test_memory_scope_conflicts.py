import tempfile
import unittest
from pathlib import Path
from app.services.memory_write_store import MemoryWriteStore


class MemoryScopeConflictTests(unittest.TestCase):
    def test_model_cannot_supersede_preferences_from_another_scene(self):
        with tempfile.TemporaryDirectory() as temp:
            store = MemoryWriteStore(Path(temp)/'memory.db')
            def extract(scene, relation, conflicts):
                store.record(user_id='u',session_id=scene,scenario=scene,text='以后都喜欢热闹')
                event=store.claim()
                store.finish(event,{'proposals':[{'subject':'餐厅','dimension':'环境','value':'热闹',
                    'description':'环境偏好','relation':relation,'source_quote':'热闹',
                    'lifetime':'stable','durability_quote':'以后','conflicts_with':conflicts}]})
                return store.event_status(event['id'],'u',scene)['preferences'][0]
            friends=extract('friend_party','prefer',[])
            couple=extract('couple_date','avoid',[friends['id']])
            self.assertEqual(couple['conflicts_with'],[])
            self.assertEqual(couple['status'],'active')
            with self.assertRaises(ValueError):
                store.decide('u',couple['id'],'confirm',[friends['id']])
            self.assertEqual(store.active_preferences('u','friend_party')[0]['id'],friends['id'])
