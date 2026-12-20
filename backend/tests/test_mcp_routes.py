import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.api.routes import map as map_routes
from app.api.routes import poi as poi_routes
from app.models.schemas import Location, POIInfo, RouteRequest, WeatherInfo


class MCPRouteBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_map_routes_await_async_mcp_service_methods(self):
        service = Mock()
        service.search_poi_async = AsyncMock(
            return_value=[
                POIInfo(
                    id="p1",
                    name="公园",
                    type="风景名胜",
                    address="深圳市南山区",
                    location=Location(longitude=113.95, latitude=22.49),
                )
            ]
        )
        service.get_weather_async = AsyncMock(
            return_value=[
                WeatherInfo(
                    date="2026-08-08",
                    day_weather="晴",
                    night_weather="多云",
                    day_temp=31,
                    night_temp=25,
                )
            ]
        )
        service.plan_route_async = AsyncMock(
            return_value={
                "distance": 1200,
                "duration": 600,
                "route_type": "walking",
                "description": "步行路线",
            }
        )

        with patch.object(map_routes, "get_amap_service", return_value=service):
            poi_response = await map_routes.search_poi("公园", "深圳", True)
            weather_response = await map_routes.get_weather("深圳")
            route_response = await map_routes.plan_route(
                RouteRequest(
                    origin_address="甲地",
                    destination_address="乙地",
                    route_type="walking",
                )
            )

        self.assertEqual(poi_response.data[0].id, "p1")
        self.assertEqual(weather_response.data[0].day_weather, "晴")
        self.assertEqual(route_response.data.distance, 1200)
        service.search_poi_async.assert_awaited_once_with("公园", "深圳", True)
        service.get_weather_async.assert_awaited_once_with("深圳")
        service.plan_route_async.assert_awaited_once()

    async def test_health_uses_public_async_discovery_count(self):
        service = Mock()
        service.get_mcp_tool_count_async = AsyncMock(return_value=12)

        with patch.object(map_routes, "get_amap_service", return_value=service):
            response = await map_routes.health_check()

        self.assertEqual(response["mcp_tools_count"], 12)
        service.get_mcp_tool_count_async.assert_awaited_once_with()

    async def test_poi_routes_await_async_mcp_service_methods(self):
        service = Mock()
        service.get_poi_detail_async = AsyncMock(return_value={"id": "p1"})
        service.search_poi_async = AsyncMock(return_value=[])

        with patch.object(poi_routes, "get_amap_service", return_value=service):
            detail = await poi_routes.get_poi_detail("p1")
            search = await poi_routes.search_poi("公园", "深圳")

        self.assertEqual(detail.data["id"], "p1")
        self.assertEqual(search["data"], [])
        service.get_poi_detail_async.assert_awaited_once_with("p1")
        service.search_poi_async.assert_awaited_once_with("公园", "深圳")


if __name__ == "__main__":
    unittest.main()
