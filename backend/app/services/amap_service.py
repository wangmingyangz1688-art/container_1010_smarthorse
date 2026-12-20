"""高德地图MCP服务封装 - 提供POI搜索、天气查询、路线规划、图片获取"""

from pathlib import Path
import sys
from typing import List, Dict, Any, Optional, Callable
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from hello_agents.tools.base import Tool, ToolParameter
from ..config import get_settings
from ..domain.place_evidence import place_coordinates_valid
from ..models.schemas import Location, POIInfo, WeatherInfo
import json
import math
import os
import re
import threading
import httpx

from .mcp_client import MCPClientAdapter, MCPToolInfo
from .poi_evidence_capture import capture_agent_poi_response
from .tool_gateway import (
    TOOL_CONFIGURATION_ERROR,
    TOOL_DETAIL_CONFIG_MISSING,
    TOOL_DETAIL_INVALID_JSON,
    TOOL_DETAIL_INVALID_SCHEMA,
    TOOL_DETAIL_PROVIDER_REJECTED,
    TOOL_INVALID_RESPONSE,
    TOOL_PROVIDER_REJECTED,
    TOOL_TIMEOUT,
    TOOL_UNAVAILABLE,
    ToolCall,
    ToolGateway,
    ToolOperationError,
    ToolPolicy,
    ToolResult,
    classify_transport_exception,
    get_tool_gateway,
)


# 全局 MCP 客户端实例
_amap_mcp_client = None
_mcp_client_lock = threading.Lock()
AMAP_MCP_SERVER_PACKAGE = os.getenv(
    "AMAP_MCP_SERVER_PACKAGE",
    "amap-mcp-server==0.1.11",
)
AMAP_MCP_INIT_TIMEOUT_SECONDS = 90.0
AMAP_MCP_DISCOVERY_TIMEOUT_SECONDS = 20.0
AMAP_MCP_EVIDENCE_DETAIL_LIMIT = 4
AMAP_MCP_EVIDENCE_DETAIL_TIMEOUT_SECONDS = 3.0
AMAP_SEARCH_MCP_SERVER_MODULE = "app.mcp_servers.amap_search_server"
AMAP_SEARCH_MCP_SERVER_NAME = "smart-horse-amap-search"
AMAP_SEARCH_MCP_INIT_TIMEOUT_SECONDS = 20.0
AMAP_SEARCH_MCP_DISCOVERY_TIMEOUT_SECONDS = 5.0
_BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _safe_poi_text(value: Any) -> Optional[str]:
    """2026-06-05: 清洗高德 POI 字段，兼容 tel/address 等字段返回数组导致 Pydantic 校验失败。"""
    if value is None:
        return None
    if isinstance(value, list):
        return ",".join(str(item) for item in value if item)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    text = str(value).strip()
    return text or None


def _safe_positive_float(value: Any) -> Optional[float]:
    """Parse optional provider prices without treating [] or zero as facts."""

    if value is None or isinstance(value, (list, dict)):
        return None
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return round(parsed, 2)


def get_amap_mcp_client() -> MCPClientAdapter:
    """获取共享的项目自有高德 MCP 客户端（线程安全单例）。"""
    global _amap_mcp_client

    if _amap_mcp_client is None:
        with _mcp_client_lock:
            if _amap_mcp_client is None:
                settings = get_settings()
                if not settings.amap_api_key:
                    raise ToolOperationError(
                        TOOL_CONFIGURATION_ERROR,
                        retryable=False,
                    )
                _amap_mcp_client = MCPClientAdapter(
                    tool_name="amap-mcp-server",
                    from_package=AMAP_MCP_SERVER_PACKAGE,
                    init_timeout_seconds=AMAP_MCP_INIT_TIMEOUT_SECONDS,
                    discovery_timeout_seconds=(
                        AMAP_MCP_DISCOVERY_TIMEOUT_SECONDS
                    ),
                    env={
                        "AMAP_MAPS_API_KEY": settings.amap_api_key,
                    },
                )
    return _amap_mcp_client


def create_amap_search_mcp_client(api_key: str) -> MCPClientAdapter:
    """Create the project-owned MCP client that preserves Amap POI fields."""

    clean_api_key = str(api_key or "").strip()
    if not clean_api_key:
        raise ToolOperationError(
            TOOL_CONFIGURATION_ERROR,
            retryable=False,
        )

    child_env = {"AMAP_MAPS_API_KEY": clean_api_key}
    for variable in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        value = os.getenv(variable)
        if value:
            child_env[variable] = value

    def client_factory() -> Client:
        transport = StdioTransport(
            command=sys.executable,
            args=["-m", AMAP_SEARCH_MCP_SERVER_MODULE],
            env=child_env,
            cwd=str(_BACKEND_ROOT),
            keep_alive=True,
        )
        return Client(
            transport,
            timeout=AMAP_SEARCH_MCP_INIT_TIMEOUT_SECONDS,
            init_timeout=AMAP_SEARCH_MCP_INIT_TIMEOUT_SECONDS,
        )

    return MCPClientAdapter(
        tool_name=AMAP_SEARCH_MCP_SERVER_NAME,
        client_factory=client_factory,
        init_timeout_seconds=AMAP_SEARCH_MCP_INIT_TIMEOUT_SECONDS,
        discovery_timeout_seconds=AMAP_SEARCH_MCP_DISCOVERY_TIMEOUT_SECONDS,
    )


class AmapAgentTool(Tool):
    """HelloAgents-compatible façade backed by the project MCP boundary."""

    def __init__(
        self,
        service: "AmapService",
        available_tools: tuple[MCPToolInfo, ...],
    ) -> None:
        super().__init__(
            name="amap",
            description="高德地图服务，支持 POI、天气和路线等查询",
            expandable=False,
        )
        self._service = service
        self._available_tool_names = frozenset(
            tool.name for tool in available_tools
        )

    def get_parameters(self) -> List[ToolParameter]:
        return [
            ToolParameter(
                name="action",
                type="string",
                description="固定为 call_tool",
                required=True,
            ),
            ToolParameter(
                name="tool_name",
                type="string",
                description="要调用的高德 MCP 工具名",
                required=True,
            ),
            ToolParameter(
                name="arguments",
                type="object",
                description="传给 MCP 工具的参数对象",
                required=True,
            ),
        ]

    def run(self, parameters: Dict[str, Any]) -> str:
        action = str(parameters.get("action", "")).strip().lower()
        tool_name = str(parameters.get("tool_name", "")).strip()
        arguments = parameters.get("arguments")
        if (
            action != "call_tool"
            or tool_name not in self._available_tool_names
            or not isinstance(arguments, dict)
        ):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        response = self._service.call_mcp_tool_text(
            tool_name,
            arguments,
            operation=f"agent_{tool_name}",
        )
        if tool_name == "maps_text_search":
            try:
                pois = tuple(self._service._parse_mcp_pois(response))
            except ToolOperationError:
                capture_agent_poi_response(
                    keyword=str(arguments.get("keywords") or ""),
                    parsed=False,
                )
            else:
                evidence_pois = self._service.complete_agent_search_pois(
                    pois,
                    detail_available=(
                        "maps_search_detail"
                        in self._available_tool_names
                    ),
                )
                capture_agent_poi_response(
                    keyword=str(arguments.get("keywords") or ""),
                    parsed=True,
                    pois=evidence_pois,
                )
        return response


class AmapService:
    """高德地图服务封装类"""

    def __init__(
        self,
        tool_gateway: Optional[ToolGateway] = None,
        mcp_client: Optional[MCPClientAdapter] = None,
        search_mcp_client: Optional[MCPClientAdapter] = None,
    ):
        # 2026-06-05: MCP 改为懒加载，极速模式只走高德 REST，避免初始化 uvx/MCP 拖慢首个请求
        self._mcp_client = mcp_client
        # Explicit integrations that inject one MCP client retain the legacy
        # single-client contract. Production lazily starts the project-owned,
        # lossless search MCP process only when text search is first used.
        self._search_mcp_client = (
            search_mcp_client
            if search_mcp_client is not None
            else mcp_client
        )
        self._tool_gateway = tool_gateway or get_tool_gateway()

    @property
    def mcp_client(self) -> MCPClientAdapter:
        """2026-06-05: 仅在深度 Agent 模式需要 MCP 工具时初始化，快速模式不触发。"""
        if self._mcp_client is None:
            self._mcp_client = get_amap_mcp_client()
        return self._mcp_client

    @property
    def search_mcp_client(self) -> MCPClientAdapter:
        """Return the project-owned lossless Amap text-search MCP client."""

        if self._search_mcp_client is None:
            settings = get_settings()
            self._search_mcp_client = create_amap_search_mcp_client(
                settings.amap_api_key,
            )
        return self._search_mcp_client

    def _mcp_client_for_tool(self, tool_name: str) -> MCPClientAdapter:
        if tool_name == "maps_text_search":
            return self.search_mcp_client
        return self.mcp_client

    def get_mcp_tool_count(self) -> int:
        return len(self.mcp_client.list_tools())

    async def get_mcp_tool_count_async(self) -> int:
        return len(await self.mcp_client.list_tools_async())

    def close(self) -> None:
        clients = []
        for client in (self._mcp_client, self._search_mcp_client):
            if client is not None and all(
                client is not item for item in clients
            ):
                clients.append(client)
        first_error: Optional[BaseException] = None
        for client in clients:
            try:
                client.close()
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    def get_agent_tool(self) -> AmapAgentTool:
        """Build the single `amap` tool expected by existing Agent prompts."""
        tools = self.mcp_client.list_tools()
        return AmapAgentTool(self, tools)

    def call_mcp_tool_text(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        operation: str,
        timeout_seconds: float = 30.0,
    ) -> str:
        """Execute an Agent-selected MCP tool through the typed Gateway."""
        result = self._mcp_gateway_execute(
            operation=operation,
            tool_name=tool_name,
            arguments=arguments,
            timeout_seconds=timeout_seconds,
            parser=lambda text: text,
        )
        if result.success:
            return result.data or ""
        raise ToolOperationError(
            result.error_code or TOOL_UNAVAILABLE,
            retryable=result.retryable,
        )

    def _mcp_gateway_execute(
        self,
        *,
        operation: str,
        tool_name: str,
        arguments: Dict[str, Any],
        timeout_seconds: float,
        parser: Callable[[str], Any],
    ):
        return self._tool_gateway.execute(
            ToolCall(
                provider="amap",
                transport="mcp",
                operation=operation,
            ),
            ToolPolicy(timeout_seconds=timeout_seconds),
            lambda applied_timeout: parser(
                self._mcp_client_for_tool(tool_name).call_tool_text(
                    tool_name,
                    arguments,
                    timeout_seconds=applied_timeout,
                )
            ),
        )

    async def _mcp_gateway_execute_async(
        self,
        *,
        operation: str,
        tool_name: str,
        arguments: Dict[str, Any],
        timeout_seconds: float,
        parser: Callable[[str], Any],
    ):
        async def execute(applied_timeout: float):
            text = await self._mcp_client_for_tool(
                tool_name
            ).call_tool_text_async(
                tool_name,
                arguments,
                timeout_seconds=applied_timeout,
            )
            return parser(text)

        return await self._tool_gateway.execute_async(
            ToolCall(
                provider="amap",
                transport="mcp",
                operation=operation,
            ),
            ToolPolicy(timeout_seconds=timeout_seconds),
            execute,
        )

    @staticmethod
    def _log_mcp_failure(operation: str, error_code: Optional[str]) -> None:
        level = (
            "WARN"
            if error_code in {
                TOOL_CONFIGURATION_ERROR,
                TOOL_PROVIDER_REJECTED,
            }
            else "ERR"
        )
        print(f"[{level}] 高德 MCP {operation} 失败: {error_code}")

    # ------------------------------------------------------------------
    # POI 搜索
    # ------------------------------------------------------------------

    def search_poi(self, keywords: str, city: str, citylimit: bool = True, *, raise_on_error: bool = False) -> List[POIInfo]:
        """搜索 POI（兴趣点）"""
        arguments = {
            "keywords": keywords,
            "city": city,
            "citylimit": str(citylimit).lower(),
        }
        result = self._mcp_gateway_execute(
            operation="search_poi",
            tool_name="maps_text_search",
            arguments=arguments,
            timeout_seconds=12.0 if raise_on_error else 30.0,
            parser=self._parse_mcp_pois,
        )
        if result.success:
            return result.data or []
        if raise_on_error:
            from .planning_decisions import PlanningServiceError
            raise PlanningServiceError("search_" + str(result.error_code), "地图候选查询服务未返回有效结果", result.retryable)
        self._log_mcp_failure("POI 搜索", result.error_code)
        return []

    async def search_poi_async(
        self,
        keywords: str,
        city: str,
        citylimit: bool = True,
    ) -> List[POIInfo]:
        arguments = {
            "keywords": keywords,
            "city": city,
            "citylimit": str(citylimit).lower(),
        }
        result = await self._mcp_gateway_execute_async(
            operation="search_poi",
            tool_name="maps_text_search",
            arguments=arguments,
            timeout_seconds=30.0,
            parser=self._parse_mcp_pois,
        )
        if result.success:
            return result.data or []
        self._log_mcp_failure("POI 搜索", result.error_code)
        return []

    @staticmethod
    def _parse_mcp_pois(result: str) -> List[POIInfo]:
        json_match = re.search(r'(\[.*\]|\{.*\})', result, re.DOTALL)
        if not json_match:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        try:
            data = json.loads(json_match.group())
        except (TypeError, ValueError) as exc:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            ) from exc

        if isinstance(data, dict):
            if data.get("error") or str(data.get("status", "1")) == "0":
                raise ToolOperationError(TOOL_PROVIDER_REJECTED, retryable=False)
            poi_list = data.get(
                "pois",
                data.get("results", data.get("data", [])),
            )
            if not isinstance(poi_list, list):
                poi_list = [data]
        elif isinstance(data, list):
            poi_list = data
        else:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )

        pois = []
        for item in poi_list:
            if not isinstance(item, dict):
                continue
            try:
                biz_ext = (
                    item.get("biz_ext")
                    if isinstance(item.get("biz_ext"), dict)
                    else {}
                )
                business = (
                    item.get("business")
                    if isinstance(item.get("business"), dict)
                    else {}
                )
                loc_str = item.get("location", "")
                if isinstance(loc_str, str) and "," in loc_str:
                    lng, lat = loc_str.split(",", maxsplit=1)
                    location = Location(
                        longitude=float(lng),
                        latitude=float(lat),
                    )
                elif isinstance(loc_str, dict):
                    location = Location(
                        longitude=float(
                            loc_str.get("lng", loc_str.get("longitude", 0))
                        ),
                        latitude=float(
                            loc_str.get("lat", loc_str.get("latitude", 0))
                        ),
                    )
                else:
                    # Keep the legacy public POI response shape compatible.
                    # AmapAgentTool applies the stricter location-bearing
                    # evidence contract before candidates reach the planner.
                    location = Location(longitude=0.0, latitude=0.0)

                pois.append(
                    POIInfo(
                        id=str(item.get("id", "")),
                        name=str(item.get("name", "")),
                        type=str(
                            item.get("type") or item.get("typecode") or ""
                        ),
                        typecode=str(item.get("typecode") or ""),
                        address=str(item.get("address", "")),
                        location=location,
                        tel=_safe_poi_text(item.get("tel")),
                        rating=_safe_poi_text(
                            item.get("rating")
                            or business.get("rating")
                            or biz_ext.get("rating")
                        ),
                        average_cost=_safe_positive_float(
                            item.get("cost")
                            or business.get("cost")
                            or biz_ext.get("cost")
                        ),
                        province=_safe_poi_text(
                            item.get("pname") or item.get("province")
                        ),
                        city=_safe_poi_text(
                            item.get("cityname") or item.get("city")
                        ),
                        district=_safe_poi_text(
                            item.get("adname") or item.get("district")
                        ),
                        adcode=_safe_poi_text(item.get("adcode")),
                        business_area=_safe_poi_text(
                            item.get("business_area")
                        ),
                    )
                )
            except Exception:
                continue
        return pois

    @staticmethod
    def _poi_has_planning_evidence(poi: POIInfo) -> bool:
        """Require provider identity plus a routable location."""

        return bool(
            str(poi.id or "").strip()
            and str(poi.name or "").strip()
            and str(poi.address or "").strip()
            and place_coordinates_valid(
                poi.location.longitude,
                poi.location.latitude,
            )
        )

    def complete_agent_search_pois(
        self,
        pois: tuple[POIInfo, ...],
        *,
        detail_available: bool,
    ) -> tuple[POIInfo, ...]:
        """Complete identity-only MCP search rows through MCP detail calls."""

        usable: List[POIInfo] = []
        detail_attempt_count = 0
        for poi in pois:
            if self._poi_has_planning_evidence(poi):
                usable.append(poi)
                continue
            if (
                not detail_available
                or not str(poi.id or "").strip()
                or detail_attempt_count >= AMAP_MCP_EVIDENCE_DETAIL_LIMIT
            ):
                continue
            detail_attempt_count += 1
            detail = self.get_poi_detail(
                poi.id,
                timeout_seconds=(
                    AMAP_MCP_EVIDENCE_DETAIL_TIMEOUT_SECONDS
                ),
            )
            if not detail:
                continue
            merged = dict(detail)
            merged["id"] = merged.get("id") or poi.id
            merged["name"] = merged.get("name") or poi.name
            merged["type"] = merged.get("type") or poi.type
            merged["typecode"] = merged.get("typecode") or poi.typecode
            merged["address"] = merged.get("address") or poi.address
            enriched = self._parse_mcp_pois(
                json.dumps({"pois": [merged]}, ensure_ascii=False)
            )
            if enriched and self._poi_has_planning_evidence(enriched[0]):
                usable.append(enriched[0])

        if detail_attempt_count:
            print(
                "  [MCP] 文本搜索结果已通过 POI 详情补齐："
                f"收到 {len(pois)} 个，"
                f"详情查询 {detail_attempt_count} 个，"
                f"可用于规划 {len(usable)} 个"
            )
        return tuple(usable)

    def search_poi_rest(
        self,
        keywords: str,
        city: str = "",
        citylimit: bool = True,
        offset: int = 10,
        location: Optional[Location] = None,
        radius: int = 5000,
        raise_on_error: bool = False,
    ) -> List[POIInfo]:
        """2026-06-05: 高德 REST POI 搜索，供极速模式绕过 MCP/搜索 Agent 使用。"""
        settings = get_settings()
        params: Dict[str, Any] = {
            "key": settings.amap_api_key,
            "keywords": keywords,
            "offset": offset,
            "page": 1,
            "extensions": "all",
            "output": "json",
            "citylimit": "true" if citylimit else "false",
        }
        if city:
            params["city"] = city
        if location and location.longitude and location.latitude:
            params["location"] = (
                f"{location.longitude},{location.latitude}"
            )
            params["radius"] = radius

        result = self._tool_gateway.execute(
            ToolCall(
                provider="amap",
                transport="rest",
                operation="search_poi",
            ),
            ToolPolicy(timeout_seconds=3.0),
            lambda timeout_seconds: self._search_poi_rest_once(
                params,
                timeout_seconds=timeout_seconds,
            ),
        )
        if result.success:
            return result.data or []

        if raise_on_error:
            from .planning_decisions import PlanningServiceError
            raise PlanningServiceError("search_" + str(result.error_code), "地图候选查询服务未返回有效结果", result.retryable)
        level = (
            "WARN"
            if result.error_code in {
                TOOL_CONFIGURATION_ERROR,
                TOOL_PROVIDER_REJECTED,
            }
            else "ERR"
        )
        print(
            f"[{level}] 高德 REST POI 搜索失败: "
            f"{result.error_code}"
        )
        return []

    @staticmethod
    def _search_poi_rest_once(
        params: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> List[POIInfo]:
        data = AmapService._amap_rest_get_json(
            "https://restapi.amap.com/v3/place/text",
            params,
            timeout_seconds=timeout_seconds,
        )

        raw_pois = data.get("pois", []) or []
        if not isinstance(raw_pois, list):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        pois: List[POIInfo] = []
        for item in raw_pois:
            try:
                biz_ext = (
                    item.get("biz_ext")
                    if isinstance(item.get("biz_ext"), dict)
                    else {}
                )
                loc_str = item.get("location", "")
                if not loc_str or "," not in loc_str:
                    continue
                lng, lat = loc_str.split(",", 1)
                pois.append(
                    POIInfo(
                        id=str(item.get("id", "")),
                        name=str(item.get("name", "")),
                        type=str(item.get("type", "")),
                        typecode=str(item.get("typecode", "")),
                        address=str(item.get("address", "")),
                        location=Location(
                            longitude=float(lng),
                            latitude=float(lat),
                        ),
                        tel=_safe_poi_text(item.get("tel")),
                        rating=_safe_poi_text(biz_ext.get("rating")),
                        average_cost=_safe_positive_float(
                            biz_ext.get("cost")
                        ),
                        province=_safe_poi_text(item.get("pname")),
                        city=_safe_poi_text(item.get("cityname")),
                        district=_safe_poi_text(item.get("adname")),
                        adcode=_safe_poi_text(item.get("adcode")),
                        business_area=_safe_poi_text(
                            item.get("business_area")
                        ),
                    )
                )
            except Exception as parse_err:
                print(f"[WARN] REST POI 单条解析失败: {parse_err}")
                continue
        return pois

    @staticmethod
    def _amap_rest_get_json(
        url: str,
        params: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> Dict[str, Any]:
        """Execute one Amap REST request and normalize provider failures."""
        if not params.get("key"):
            raise ToolOperationError(
                TOOL_CONFIGURATION_ERROR,
                retryable=False,
                detail=TOOL_DETAIL_CONFIG_MISSING,
            )

        try:
            response = httpx.get(
                url,
                params=params,
                timeout=timeout_seconds,
            )
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise ToolOperationError(
                TOOL_TIMEOUT,
                retryable=True,
                detail=classify_transport_exception(exc) or "READ_TIMEOUT",
            ) from exc
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            retryable = not isinstance(exc, httpx.HTTPStatusError) or (
                exc.response.status_code in {408, 429}
                or exc.response.status_code >= 500
            )
            raise ToolOperationError(
                TOOL_UNAVAILABLE,
                retryable=retryable,
                detail=classify_transport_exception(exc),
            ) from exc

        try:
            data = response.json()
        except (TypeError, ValueError) as exc:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
                detail=TOOL_DETAIL_INVALID_JSON,
            ) from exc
        if not isinstance(data, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
                detail=TOOL_DETAIL_INVALID_SCHEMA,
            )
        if data.get("status") != "1":
            # 高德把拒绝原因放在 info（如 INVALID_USER_KEY、
            # CUQPS_HAS_EXCEEDED_THE_LIMIT）。该文本可能回显请求参数，
            # 因此只在下游按"供应商错误码形状"过滤后才会进入 Trace。
            raise ToolOperationError(
                TOOL_PROVIDER_REJECTED,
                retryable=False,
                detail=TOOL_DETAIL_PROVIDER_REJECTED,
                provider_code=data.get("info"),
            )
        return data

    # ------------------------------------------------------------------
    # 天气查询
    # ------------------------------------------------------------------

    def get_weather(self, city: str) -> List[WeatherInfo]:
        """查询天气"""
        result = self._mcp_gateway_execute(
            operation="get_weather",
            tool_name="maps_weather",
            arguments={"city": city},
            timeout_seconds=30.0,
            parser=self._parse_mcp_weather,
        )
        if result.success:
            return result.data or []
        self._log_mcp_failure("天气查询", result.error_code)
        return []

    async def get_weather_async(self, city: str) -> List[WeatherInfo]:
        result = await self._mcp_gateway_execute_async(
            operation="get_weather",
            tool_name="maps_weather",
            arguments={"city": city},
            timeout_seconds=30.0,
            parser=self._parse_mcp_weather,
        )
        if result.success:
            return result.data or []
        self._log_mcp_failure("天气查询", result.error_code)
        return []

    @staticmethod
    def _parse_mcp_weather(result: str) -> List[WeatherInfo]:
        json_match = re.search(r'(\[.*\]|\{.*\})', result, re.DOTALL)
        if not json_match:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        try:
            data = json.loads(json_match.group())
        except (TypeError, ValueError) as exc:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            ) from exc

        if isinstance(data, dict):
            forecasts = data.get(
                "forecasts",
                data.get("casts", data.get("data", [])),
            )
            if isinstance(forecasts, list) and forecasts:
                first = forecasts[0] if isinstance(forecasts[0], dict) else {}
                casts = first.get("casts", forecasts)
            else:
                casts = []
        elif isinstance(data, list):
            casts = data
        else:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )

        weather_list = []
        for cast in casts:
            if not isinstance(cast, dict):
                continue
            try:
                weather_list.append(
                    WeatherInfo(
                        date=str(cast.get("date", "")),
                        day_weather=str(
                            cast.get("dayweather", cast.get("day_weather", ""))
                        ),
                        night_weather=str(
                            cast.get(
                                "nightweather",
                                cast.get("night_weather", ""),
                            )
                        ),
                        day_temp=cast.get("daytemp", cast.get("day_temp", 0)),
                        night_temp=cast.get(
                            "nighttemp",
                            cast.get("night_temp", 0),
                        ),
                        wind_direction=str(
                            cast.get(
                                "daywind",
                                cast.get("wind_direction", ""),
                            )
                        ),
                        wind_power=str(
                            cast.get("daypower", cast.get("wind_power", ""))
                        ),
                    )
                )
            except Exception:
                continue
        return weather_list

    def get_weather_rest(self, city: str) -> List[WeatherInfo]:
        """2026-06-05: 高德 REST 天气查询，极速模式避免 MCP 天气工具耗时。"""
        if not city:
            return []

        settings = get_settings()
        params = {
            "key": settings.amap_api_key,
            "city": city,
            "extensions": "all",
            "output": "json",
        }
        result = self._tool_gateway.execute(
            ToolCall(
                provider="amap",
                transport="rest",
                operation="get_weather",
            ),
            ToolPolicy(timeout_seconds=3.0),
            lambda timeout_seconds: self._get_weather_rest_once(
                params,
                timeout_seconds=timeout_seconds,
            ),
        )
        if result.success:
            return result.data or []

        level = (
            "WARN"
            if result.error_code in {
                TOOL_CONFIGURATION_ERROR,
                TOOL_PROVIDER_REJECTED,
            }
            else "ERR"
        )
        print(
            f"[{level}] 高德 REST 天气查询失败: "
            f"{result.error_code}"
        )
        return []

    @staticmethod
    def _get_weather_rest_once(
        params: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> List[WeatherInfo]:
        data = AmapService._amap_rest_get_json(
            "https://restapi.amap.com/v3/weather/weatherInfo",
            params,
            timeout_seconds=timeout_seconds,
        )
        forecasts = data.get("forecasts", []) or []
        if not isinstance(forecasts, list):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        if not forecasts:
            return []
        first_forecast = forecasts[0]
        if not isinstance(first_forecast, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        casts = first_forecast.get("casts", []) or []
        if not isinstance(casts, list):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )

        weather_list: List[WeatherInfo] = []
        for cast in casts:
            if not isinstance(cast, dict):
                raise ToolOperationError(
                    TOOL_INVALID_RESPONSE,
                    retryable=False,
                )
            try:
                weather_list.append(
                    WeatherInfo(
                        date=str(cast.get("date", "")),
                        day_weather=str(cast.get("dayweather", "")),
                        night_weather=str(cast.get("nightweather", "")),
                        day_temp=cast.get("daytemp", 0),
                        night_temp=cast.get("nighttemp", 0),
                        wind_direction=str(cast.get("daywind", "")),
                        wind_power=str(cast.get("daypower", "")),
                    )
                )
            except Exception as exc:
                raise ToolOperationError(
                    TOOL_INVALID_RESPONSE,
                    retryable=False,
                ) from exc
        return weather_list

    # ------------------------------------------------------------------
    # 路线规划
    # ------------------------------------------------------------------

    def plan_route(
        self,
        origin_address: str,
        destination_address: str,
        origin_city: Optional[str] = None,
        destination_city: Optional[str] = None,
        route_type: str = "walking"
    ) -> Dict[str, Any]:
        """规划路线"""
        tool_name, arguments = self._route_mcp_call(
            origin_address,
            destination_address,
            origin_city,
            destination_city,
            route_type,
        )
        result = self._mcp_gateway_execute(
            operation="plan_route",
            tool_name=tool_name,
            arguments=arguments,
            timeout_seconds=45.0,
            parser=lambda text: self._parse_mcp_route(text, route_type),
        )
        if result.success:
            return result.data or {}
        self._log_mcp_failure("路线规划", result.error_code)
        return {}

    async def plan_route_async(
        self,
        origin_address: str,
        destination_address: str,
        origin_city: Optional[str] = None,
        destination_city: Optional[str] = None,
        route_type: str = "walking",
    ) -> Dict[str, Any]:
        tool_name, arguments = self._route_mcp_call(
            origin_address,
            destination_address,
            origin_city,
            destination_city,
            route_type,
        )
        result = await self._mcp_gateway_execute_async(
            operation="plan_route",
            tool_name=tool_name,
            arguments=arguments,
            timeout_seconds=45.0,
            parser=lambda text: self._parse_mcp_route(text, route_type),
        )
        if result.success:
            return result.data or {}
        self._log_mcp_failure("路线规划", result.error_code)
        return {}

    def plan_route_by_coordinates(
        self,
        origin_longitude: float,
        origin_latitude: float,
        destination_longitude: float,
        destination_latitude: float,
        route_type: str = "walking",
    ) -> ToolResult[Dict[str, Any]]:
        """Return strict provider facts for one coordinate route leg."""

        if route_type not in {"walking", "driving"}:
            raise ValueError("coordinate routes support walking or driving")
        coordinates = (
            origin_longitude,
            origin_latitude,
            destination_longitude,
            destination_latitude,
        )
        if not all(math.isfinite(value) for value in coordinates):
            raise ValueError("route coordinates must be finite")
        if not (-180 <= origin_longitude <= 180):
            raise ValueError("origin longitude is out of range")
        if not (-90 <= origin_latitude <= 90):
            raise ValueError("origin latitude is out of range")
        if not (-180 <= destination_longitude <= 180):
            raise ValueError("destination longitude is out of range")
        if not (-90 <= destination_latitude <= 90):
            raise ValueError("destination latitude is out of range")
        if (origin_longitude, origin_latitude) == (0, 0):
            raise ValueError("origin 0,0 is not a route fact")
        if (destination_longitude, destination_latitude) == (0, 0):
            raise ValueError("destination 0,0 is not a route fact")

        return self._mcp_gateway_execute(
            operation="plan_route_by_coordinates",
            tool_name=f"maps_direction_{route_type}_by_coordinates",
            arguments={
                "origin": (
                    f"{origin_longitude:.6f},{origin_latitude:.6f}"
                ),
                "destination": (
                    f"{destination_longitude:.6f},"
                    f"{destination_latitude:.6f}"
                ),
            },
            timeout_seconds=45.0,
            parser=self._parse_mcp_route_fact,
        )

    @staticmethod
    def _route_mcp_call(
        origin_address: str,
        destination_address: str,
        origin_city: Optional[str],
        destination_city: Optional[str],
        route_type: str,
    ) -> tuple[str, Dict[str, str]]:
        tool_map = {
            "walking": "maps_direction_walking_by_address",
            "driving": "maps_direction_driving_by_address",
            "transit": "maps_direction_transit_integrated_by_address",
        }
        tool_name = tool_map.get(
            route_type,
            "maps_direction_walking_by_address",
        )
        arguments = {
            "origin_address": origin_address,
            "destination_address": destination_address,
        }
        if origin_city:
            arguments["origin_city"] = origin_city
        if destination_city:
            arguments["destination_city"] = destination_city
        return tool_name, arguments

    @staticmethod
    def _parse_mcp_route(result: str, route_type: str) -> Dict[str, Any]:
        json_match = re.search(r'(\{.*\})', result, re.DOTALL)
        if not json_match:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        try:
            data = json.loads(json_match.group())
        except (TypeError, ValueError) as exc:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            ) from exc
        if not isinstance(data, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )

        if data.get("error") or data.get("status") == "0":
            raise ToolOperationError(TOOL_INVALID_RESPONSE, retryable=False)
        route = data.get("route", data)
        if not isinstance(route, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        paths = route.get("paths", route.get("transits", []))
        if isinstance(paths, list) and paths and isinstance(paths[0], dict):
            first_path = paths[0]
            try:
                duration = float(first_path.get("duration", 0))
                distance = float(first_path.get("distance", 0))
                if not math.isfinite(duration) or duration <= 0 or not math.isfinite(distance) or distance <= 0:
                    raise ValueError("route lacks positive provider facts")
                return {
                    "distance": distance,
                    "duration": int(math.ceil(duration)),
                    "route_type": route_type,
                    "description": first_path.get(
                        "instruction",
                        first_path.get("strategy", f"{route_type}路线"),
                    ),
                }
            except (TypeError, ValueError) as exc:
                raise ToolOperationError(
                    TOOL_INVALID_RESPONSE,
                    retryable=False,
                ) from exc
        raise ToolOperationError(TOOL_INVALID_RESPONSE, retryable=False)

    @staticmethod
    def _parse_mcp_route_fact(result: str) -> Dict[str, int]:
        """Parse one positive walking path without manufacturing zero facts."""

        json_match = re.search(r'(\{.*\})', result, re.DOTALL)
        if not json_match:
            raise ToolOperationError(TOOL_INVALID_RESPONSE, retryable=False)
        try:
            data = json.loads(json_match.group())
            route = data.get("route", data)
            paths = route.get("paths") if isinstance(route, dict) else None
            first_path = paths[0] if isinstance(paths, list) and paths else None
            if not isinstance(first_path, dict):
                raise TypeError("route path is missing")
            raw_distance = float(first_path["distance"])
            raw_duration = float(first_path["duration"])
            if (
                not math.isfinite(raw_distance)
                or not math.isfinite(raw_duration)
                or raw_distance <= 0
                or raw_duration <= 0
            ):
                raise ValueError("route measurements must be positive")
            distance_m = int(round(raw_distance))
            duration_seconds = int(round(raw_duration))
            if distance_m <= 0 or duration_seconds <= 0:
                raise ValueError("rounded route measurements must be positive")
            return {
                "distance_m": distance_m,
                "duration_seconds": duration_seconds,
            }
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            ) from exc

    # ------------------------------------------------------------------
    # 地理编码
    # ------------------------------------------------------------------

    def reverse_geocode(self, longitude: float, latitude: float) -> Dict[str, Any]:
        """2026-06-04: 根据浏览器定位坐标反查城市/区域，减少附近快排还要手填城市的问题。"""
        settings = get_settings()
        params = {
            "key": settings.amap_api_key,
            "location": f"{longitude},{latitude}",
            "extensions": "base",
            "output": "json",
        }
        result = self._tool_gateway.execute(
            ToolCall(
                provider="amap",
                transport="rest",
                operation="reverse_geocode",
            ),
            ToolPolicy(timeout_seconds=8.0),
            lambda timeout_seconds: self._reverse_geocode_once(
                params,
                timeout_seconds=timeout_seconds,
            ),
        )
        if result.success:
            return result.data or {}

        level = (
            "WARN"
            if result.error_code in {
                TOOL_CONFIGURATION_ERROR,
                TOOL_PROVIDER_REJECTED,
            }
            else "ERR"
        )
        print(
            f"[{level}] 高德逆地理编码失败: "
            f"{result.error_code}"
        )
        return {}

    @staticmethod
    def _reverse_geocode_once(
        params: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> Dict[str, Any]:
        data = AmapService._amap_rest_get_json(
            "https://restapi.amap.com/v3/geocode/regeo",
            params,
            timeout_seconds=timeout_seconds,
        )
        regeocode = data.get("regeocode") or {}
        if not isinstance(regeocode, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        address = regeocode.get("addressComponent") or {}
        if not isinstance(address, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        city = address.get("city") or address.get("province") or ""
        if isinstance(city, list):
            city = address.get("province") or ""

        return {
            "formatted_address": regeocode.get("formatted_address", ""),
            "province": address.get("province", ""),
            "city": city,
            "district": address.get("district", ""),
            "adcode": address.get("adcode", ""),
        }

    def geocode(self, address: str, city: Optional[str] = None) -> Optional[Location]:
        """Return a verified point; empty, ambiguous and service failure stay distinct."""
        from .geocode_result import parse_geocodes, unique_geocode
        from .planning_decisions import PlanningServiceError
        arguments = {"address": address}
        if city:
            arguments["city"] = city
        result = self._mcp_gateway_execute(operation="geocode", tool_name="maps_geo",
            arguments=arguments, timeout_seconds=12.0, parser=parse_geocodes)
        if not result.success:
            raise PlanningServiceError("address_" + str(result.error_code),
                "地址查询服务暂未返回有效结果，请稍后重试；不需要反复修改地址。", result.retryable)
        return unique_geocode(result.data or [])

    async def geocode_async(self, address: str, city: Optional[str] = None) -> Optional[Location]:
        from .geocode_result import parse_geocodes, unique_geocode
        from .planning_decisions import PlanningServiceError
        arguments = {"address": address}
        if city:
            arguments["city"] = city
        result = await self._mcp_gateway_execute_async(operation="geocode", tool_name="maps_geo",
            arguments=arguments, timeout_seconds=12.0, parser=parse_geocodes)
        if not result.success:
            raise PlanningServiceError("address_" + str(result.error_code),
                "地址查询服务暂未返回有效结果，请稍后重试；不需要反复修改地址。", result.retryable)
        return unique_geocode(result.data or [])

    # ------------------------------------------------------------------
    # POI 详情
    # ------------------------------------------------------------------

    def get_poi_detail(
        self,
        poi_id: str,
        *,
        timeout_seconds: float = 30.0,
    ) -> Dict[str, Any]:
        """获取 POI 详情"""
        result = self._mcp_gateway_execute(
            operation="get_poi_detail",
            tool_name="maps_search_detail",
            arguments={"id": poi_id},
            timeout_seconds=timeout_seconds,
            parser=self._parse_mcp_poi_detail,
        )
        if result.success:
            return result.data or {}
        self._log_mcp_failure("POI 详情", result.error_code)
        return {}

    async def get_poi_detail_async(self, poi_id: str) -> Dict[str, Any]:
        result = await self._mcp_gateway_execute_async(
            operation="get_poi_detail",
            tool_name="maps_search_detail",
            arguments={"id": poi_id},
            timeout_seconds=30.0,
            parser=self._parse_mcp_poi_detail,
        )
        if result.success:
            return result.data or {}
        self._log_mcp_failure("POI 详情", result.error_code)
        return {}

    @staticmethod
    def _parse_mcp_poi_detail(result: str) -> Dict[str, Any]:
        json_match = re.search(r'\{.*\}', result, re.DOTALL)
        if not json_match:
            return {"raw": result}
        try:
            data = json.loads(json_match.group())
        except (TypeError, ValueError) as exc:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            ) from exc
        if not isinstance(data, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        return data

    # ------------------------------------------------------------------
    # 通过名称获取图片 URL
    # ------------------------------------------------------------------

    async def get_photos_by_name(self, name: str, city: Optional[str] = None) -> List[str]:
        """通过高德 POI 搜索获取多张图片 URL（2026-06-03 改造：返回多张用于轮播）"""
        if not isinstance(name, str):
            return []
        clean_name = re.sub(r'[\*\(\)（）【】\[\]]+', ' ', name)
        clean_name = re.sub(r'\s+', ' ', clean_name).strip()
        if not clean_name:
            return []

        settings = get_settings()
        params: Dict[str, Any] = {
            "key": settings.amap_api_key,
            "keywords": clean_name,
            "offset": "1",
            "page": "1",
            "extensions": "all",
            "output": "json",
        }
        if city:
            params["city"] = city
            params["citylimit"] = "true"

        result = await self._tool_gateway.execute_async(
            ToolCall(
                provider="amap",
                transport="rest",
                operation="get_poi_photos",
            ),
            ToolPolicy(timeout_seconds=10.0),
            lambda timeout_seconds: self._get_photos_by_name_once(
                params,
                timeout_seconds=timeout_seconds,
            ),
        )
        if result.success:
            return result.data or []

        level = (
            "WARN"
            if result.error_code in {
                TOOL_CONFIGURATION_ERROR,
                TOOL_PROVIDER_REJECTED,
            }
            else "ERR"
        )
        print(f"[{level}] 高德图片获取失败: {result.error_code}")
        return []

    @staticmethod
    async def _get_photos_by_name_once(
        params: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> List[str]:
        data = await AmapService._amap_rest_get_json_async(
            "https://restapi.amap.com/v3/place/text",
            params,
            timeout_seconds=timeout_seconds,
        )
        pois = data.get("pois", []) or []
        if not isinstance(pois, list):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )
        if not pois:
            return []
        first_poi = pois[0]
        if not isinstance(first_poi, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )

        photos = first_poi.get("photos") or []
        if isinstance(photos, dict):
            photos = [photos]
        if not isinstance(photos, list):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )

        urls: List[str] = []
        for photo in photos:
            if not isinstance(photo, dict):
                continue
            url = photo.get("url")
            if isinstance(url, str) and url:
                urls.append(url)
                if len(urls) >= 5:
                    break
        return urls

    @staticmethod
    async def _amap_rest_get_json_async(
        url: str,
        params: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> Dict[str, Any]:
        """Execute one async Amap REST request with stable failures."""
        if not params.get("key"):
            raise ToolOperationError(
                TOOL_CONFIGURATION_ERROR,
                retryable=False,
                detail=TOOL_DETAIL_CONFIG_MISSING,
            )

        try:
            async with httpx.AsyncClient(
                timeout=timeout_seconds,
            ) as client:
                response = await client.get(url, params=params)
                response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise ToolOperationError(
                TOOL_TIMEOUT,
                retryable=True,
                detail=classify_transport_exception(exc) or "READ_TIMEOUT",
            ) from exc
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            retryable = not isinstance(exc, httpx.HTTPStatusError) or (
                exc.response.status_code in {408, 429}
                or exc.response.status_code >= 500
            )
            raise ToolOperationError(
                TOOL_UNAVAILABLE,
                retryable=retryable,
                detail=classify_transport_exception(exc),
            ) from exc

        try:
            data = response.json()
        except (TypeError, ValueError) as exc:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
                detail=TOOL_DETAIL_INVALID_JSON,
            ) from exc
        if not isinstance(data, dict):
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
                detail=TOOL_DETAIL_INVALID_SCHEMA,
            )
        if data.get("status") != "1":
            # 高德把拒绝原因放在 info（如 INVALID_USER_KEY、
            # CUQPS_HAS_EXCEEDED_THE_LIMIT）。该文本可能回显请求参数，
            # 因此只在下游按"供应商错误码形状"过滤后才会进入 Trace。
            raise ToolOperationError(
                TOOL_PROVIDER_REJECTED,
                retryable=False,
                detail=TOOL_DETAIL_PROVIDER_REJECTED,
                provider_code=data.get("info"),
            )
        return data


# ============================================================================
# 全局服务实例
# ============================================================================

_amap_service = None
_amap_service_lock = threading.Lock()


def get_amap_service() -> AmapService:
    """获取高德地图服务实例（线程安全单例）"""
    global _amap_service

    if _amap_service is None:
        with _amap_service_lock:
            if _amap_service is None:
                _amap_service = AmapService()

    return _amap_service


def shutdown_amap_service() -> None:
    """Close and clear project-owned Amap/MCP process resources."""
    global _amap_service, _amap_mcp_client

    with _amap_service_lock:
        service = _amap_service
        _amap_service = None
    with _mcp_client_lock:
        client = _amap_mcp_client
        _amap_mcp_client = None

    resources = []
    if service is not None:
        resources.append(service)
    if client is not None and all(
        getattr(resource, "_mcp_client", None) is not client
        for resource in resources
    ):
        resources.append(client)

    first_error: Optional[BaseException] = None
    for resource in resources:
        try:
            resource.close()
        except Exception as exc:
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error
