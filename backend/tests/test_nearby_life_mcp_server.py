import ast
import inspect
import unittest

from fastmcp import Client

from app.mcp_servers import nearby_life_server as server_module
from app.mcp_servers.nearby_life_server import (
    ASSESS_PLACE_CANDIDATES_TOOL,
    create_nearby_life_server,
)


class NearbyLifeServerStructureTests(unittest.TestCase):
    def test_server_module_does_not_import_planner_amap_or_settings(self):
        tree = ast.parse(inspect.getsource(server_module))
        imported = {
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        }

        self.assertFalse(
            any(
                value.startswith("app.agents")
                or value.startswith("app.services.amap")
                or value == "app.config"
                for value in imported
            )
        )

    def test_stdio_entrypoint_disables_banner(self):
        source = inspect.getsource(server_module.main)
        self.assertIn('transport="stdio"', source)
        self.assertIn("show_banner=False", source)
        self.assertNotIn("print(", inspect.getsource(server_module))


class NearbyLifeServerContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = Client(create_nearby_life_server())
        await self.client.__aenter__()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_server_exposes_exactly_one_read_only_domain_tool(self):
        tools = await self.client.list_tools()

        self.assertEqual(
            [tool.name for tool in tools],
            [ASSESS_PLACE_CANDIDATES_TOOL],
        )
        tool = tools[0]
        self.assertTrue(tool.annotations.readOnlyHint)
        self.assertFalse(tool.annotations.destructiveHint)
        self.assertTrue(tool.annotations.idempotentHint)
        self.assertFalse(tool.annotations.openWorldHint)
        request_schema = tool.inputSchema["properties"]["request"]
        self.assertEqual(
            request_schema["required"],
            ["required_keyword", "candidates"],
        )
        candidate_schema = request_schema["properties"]["candidates"]
        self.assertEqual(candidate_schema["minItems"], 1)
        self.assertEqual(candidate_schema["maxItems"], 20)
        self.assertEqual(
            candidate_schema["items"]["required"],
            ["provider"],
        )

    async def test_tool_returns_structured_accepted_and_rejected_results(self):
        result = await self.client.call_tool_mcp(
            ASSESS_PLACE_CANDIDATES_TOOL,
            {
                "request": {
                    "required_keyword": "电影院",
                    "city": "北京",
                    "candidates": [
                        {
                            "provider": "amap",
                            "provider_poi_id": "movie-1",
                            "name": "朝阳大悦城金逸影城",
                            "poi_type": "电影院",
                            "address": "北京市朝阳区朝阳北路101号",
                            "longitude": 116.517,
                            "latitude": 39.924,
                        },
                        {
                            "provider": "amap",
                            "provider_poi_id": "mall-1",
                            "name": "普通购物中心",
                            "poi_type": "购物服务",
                            "address": "北京市朝阳区测试路",
                            "longitude": 116.5,
                            "latitude": 39.9,
                        },
                    ],
                }
            },
            timeout=1.0,
        )

        self.assertFalse(result.isError)
        payload = result.structuredContent
        self.assertEqual(payload["policy_version"], "place-evidence-v1")
        self.assertEqual(payload["accepted_count"], 1)
        self.assertEqual(
            payload["accepted"][0]["candidate"]["provider_poi_id"],
            "movie-1",
        )
        self.assertIn(
            "KEYWORD_MISMATCH",
            payload["rejected"][0]["reason_codes"],
        )

    async def test_tool_rejects_invalid_contract_without_running_domain_logic(self):
        result = await self.client.call_tool_mcp(
            ASSESS_PLACE_CANDIDATES_TOOL,
            {
                "request": {
                    "required_keyword": "",
                    "candidates": [],
                }
            },
            timeout=1.0,
        )

        self.assertTrue(result.isError)


if __name__ == "__main__":
    unittest.main()
