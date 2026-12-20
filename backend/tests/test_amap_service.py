import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx

from app.services.amap_service import AmapService, shutdown_amap_service
from app.services.mcp_client import MCPToolInfo
from app.services.run_trace import RunTrace, bind_run_trace
from app.services.poi_evidence_capture import (
    AgentPOIEvidenceCollector,
    bind_poi_evidence_capture,
)
from app.services.tool_gateway import (
    TOOL_CONFIGURATION_ERROR,
    TOOL_INVALID_RESPONSE,
    TOOL_PROVIDER_REJECTED,
    TOOL_TIMEOUT,
    TOOL_UNAVAILABLE,
    ToolGateway,
    ToolOperationError,
)


def _settings(api_key="test-amap-key"):
    return Mock(amap_api_key=api_key)


def _response(payload):
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = payload
    return response


def _async_client(*, response=None, side_effect=None):
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.get = AsyncMock(
        return_value=response,
        side_effect=side_effect,
    )
    return Mock(return_value=client), client


def _completed_tool_event(trace):
    return [
        event
        for event in trace.snapshot()
        if event["event"] == "span_completed"
        and event.get("metadata", {}).get("kind") == "tool"
    ][0]


class AmapServiceGatewayTests(unittest.TestCase):
    def setUp(self):
        self.service = AmapService(tool_gateway=ToolGateway())

    def test_search_success_preserves_public_poi_contract_and_timeout(self):
        payload = {
            "status": "1",
            "pois": [
                {
                    "id": "poi-1",
                    "name": "深圳湾公园",
                    "type": "风景名胜",
                    "address": "南山区滨海大道",
                    "location": "113.9500,22.4900",
                    "tel": ["0755-12345678"],
                    "pname": "广东省",
                    "cityname": "深圳市",
                    "adname": "南山区",
                    "adcode": "440305",
                },
                {
                    "id": "invalid-location",
                    "name": "无坐标地点",
                    "location": "",
                },
            ],
        }
        response = _response(payload)

        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                return_value=response,
            ) as request,
        ):
            pois = self.service.search_poi_rest(
                "公园",
                "深圳",
                offset=8,
            )

        self.assertEqual(len(pois), 1)
        self.assertEqual(pois[0].id, "poi-1")
        self.assertEqual(pois[0].name, "深圳湾公园")
        self.assertEqual(pois[0].location.longitude, 113.95)
        self.assertEqual(pois[0].tel, "0755-12345678")
        self.assertEqual(pois[0].province, "广东省")
        self.assertEqual(pois[0].city, "深圳市")
        self.assertEqual(pois[0].district, "南山区")
        self.assertEqual(pois[0].adcode, "440305")
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs["timeout"], 3.0)
        self.assertEqual(
            request.call_args.kwargs["params"]["key"],
            "test-amap-key",
        )
        self.assertEqual(
            request.call_args.kwargs["params"]["keywords"],
            "公园",
        )

    def test_empty_provider_result_is_success_not_tool_error(self):
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                return_value=_response({"status": "1", "pois": []}),
            ),
            bind_run_trace(trace),
        ):
            pois = self.service.search_poi_rest("不存在的地点", "深圳")

        self.assertEqual(pois, [])
        event = _completed_tool_event(trace)
        self.assertEqual(event["status"], "ok")
        self.assertEqual(event["metadata"]["outcome"], "success")

    def test_missing_key_returns_empty_with_configuration_error_trace(self):
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(api_key=""),
            ),
            patch("app.services.amap_service.httpx.get") as request,
            bind_run_trace(trace),
        ):
            pois = self.service.search_poi_rest("公园", "深圳")

        self.assertEqual(pois, [])
        request.assert_not_called()
        self.assertEqual(
            _completed_tool_event(trace)["error_code"],
            TOOL_CONFIGURATION_ERROR,
        )

    def test_timeout_returns_empty_with_retryable_stable_error(self):
        trace = RunTrace(log_events=False)
        timeout = httpx.ReadTimeout(
            "slow",
            request=httpx.Request("GET", "https://restapi.amap.com"),
        )
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                side_effect=timeout,
            ) as request,
            bind_run_trace(trace),
        ):
            pois = self.service.search_poi_rest("公园", "深圳")

        self.assertEqual(pois, [])
        request.assert_called_once()
        event = _completed_tool_event(trace)
        self.assertEqual(event["error_code"], TOOL_TIMEOUT)
        self.assertEqual(event["metadata"]["retryable"], True)
        self.assertEqual(event["metadata"]["observed_retries"], 0)

    def test_transport_failure_returns_empty_with_unavailable_error(self):
        trace = RunTrace(log_events=False)
        failure = httpx.ConnectError(
            "offline",
            request=httpx.Request("GET", "https://restapi.amap.com"),
        )
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                side_effect=failure,
            ),
            bind_run_trace(trace),
        ):
            pois = self.service.search_poi_rest("公园", "深圳")

        self.assertEqual(pois, [])
        event = _completed_tool_event(trace)
        self.assertEqual(event["error_code"], TOOL_UNAVAILABLE)
        self.assertEqual(event["metadata"]["retryable"], True)

    def test_http_status_failure_maps_retryability_without_retrying(self):
        cases = [(503, True), (400, False)]
        for status_code, expected_retryable in cases:
            with self.subTest(status_code=status_code):
                trace = RunTrace(log_events=False)
                request = httpx.Request(
                    "GET",
                    "https://restapi.amap.com/v3/place/text",
                )
                response = httpx.Response(
                    status_code,
                    request=request,
                )
                failure = httpx.HTTPStatusError(
                    "http failure",
                    request=request,
                    response=response,
                )
                mocked_response = Mock()
                mocked_response.raise_for_status.side_effect = failure
                with (
                    patch(
                        "app.services.amap_service.get_settings",
                        return_value=_settings(),
                    ),
                    patch(
                        "app.services.amap_service.httpx.get",
                        return_value=mocked_response,
                    ) as http_get,
                    bind_run_trace(trace),
                ):
                    pois = self.service.search_poi_rest("公园", "深圳")

                self.assertEqual(pois, [])
                http_get.assert_called_once()
                event = _completed_tool_event(trace)
                self.assertEqual(event["error_code"], TOOL_UNAVAILABLE)
                self.assertEqual(
                    event["metadata"]["retryable"],
                    expected_retryable,
                )
                self.assertEqual(event["metadata"]["observed_retries"], 0)

    def test_provider_rejection_and_invalid_responses_have_distinct_codes(self):
        invalid_json = _response({"status": "1"})
        invalid_json.json.side_effect = ValueError("invalid json")
        cases = [
            (
                _response(
                    {
                        "status": "0",
                        "info": "INVALID_USER_KEY",
                        "infocode": "10001",
                    }
                ),
                TOOL_PROVIDER_REJECTED,
            ),
            (invalid_json, TOOL_INVALID_RESPONSE),
            (
                _response({"status": "1", "pois": "not-a-list"}),
                TOOL_INVALID_RESPONSE,
            ),
        ]

        for response, expected_code in cases:
            with self.subTest(error_code=expected_code):
                trace = RunTrace(log_events=False)
                with (
                    patch(
                        "app.services.amap_service.get_settings",
                        return_value=_settings(),
                    ),
                    patch(
                        "app.services.amap_service.httpx.get",
                        return_value=response,
                    ),
                    bind_run_trace(trace),
                ):
                    pois = self.service.search_poi_rest("公园", "深圳")

                self.assertEqual(pois, [])
                event = _completed_tool_event(trace)
                self.assertEqual(
                    event["error_code"],
                    expected_code,
                )

    def test_weather_success_preserves_contract_timeout_and_safe_trace(self):
        payload = {
            "status": "1",
            "forecasts": [
                {
                    "casts": [
                        {
                            "date": "2026-08-05",
                            "dayweather": "晴",
                            "nightweather": "多云",
                            "daytemp": "32",
                            "nighttemp": "26",
                            "daywind": "南",
                            "daypower": "3",
                        }
                    ]
                }
            ],
        }
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                return_value=_response(payload),
            ) as request,
            bind_run_trace(trace),
        ):
            weather = self.service.get_weather_rest("深圳")

        self.assertEqual(len(weather), 1)
        self.assertEqual(weather[0].date, "2026-08-05")
        self.assertEqual(weather[0].day_weather, "晴")
        self.assertEqual(weather[0].day_temp, 32)
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs["timeout"], 3.0)
        event = _completed_tool_event(trace)
        self.assertEqual(event["component"], "tool.amap.rest.get_weather")
        self.assertEqual(event["status"], "ok")
        self.assertNotIn("city", event["metadata"])
        self.assertNotIn("params", event["metadata"])

    def test_weather_empty_city_skips_settings_http_and_tool_trace(self):
        trace = RunTrace(log_events=False)
        with (
            patch("app.services.amap_service.get_settings") as settings,
            patch("app.services.amap_service.httpx.get") as request,
            bind_run_trace(trace),
        ):
            weather = self.service.get_weather_rest("")

        self.assertEqual(weather, [])
        settings.assert_not_called()
        request.assert_not_called()
        self.assertEqual(trace.snapshot(), [])

    def test_weather_empty_forecasts_is_success_not_tool_error(self):
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                return_value=_response(
                    {"status": "1", "forecasts": []}
                ),
            ),
            bind_run_trace(trace),
        ):
            weather = self.service.get_weather_rest("深圳")

        self.assertEqual(weather, [])
        event = _completed_tool_event(trace)
        self.assertEqual(event["status"], "ok")
        self.assertEqual(event["metadata"]["outcome"], "success")

    def test_weather_missing_key_is_configuration_error_without_http(self):
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(api_key=""),
            ),
            patch("app.services.amap_service.httpx.get") as request,
            bind_run_trace(trace),
        ):
            weather = self.service.get_weather_rest("深圳")

        self.assertEqual(weather, [])
        request.assert_not_called()
        self.assertEqual(
            _completed_tool_event(trace)["error_code"],
            TOOL_CONFIGURATION_ERROR,
        )

    def test_weather_timeout_is_retryable_without_retrying(self):
        trace = RunTrace(log_events=False)
        timeout = httpx.ReadTimeout(
            "slow",
            request=httpx.Request("GET", "https://restapi.amap.com"),
        )
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                side_effect=timeout,
            ) as request,
            bind_run_trace(trace),
        ):
            weather = self.service.get_weather_rest("深圳")

        self.assertEqual(weather, [])
        request.assert_called_once()
        event = _completed_tool_event(trace)
        self.assertEqual(event["error_code"], TOOL_TIMEOUT)
        self.assertEqual(event["metadata"]["retryable"], True)
        self.assertEqual(event["metadata"]["observed_retries"], 0)

    def test_weather_provider_rejection_and_invalid_shapes_are_distinct(self):
        cases = [
            (
                _response({"status": "0", "info": "INVALID_USER_KEY"}),
                TOOL_PROVIDER_REJECTED,
            ),
            (
                _response({"status": "1", "forecasts": "invalid"}),
                TOOL_INVALID_RESPONSE,
            ),
            (
                _response(
                    {
                        "status": "1",
                        "forecasts": [{"casts": "invalid"}],
                    }
                ),
                TOOL_INVALID_RESPONSE,
            ),
        ]
        for response, expected_code in cases:
            with self.subTest(error_code=expected_code):
                trace = RunTrace(log_events=False)
                with (
                    patch(
                        "app.services.amap_service.get_settings",
                        return_value=_settings(),
                    ),
                    patch(
                        "app.services.amap_service.httpx.get",
                        return_value=response,
                    ),
                    bind_run_trace(trace),
                ):
                    weather = self.service.get_weather_rest("深圳")

                self.assertEqual(weather, [])
                self.assertEqual(
                    _completed_tool_event(trace)["error_code"],
                    expected_code,
                )


class AmapServiceAsyncGatewayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = AmapService(tool_gateway=ToolGateway())

    async def test_photo_success_preserves_contract_timeout_and_safe_trace(self):
        secret_name = "**深圳湾公园（海滨）**"
        payload = {
            "status": "1",
            "pois": [
                {
                    "photos": [
                        {"url": f"https://img.example/{index}.jpg"}
                        for index in range(6)
                    ]
                }
            ],
        }
        client_factory, client = _async_client(
            response=_response(payload),
        )
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.AsyncClient",
                client_factory,
            ),
            bind_run_trace(trace),
        ):
            photos = await self.service.get_photos_by_name(
                secret_name,
                "深圳",
            )

        self.assertEqual(len(photos), 5)
        self.assertEqual(photos[0], "https://img.example/0.jpg")
        client_factory.assert_called_once_with(timeout=10.0)
        client.get.assert_awaited_once()
        params = client.get.await_args.kwargs["params"]
        self.assertEqual(params["keywords"], "深圳湾公园 海滨")
        self.assertEqual(params["city"], "深圳")
        self.assertEqual(params["citylimit"], "true")
        event = _completed_tool_event(trace)
        self.assertEqual(
            event["component"],
            "tool.amap.rest.get_poi_photos",
        )
        self.assertEqual(event["status"], "ok")
        self.assertNotIn("keywords", event["metadata"])
        self.assertNotIn("city", event["metadata"])

    async def test_photo_dict_shape_and_empty_result_are_success(self):
        cases = [
            (
                {"status": "1", "pois": [{"photos": {"url": "one"}}]},
                ["one"],
            ),
            ({"status": "1", "pois": []}, []),
        ]
        for payload, expected in cases:
            with self.subTest(expected=expected):
                trace = RunTrace(log_events=False)
                client_factory, _client = _async_client(
                    response=_response(payload),
                )
                with (
                    patch(
                        "app.services.amap_service.get_settings",
                        return_value=_settings(),
                    ),
                    patch(
                        "app.services.amap_service.httpx.AsyncClient",
                        client_factory,
                    ),
                    bind_run_trace(trace),
                ):
                    photos = await self.service.get_photos_by_name("公园")

                self.assertEqual(photos, expected)
                self.assertEqual(_completed_tool_event(trace)["status"], "ok")

    async def test_empty_name_skips_settings_http_and_tool_trace(self):
        trace = RunTrace(log_events=False)
        with (
            patch("app.services.amap_service.get_settings") as settings,
            patch("app.services.amap_service.httpx.AsyncClient") as client,
            bind_run_trace(trace),
        ):
            photos = await self.service.get_photos_by_name("***（ ）")

        self.assertEqual(photos, [])
        settings.assert_not_called()
        client.assert_not_called()
        self.assertEqual(trace.snapshot(), [])

    async def test_photo_missing_key_is_configuration_error_without_http(self):
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(api_key=""),
            ),
            patch("app.services.amap_service.httpx.AsyncClient") as client,
            patch("builtins.print") as printed,
            bind_run_trace(trace),
        ):
            photos = await self.service.get_photos_by_name(
                "秘密地点",
                "秘密城市",
            )

        self.assertEqual(photos, [])
        client.assert_not_called()
        event = _completed_tool_event(trace)
        self.assertEqual(event["error_code"], TOOL_CONFIGURATION_ERROR)
        output = " ".join(str(call) for call in printed.call_args_list)
        evidence = f"{output} {trace.snapshot()}"
        self.assertNotIn("秘密地点", evidence)
        self.assertNotIn("秘密城市", evidence)
        self.assertNotIn("test-amap-key", evidence)

    async def test_photo_timeout_is_retryable_without_retrying(self):
        timeout = httpx.ReadTimeout(
            "slow",
            request=httpx.Request("GET", "https://restapi.amap.com"),
        )
        client_factory, client = _async_client(side_effect=timeout)
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.AsyncClient",
                client_factory,
            ),
            bind_run_trace(trace),
        ):
            photos = await self.service.get_photos_by_name("公园")

        self.assertEqual(photos, [])
        client.get.assert_awaited_once()
        event = _completed_tool_event(trace)
        self.assertEqual(event["error_code"], TOOL_TIMEOUT)
        self.assertEqual(event["metadata"]["retryable"], True)
        self.assertEqual(event["metadata"]["observed_retries"], 0)

    async def test_photo_http_status_retryability_is_stable(self):
        for status_code, expected_retryable in ((503, True), (400, False)):
            with self.subTest(status_code=status_code):
                request = httpx.Request(
                    "GET",
                    "https://restapi.amap.com/v3/place/text",
                )
                response = httpx.Response(status_code, request=request)
                failure = httpx.HTTPStatusError(
                    "http failure",
                    request=request,
                    response=response,
                )
                mocked_response = Mock()
                mocked_response.raise_for_status.side_effect = failure
                client_factory, client = _async_client(
                    response=mocked_response,
                )
                trace = RunTrace(log_events=False)
                with (
                    patch(
                        "app.services.amap_service.get_settings",
                        return_value=_settings(),
                    ),
                    patch(
                        "app.services.amap_service.httpx.AsyncClient",
                        client_factory,
                    ),
                    bind_run_trace(trace),
                ):
                    photos = await self.service.get_photos_by_name("公园")

                self.assertEqual(photos, [])
                client.get.assert_awaited_once()
                event = _completed_tool_event(trace)
                self.assertEqual(event["error_code"], TOOL_UNAVAILABLE)
                self.assertEqual(
                    event["metadata"]["retryable"],
                    expected_retryable,
                )

    async def test_photo_provider_rejection_and_invalid_shapes_are_distinct(self):
        invalid_json = _response({"status": "1"})
        invalid_json.json.side_effect = ValueError("invalid json")
        cases = [
            (
                _response({"status": "0", "info": "secret provider text"}),
                TOOL_PROVIDER_REJECTED,
            ),
            (invalid_json, TOOL_INVALID_RESPONSE),
            (
                _response({"status": "1", "pois": "invalid"}),
                TOOL_INVALID_RESPONSE,
            ),
            (
                _response({"status": "1", "pois": ["invalid"]}),
                TOOL_INVALID_RESPONSE,
            ),
            (
                _response(
                    {"status": "1", "pois": [{"photos": "invalid"}]}
                ),
                TOOL_INVALID_RESPONSE,
            ),
        ]
        for response, expected_code in cases:
            with self.subTest(error_code=expected_code):
                client_factory, _client = _async_client(response=response)
                trace = RunTrace(log_events=False)
                with (
                    patch(
                        "app.services.amap_service.get_settings",
                        return_value=_settings(),
                    ),
                    patch(
                        "app.services.amap_service.httpx.AsyncClient",
                        client_factory,
                    ),
                    bind_run_trace(trace),
                ):
                    photos = await self.service.get_photos_by_name("秘密地点")

                self.assertEqual(photos, [])
                self.assertEqual(
                    _completed_tool_event(trace)["error_code"],
                    expected_code,
                )


class AmapServiceReverseGatewayTests(unittest.TestCase):
    def setUp(self):
        self.service = AmapService(tool_gateway=ToolGateway())

    def test_reverse_geocode_success_preserves_contract_timeout_and_safe_trace(self):
        payload = {
            "status": "1",
            "regeocode": {
                "formatted_address": "广东省深圳市南山区",
                "addressComponent": {
                    "province": "广东省",
                    "city": [],
                    "district": "南山区",
                    "adcode": "440305",
                },
            },
        }
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                return_value=_response(payload),
            ) as request,
            bind_run_trace(trace),
        ):
            location = self.service.reverse_geocode(113.95, 22.49)

        self.assertEqual(location["city"], "广东省")
        self.assertEqual(location["district"], "南山区")
        self.assertEqual(location["adcode"], "440305")
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs["timeout"], 8.0)
        self.assertEqual(
            request.call_args.kwargs["params"]["location"],
            "113.95,22.49",
        )
        event = _completed_tool_event(trace)
        self.assertEqual(
            event["component"],
            "tool.amap.rest.reverse_geocode",
        )
        self.assertEqual(event["status"], "ok")
        self.assertNotIn("location", event["metadata"])
        self.assertNotIn("params", event["metadata"])

    def test_reverse_geocode_empty_payload_preserves_structured_success(self):
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                return_value=_response(
                    {"status": "1", "regeocode": {}}
                ),
            ),
            bind_run_trace(trace),
        ):
            location = self.service.reverse_geocode(113.95, 22.49)

        self.assertEqual(
            location,
            {
                "formatted_address": "",
                "province": "",
                "city": "",
                "district": "",
                "adcode": "",
            },
        )
        self.assertEqual(_completed_tool_event(trace)["status"], "ok")

    def test_reverse_geocode_missing_key_is_configuration_error(self):
        trace = RunTrace(log_events=False)
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(api_key=""),
            ),
            patch("app.services.amap_service.httpx.get") as request,
            bind_run_trace(trace),
        ):
            location = self.service.reverse_geocode(113.95, 22.49)

        self.assertEqual(location, {})
        request.assert_not_called()
        self.assertEqual(
            _completed_tool_event(trace)["error_code"],
            TOOL_CONFIGURATION_ERROR,
        )

    def test_reverse_geocode_timeout_is_retryable_without_retrying(self):
        trace = RunTrace(log_events=False)
        timeout = httpx.ConnectTimeout(
            "slow",
            request=httpx.Request("GET", "https://restapi.amap.com"),
        )
        with (
            patch(
                "app.services.amap_service.get_settings",
                return_value=_settings(),
            ),
            patch(
                "app.services.amap_service.httpx.get",
                side_effect=timeout,
            ) as request,
            bind_run_trace(trace),
        ):
            location = self.service.reverse_geocode(113.95, 22.49)

        self.assertEqual(location, {})
        request.assert_called_once()
        event = _completed_tool_event(trace)
        self.assertEqual(event["error_code"], TOOL_TIMEOUT)
        self.assertEqual(event["metadata"]["retryable"], True)
        self.assertEqual(event["metadata"]["observed_retries"], 0)

    def test_reverse_geocode_provider_rejection_and_invalid_shapes_are_distinct(self):
        cases = [
            (
                _response({"status": "0", "info": "INVALID_USER_KEY"}),
                TOOL_PROVIDER_REJECTED,
            ),
            (
                _response({"status": "1", "regeocode": "invalid"}),
                TOOL_INVALID_RESPONSE,
            ),
            (
                _response(
                    {
                        "status": "1",
                        "regeocode": {
                            "addressComponent": "invalid",
                        },
                    }
                ),
                TOOL_INVALID_RESPONSE,
            ),
        ]
        for response, expected_code in cases:
            with self.subTest(error_code=expected_code):
                trace = RunTrace(log_events=False)
                with (
                    patch(
                        "app.services.amap_service.get_settings",
                        return_value=_settings(),
                    ),
                    patch(
                        "app.services.amap_service.httpx.get",
                        return_value=response,
                    ),
                    bind_run_trace(trace),
                ):
                    location = self.service.reverse_geocode(
                        113.95,
                        22.49,
                    )

                self.assertEqual(location, {})
                self.assertEqual(
                    _completed_tool_event(trace)["error_code"],
                    expected_code,
                )


class _FakeMCPClient:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []
        self.async_calls = []
        self.error = None
        self.close_count = 0
        self.tools = (
            MCPToolInfo(
                name="maps_text_search",
                description="search",
                input_schema={"type": "object"},
            ),
            MCPToolInfo(
                name="maps_weather",
                description="weather",
                input_schema={"type": "object"},
            ),
        )

    def list_tools(self):
        return self.tools

    async def list_tools_async(self):
        return self.tools

    def call_tool_text(self, name, arguments, *, timeout_seconds):
        self.calls.append((name, arguments, timeout_seconds))
        if self.error is not None:
            raise self.error
        return self.responses.get(name, '{}')

    async def call_tool_text_async(
        self,
        name,
        arguments,
        *,
        timeout_seconds,
    ):
        self.async_calls.append((name, arguments, timeout_seconds))
        if self.error is not None:
            raise self.error
        return self.responses.get(name, '{}')

    def close(self):
        self.close_count += 1


class AmapServiceMCPGatewayTests(unittest.TestCase):
    def test_global_mcp_client_has_separate_cold_start_budget(self):
        import app.services.amap_service as module

        client = Mock()
        with (
            patch.object(module, "_amap_mcp_client", None),
            patch.object(module, "get_settings", return_value=_settings()),
            patch.object(
                module,
                "MCPClientAdapter",
                return_value=client,
            ) as factory,
        ):
            created = module.get_amap_mcp_client()

        self.assertIs(created, client)
        self.assertEqual(
            factory.call_args.kwargs["init_timeout_seconds"],
            90.0,
        )
        self.assertEqual(
            factory.call_args.kwargs["discovery_timeout_seconds"],
            20.0,
        )

    def test_five_mcp_methods_preserve_contracts_and_native_timeouts(self):
        client = _FakeMCPClient(
            {
                "maps_text_search": (
                    '{"pois":[{"id":"p1","name":"公园",'
                    '"location":"113.95,22.49","tel":["123"]}]}'
                ),
                "maps_weather": (
                    '{"forecasts":[{"casts":[{"date":"2026-08-08",'
                    '"dayweather":"晴","nightweather":"多云",'
                    '"daytemp":"31","nighttemp":"25"}]}]}'
                ),
                "maps_direction_driving_by_address": (
                    '{"route":{"paths":[{"distance":"1200",'
                    '"duration":"600","strategy":"推荐路线"}]}}'
                ),
                "maps_geo": '{"geocodes":[{"location":"113,22"}]}',
                "maps_search_detail": '{"id":"p1","name":"公园"}',
            }
        )
        service = AmapService(
            tool_gateway=ToolGateway(),
            mcp_client=client,
        )

        pois = service.search_poi("公园", "深圳")
        weather = service.get_weather("深圳")
        route = service.plan_route("甲地", "乙地", route_type="driving")
        location = service.geocode("甲地", "深圳")
        detail = service.get_poi_detail("p1")

        self.assertEqual(pois[0].name, "公园")
        self.assertEqual(pois[0].tel, "123")
        self.assertEqual(weather[0].day_weather, "晴")
        self.assertEqual(route["distance"], 1200.0)
        self.assertEqual(route["duration"], 600)
        self.assertEqual((location.longitude, location.latitude), (113,22))
        self.assertEqual(detail["id"], "p1")
        self.assertEqual(
            [(name, timeout) for name, _, timeout in client.calls],
            [
                ("maps_text_search", 30.0),
                ("maps_weather", 30.0),
                ("maps_direction_driving_by_address", 45.0),
                ("maps_geo", 12.0),
                ("maps_search_detail", 30.0),
            ],
        )

    def test_coordinate_route_returns_strict_provider_fact(self):
        client = _FakeMCPClient(
            {
                "maps_direction_walking_by_coordinates": (
                    '{"route":{"paths":[{"distance":"1200",'
                    '"duration":"600"}]}}'
                ),
            }
        )
        service = AmapService(tool_gateway=ToolGateway(), mcp_client=client)

        result = service.plan_route_by_coordinates(
            113.9,
            22.5,
            113.91,
            22.51,
        )

        self.assertTrue(result.success)
        self.assertEqual(
            result.data,
            {"distance_m": 1200, "duration_seconds": 600},
        )
        self.assertEqual(
            client.calls,
            [
                (
                    "maps_direction_walking_by_coordinates",
                    {
                        "origin": "113.900000,22.500000",
                        "destination": "113.910000,22.510000",
                    },
                    45.0,
                )
            ],
        )

    def test_coordinate_route_rejects_empty_or_zero_provider_fact(self):
        for response in (
            '{"route":{"paths":[]}}',
            '{"route":{"paths":[{"distance":"0","duration":"1"}]}}',
            '{"route":{"paths":[{"distance":"1"}]}}',
        ):
            with self.subTest(response=response):
                service = AmapService(
                    tool_gateway=ToolGateway(),
                    mcp_client=_FakeMCPClient(
                        {"maps_direction_walking_by_coordinates": response}
                    ),
                )
                result = service.plan_route_by_coordinates(
                    113.9,
                    22.5,
                    113.91,
                    22.51,
                )
                self.assertFalse(result.success)
                self.assertEqual(result.error_code, TOOL_INVALID_RESPONSE)

    def test_coordinate_route_rejects_invalid_input_before_mcp(self):
        client = _FakeMCPClient()
        service = AmapService(tool_gateway=ToolGateway(), mcp_client=client)

        for coordinates in (
            (0, 0, 113.91, 22.51),
            (113.9, 22.5, 181, 22.51),
            (113.9, 22.5, float("nan"), 22.51),
        ):
            with self.subTest(coordinates=coordinates):
                with self.assertRaises(ValueError):
                    service.plan_route_by_coordinates(*coordinates)
        self.assertEqual(client.calls, [])

    def test_mcp_text_search_without_coordinates_preserves_public_shape(self):
        payload = (
            '{"pois":[{"id":"p1","name":"深圳湾公园",'
            '"address":"滨海大道","typecode":"110101",'
            '"cityname":"深圳市","adname":"南山区",'
            '"adcode":"440305","biz_ext":{'
            '"rating":"4.6","cost":"95.5"}}]}'
        )

        pois = AmapService._parse_mcp_pois(payload)

        self.assertEqual(len(pois), 1)
        self.assertEqual(pois[0].type, "110101")
        self.assertEqual(pois[0].location.longitude, 0.0)
        self.assertEqual(pois[0].location.latitude, 0.0)
        self.assertEqual(pois[0].city, "深圳市")
        self.assertEqual(pois[0].district, "南山区")
        self.assertEqual(pois[0].adcode, "440305")
        self.assertEqual(pois[0].rating, "4.6")
        self.assertEqual(pois[0].average_cost, 95.5)

    def test_invalid_mcp_payload_is_traced_and_publicly_degraded(self):
        client = _FakeMCPClient({"maps_text_search": "not-json"})
        service = AmapService(
            tool_gateway=ToolGateway(),
            mcp_client=client,
        )
        trace = RunTrace(log_events=False)

        with bind_run_trace(trace):
            result = service.search_poi("private-keyword", "private-city")

        self.assertEqual(result, [])
        event = _completed_tool_event(trace)
        self.assertEqual(event["component"], "tool.amap.mcp.search_poi")
        self.assertEqual(event["error_code"], TOOL_INVALID_RESPONSE)
        self.assertNotIn("private-keyword", str(event))
        self.assertNotIn("private-city", str(event))

    def test_mcp_failure_keeps_stable_code_and_public_fallback(self):
        client = _FakeMCPClient()
        client.error = ToolOperationError(TOOL_TIMEOUT, retryable=True)
        service = AmapService(
            tool_gateway=ToolGateway(),
            mcp_client=client,
        )
        trace = RunTrace(log_events=False)

        with bind_run_trace(trace):
            result = service.get_weather("深圳")

        self.assertEqual(result, [])
        self.assertEqual(
            _completed_tool_event(trace)["error_code"],
            TOOL_TIMEOUT,
        )

    def test_agent_tool_uses_existing_amap_prompt_contract_and_gateway(self):
        client = _FakeMCPClient(
            {"maps_text_search": '{"pois":[]}'},
        )
        service = AmapService(
            tool_gateway=ToolGateway(),
            mcp_client=client,
        )
        tool = service.get_agent_tool()

        result = tool.run(
            {
                "action": "call_tool",
                "tool_name": "maps_text_search",
                "arguments": {"keywords": "公园", "city": "深圳"},
            }
        )

        self.assertEqual(tool.name, "amap")
        self.assertFalse(tool.expandable)
        self.assertEqual(result, '{"pois":[]}')
        self.assertEqual(client.calls[0][2], 30.0)
        with self.assertRaises(ToolOperationError) as captured:
            tool.run(
                {
                    "action": "call_tool",
                    "tool_name": "unknown",
                    "arguments": {},
                }
            )
        self.assertEqual(captured.exception.error_code, TOOL_INVALID_RESPONSE)

    def test_agent_tool_captures_structured_pois_without_second_call(self):
        client = _FakeMCPClient(
            {
                "maps_text_search": (
                    '{"pois":[{"id":"poi-1","name":"深圳湾公园",'
                    '"type":"公园","address":"滨海大道",'
                    '"location":"113.95,22.49"}]}'
                )
            },
        )
        service = AmapService(tool_gateway=ToolGateway(), mcp_client=client)
        collector = AgentPOIEvidenceCollector()

        with bind_poi_evidence_capture(collector, category="venue"):
            result = service.get_agent_tool().run(
                {
                    "action": "call_tool",
                    "tool_name": "maps_text_search",
                    "arguments": {"keywords": "公园", "city": "深圳"},
                }
            )

        records = collector.snapshot()
        self.assertIn("深圳湾公园", result)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0].parsed)
        self.assertEqual(records[0].pois[0].id, "poi-1")

    def test_agent_text_search_uses_lossless_search_mcp_client(self):
        legacy_client = _FakeMCPClient()
        search_client = _FakeMCPClient(
            {
                "maps_text_search": (
                    '{"pois":[{"id":"poi-1","name":"测试影城",'
                    '"type":"体育休闲服务;影剧院;电影院",'
                    '"address":"测试路1号",'
                    '"location":"118.8,32.0"}]}'
                )
            }
        )
        service = AmapService(
            tool_gateway=ToolGateway(),
            mcp_client=legacy_client,
            search_mcp_client=search_client,
        )
        collector = AgentPOIEvidenceCollector()

        with bind_poi_evidence_capture(collector, category="venue"):
            service.get_agent_tool().run(
                {
                    "action": "call_tool",
                    "tool_name": "maps_text_search",
                    "arguments": {"keywords": "电影院", "city": "南京"},
                }
            )

        self.assertEqual(legacy_client.calls, [])
        self.assertEqual(
            [call[0] for call in search_client.calls],
            ["maps_text_search"],
        )
        self.assertEqual(len(collector.snapshot()[0].pois), 1)
        self.assertEqual(
            collector.snapshot()[0].pois[0].location.longitude,
            118.8,
        )

    def test_agent_tool_enriches_identity_only_search_via_mcp_detail(self):
        client = _FakeMCPClient(
            {
                "maps_text_search": (
                    '{"pois":[{"id":"poi-1","name":"深圳湾公园",'
                    '"address":"滨海大道","typecode":"110101"}]}'
                ),
                "maps_search_detail": (
                    '{"id":"poi-1","name":"深圳湾公园",'
                    '"address":"滨海大道","type":"风景名胜;公园",'
                    '"location":"113.95,22.49","city":"深圳市"}'
                ),
            },
        )
        client.tools = (
            *client.tools,
            MCPToolInfo(
                name="maps_search_detail",
                description="detail",
                input_schema={"type": "object"},
            ),
        )
        service = AmapService(tool_gateway=ToolGateway(), mcp_client=client)
        collector = AgentPOIEvidenceCollector()

        with bind_poi_evidence_capture(collector, category="venue"):
            service.get_agent_tool().run(
                {
                    "action": "call_tool",
                    "tool_name": "maps_text_search",
                    "arguments": {"keywords": "公园", "city": "深圳"},
                }
            )

        records = collector.snapshot()
        self.assertEqual(
            [call[0] for call in client.calls],
            ["maps_text_search", "maps_search_detail"],
        )
        self.assertEqual(len(records[0].pois), 1)
        self.assertEqual(records[0].pois[0].type, "风景名胜;公园")
        self.assertEqual(records[0].pois[0].location.longitude, 113.95)
        self.assertEqual(records[0].pois[0].location.latitude, 22.49)

    def test_agent_tool_marks_identity_only_mcp_response_as_empty_evidence(self):
        client = _FakeMCPClient(
            {
                "maps_text_search": (
                    '{"pois":[{"id":"poi-1","name":"深圳湾公园",'
                    '"address":"滨海大道","typecode":"110101"}]}'
                )
            },
        )
        service = AmapService(tool_gateway=ToolGateway(), mcp_client=client)
        collector = AgentPOIEvidenceCollector()

        with bind_poi_evidence_capture(collector, category="venue"):
            service.get_agent_tool().run(
                {
                    "action": "call_tool",
                    "tool_name": "maps_text_search",
                    "arguments": {"keywords": "公园", "city": "深圳"},
                }
            )

        records = collector.snapshot()
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0].parsed)
        self.assertEqual(records[0].pois, ())

    def test_shutdown_closes_shared_client_once_and_clears_singletons(self):
        import app.services.amap_service as module

        client = _FakeMCPClient()
        service = AmapService(mcp_client=client)
        with (
            patch.object(module, "_amap_service", service),
            patch.object(module, "_amap_mcp_client", client),
        ):
            shutdown_amap_service()
            self.assertIsNone(module._amap_service)
            self.assertIsNone(module._amap_mcp_client)

        self.assertEqual(client.close_count, 1)


class AmapServiceMCPAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_methods_use_async_adapter_contract(self):
        client = _FakeMCPClient(
            {
                "maps_search_detail": '{"id":"p1"}',
                "maps_direction_walking_by_address": (
                    '{"route":{"paths":[{"distance":"20",'
                    '"duration":"10"}]}}'
                ),
            }
        )
        service = AmapService(
            tool_gateway=ToolGateway(),
            mcp_client=client,
        )

        detail = await service.get_poi_detail_async("p1")
        route = await service.plan_route_async("甲地", "乙地")

        self.assertEqual(detail["id"], "p1")
        self.assertEqual(route["distance"], 20.0)
        self.assertEqual(
            [call[2] for call in client.async_calls],
            [30.0, 45.0],
        )

    async def test_async_cancellation_is_not_converted_to_empty_fallback(self):
        class BlockingClient(_FakeMCPClient):
            def __init__(self):
                super().__init__()
                self.started = asyncio.Event()
                self.cancelled = False

            async def call_tool_text_async(
                self,
                name,
                arguments,
                *,
                timeout_seconds,
            ):
                self.started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise

        client = BlockingClient()
        service = AmapService(
            tool_gateway=ToolGateway(),
            mcp_client=client,
        )
        task = asyncio.create_task(service.search_poi_async("公园", "深圳"))
        await asyncio.wait_for(client.started.wait(), timeout=0.5)

        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertTrue(client.cancelled)


if __name__ == "__main__":
    unittest.main()
