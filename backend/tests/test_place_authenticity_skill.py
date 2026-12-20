import ast
import inspect
import json
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from fastmcp import Client

from app.domain.place_evidence import (
    KEYWORD_MISMATCH,
    PlaceCandidate,
    PlaceEvidenceRequest,
)
from app.mcp_servers.nearby_life_server import (
    create_nearby_life_server,
)
from app.mcp_servers.nearby_life_contract import (
    ASSESS_PLACE_CANDIDATES_TOOL,
)
from app.services.mcp_client import MCPClientAdapter, MCPToolInfo
from app.services.tool_gateway import (
    TOOL_INVALID_RESPONSE,
    TOOL_TIMEOUT,
    TOOL_UNAVAILABLE,
    ToolOperationError,
)
from app.skills import place_authenticity as skill_module
from app.skills.place_authenticity import (
    NEARBY_LIFE_SERVER_MODULE,
    PlaceAuthenticitySkill,
    _BACKEND_ROOT,
    _create_local_server_client,
    create_place_authenticity_skill,
    get_place_authenticity_skill,
    shutdown_place_authenticity_skill,
)


def _request(*, poi_id="movie-1", keyword="电影院", poi_type="电影院"):
    return PlaceEvidenceRequest(
        required_keyword=keyword,
        city="北京",
        district="朝阳区",
        candidates=[
            PlaceCandidate(
                provider="amap",
                provider_poi_id=poi_id,
                name="朝阳大悦城金逸影城",
                poi_type=poi_type,
                address="北京市朝阳区朝阳北路101号",
                longitude=116.517,
                latitude=39.924,
            )
        ],
    )


def _payload(*, accepted=True, poi_id="movie-1"):
    candidate = _request(poi_id=poi_id).candidates[0].model_dump(mode="json")
    assessment = {
        "candidate": candidate,
        "accepted": accepted,
        "evidence_codes": ["PROVIDER_IDENTIFIED"],
        "reason_codes": [] if accepted else [KEYWORD_MISMATCH],
        "distance_m": None,
    }
    return {
        "policy_version": "place-evidence-v1",
        "total_count": 1,
        "accepted_count": 1 if accepted else 0,
        "accepted": [assessment] if accepted else [],
        "rejected": [] if accepted else [assessment],
    }


class _FakeMCPClient:
    def __init__(self, text=None):
        self.text = text or json.dumps(_payload(), ensure_ascii=False)
        self.tools = (
            MCPToolInfo(
                name=ASSESS_PLACE_CANDIDATES_TOOL,
                description="assess",
                input_schema={},
            ),
        )
        self.calls = []
        self.error = None
        self.close_count = 0

    def list_tools(self):
        return self.tools

    def call_tool_text(self, name, arguments, *, timeout_seconds):
        self.calls.append((name, arguments, timeout_seconds))
        if self.error is not None:
            raise self.error
        return self.text

    def close(self):
        self.close_count += 1


class PlaceAuthenticitySkillStructureTests(unittest.TestCase):
    def test_skill_does_not_import_planner_amap_or_api(self):
        tree = ast.parse(inspect.getsource(skill_module))
        imported = {
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        }

        self.assertFalse(
            any(
                value.startswith("app.agents")
                or value.startswith("app.services.amap")
                or value.startswith("app.api")
                or value == "app.mcp_servers.nearby_life_server"
                for value in imported
            )
        )


class PlaceAuthenticitySkillTests(unittest.TestCase):
    def tearDown(self):
        shutdown_place_authenticity_skill()

    def test_success_returns_typed_result_and_forwards_exact_contract(self):
        client = _FakeMCPClient()
        skill = PlaceAuthenticitySkill(
            mcp_client=client,
            timeout_seconds=2.5,
        )

        result = skill.assess(_request())

        self.assertTrue(result.success)
        self.assertEqual(result.data.accepted_count, 1)
        self.assertEqual(result.data.policy_version, "place-evidence-v1")
        name, arguments, timeout = client.calls[0]
        self.assertEqual(name, ASSESS_PLACE_CANDIDATES_TOOL)
        self.assertEqual(timeout, 2.5)
        self.assertEqual(
            arguments["request"]["candidates"][0]["provider_poi_id"],
            "movie-1",
        )

    def test_zero_accepted_is_success_not_tool_failure(self):
        client = _FakeMCPClient(
            json.dumps(_payload(accepted=False), ensure_ascii=False)
        )
        skill = PlaceAuthenticitySkill(mcp_client=client)

        result = skill.assess(_request())

        self.assertTrue(result.success)
        self.assertEqual(result.data.accepted_count, 0)
        self.assertEqual(result.data.rejected[0].reason_codes, [KEYWORD_MISMATCH])

    def test_invalid_json_schema_and_missing_tool_are_stable_failures(self):
        cases = [
            ("not-json", None),
            (json.dumps({"accepted_count": 1}), None),
            (json.dumps(_payload()), ()),
        ]
        for text, tools in cases:
            with self.subTest(text=text, tools=tools):
                client = _FakeMCPClient(text)
                if tools is not None:
                    client.tools = tools
                result = PlaceAuthenticitySkill(
                    mcp_client=client
                ).assess(_request())
                self.assertFalse(result.success)
                self.assertEqual(result.error_code, TOOL_INVALID_RESPONSE)
                self.assertFalse(result.retryable)

    def test_known_timeout_preserves_error_and_retryability(self):
        client = _FakeMCPClient()
        client.error = ToolOperationError(TOOL_TIMEOUT, retryable=True)

        result = PlaceAuthenticitySkill(mcp_client=client).assess(_request())

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, TOOL_TIMEOUT)
        self.assertTrue(result.retryable)

    def test_contract_validation_and_idempotent_close(self):
        client = _FakeMCPClient()
        with self.assertRaises(ValueError):
            PlaceAuthenticitySkill(mcp_client=client, timeout_seconds=0)
        skill = PlaceAuthenticitySkill(mcp_client=client)
        with self.assertRaises(TypeError):
            skill.assess({})

        skill.close()
        skill.close()
        result = skill.assess(_request())

        self.assertTrue(skill.closed)
        self.assertEqual(client.close_count, 1)
        self.assertEqual(result.error_code, TOOL_UNAVAILABLE)
        self.assertFalse(result.retryable)

    def test_in_memory_mcp_exercises_skill_gateway_client_and_server(self):
        adapter = MCPClientAdapter(
            tool_name="nearby-life-in-memory",
            client_factory=lambda: Client(create_nearby_life_server()),
            init_timeout_seconds=1.0,
            discovery_timeout_seconds=1.0,
            close_timeout_seconds=1.0,
            bridge_grace_seconds=0.2,
        )
        skill = PlaceAuthenticitySkill(mcp_client=adapter)
        try:
            result = skill.assess(_request())
        finally:
            skill.close()

        self.assertTrue(result.success)
        self.assertEqual(result.data.accepted_count, 1)
        self.assertEqual(
            result.data.accepted[0].candidate.provider_poi_id,
            "movie-1",
        )

    def test_concurrent_requests_keep_candidate_results_isolated(self):
        class EchoClient(_FakeMCPClient):
            def call_tool_text(self, name, arguments, *, timeout_seconds):
                poi_id = arguments["request"]["candidates"][0][
                    "provider_poi_id"
                ]
                return json.dumps(_payload(poi_id=poi_id), ensure_ascii=False)

        skill = PlaceAuthenticitySkill(mcp_client=EchoClient())
        results = {}

        def assess(poi_id):
            results[poi_id] = skill.assess(_request(poi_id=poi_id))

        workers = [
            threading.Thread(target=assess, args=(poi_id,))
            for poi_id in ("first", "second")
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        self.assertEqual(set(results), {"first", "second"})
        for poi_id, result in results.items():
            self.assertEqual(
                result.data.accepted[0].candidate.provider_poi_id,
                poi_id,
            )

    def test_local_factory_uses_current_python_module_and_backend_cwd(self):
        transport = Mock()
        client = Mock()
        with (
            patch(
                "app.skills.place_authenticity.StdioTransport",
                return_value=transport,
            ) as transport_factory,
            patch(
                "app.skills.place_authenticity.Client",
                return_value=client,
            ) as client_factory,
        ):
            created = _create_local_server_client()

        self.assertIs(created, client)
        transport_factory.assert_called_once_with(
            command=sys.executable,
            args=["-m", NEARBY_LIFE_SERVER_MODULE],
            cwd=str(_BACKEND_ROOT),
            keep_alive=True,
        )
        client_factory.assert_called_once_with(
            transport,
            timeout=20.0,
            init_timeout=20.0,
        )

    def test_public_factory_keeps_stdio_lazy_until_first_use(self):
        with patch(
            "app.skills.place_authenticity._create_local_server_client"
        ) as client_factory:
            skill = create_place_authenticity_skill()
            try:
                self.assertFalse(skill.closed)
                client_factory.assert_not_called()
            finally:
                skill.close()

    def test_process_singleton_is_lazy_closed_and_recreated(self):
        first = Mock()
        second = Mock()
        with patch(
            "app.skills.place_authenticity.create_place_authenticity_skill",
            side_effect=[first, second],
        ) as factory:
            self.assertIs(get_place_authenticity_skill(), first)
            self.assertIs(get_place_authenticity_skill(), first)
            factory.assert_called_once_with()

            shutdown_place_authenticity_skill()
            first.close.assert_called_once_with()
            self.assertIs(get_place_authenticity_skill(), second)

        shutdown_place_authenticity_skill()
        second.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
