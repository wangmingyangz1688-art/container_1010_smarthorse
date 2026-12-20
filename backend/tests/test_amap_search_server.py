import unittest

from app.mcp_servers.amap_search_server import _project_text_search_payload


class AmapSearchServerTests(unittest.TestCase):
    def test_projection_preserves_coordinates_and_planning_fields(self):
        payload = {
            "status": "1",
            "suggestion": {
                "keywords": [],
                "cities": [
                    {
                        "name": "南京市",
                        "citycode": "025",
                        "adcode": "320100",
                    }
                ],
            },
            "pois": [
                {
                    "id": "poi-1",
                    "name": "测试影城",
                    "location": "118.800000,32.000000",
                    "address": "测试路1号",
                    "type": "体育休闲服务;影剧院;电影院",
                    "typecode": "080601",
                    "pname": "江苏省",
                    "cityname": "南京市",
                    "adname": "江宁区",
                    "adcode": "320115",
                    "business_area": "百家湖",
                    "tel": ["025-12345678"],
                    "biz_ext": {"rating": "4.7", "cost": "86.5"},
                }
            ],
        }

        result = _project_text_search_payload(payload)

        poi = result["pois"][0]
        self.assertEqual(poi["location"], "118.800000,32.000000")
        self.assertEqual(poi["address"], "测试路1号")
        self.assertEqual(poi["type"], "体育休闲服务;影剧院;电影院")
        self.assertEqual(poi["typecode"], "080601")
        self.assertEqual(poi["adname"], "江宁区")
        self.assertEqual(poi["adcode"], "320115")
        self.assertEqual(poi["tel"], "025-12345678")
        self.assertEqual(
            poi["biz_ext"],
            {"rating": "4.7", "cost": "86.5"},
        )

    def test_projection_does_not_turn_empty_address_list_into_text(self):
        result = _project_text_search_payload(
            {
                "status": "1",
                "pois": [
                    {
                        "id": "poi-2",
                        "name": "测试地点",
                        "location": "118.8,32.0",
                        "address": [],
                    }
                ],
            }
        )

        self.assertEqual(result["pois"][0]["address"], "")


if __name__ == "__main__":
    unittest.main()
