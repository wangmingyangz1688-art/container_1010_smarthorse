"""Project-owned Amap search MCP server with lossless POI fields."""

from __future__ import annotations

import os
from typing import Any

import httpx
from fastmcp import FastMCP
from mcp.types import ToolAnnotations


SERVER_NAME = "smart-horse-amap-search"
AMAP_TEXT_SEARCH_URL = "https://restapi.amap.com/v3/place/text"
AMAP_REQUEST_TIMEOUT_SECONDS = 15.0


def _clean_text(value: Any) -> str:
    """Normalize provider text fields without turning [] into a fake value."""

    if value is None:
        return ""
    if isinstance(value, list):
        return ",".join(str(item).strip() for item in value if str(item).strip())
    return str(value).strip()


def _project_text_search_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Preserve planning-relevant fields from one Amap text-search response."""

    suggestion = data.get("suggestion")
    if not isinstance(suggestion, dict):
        suggestion = {}
    cities = suggestion.get("cities")
    if not isinstance(cities, list):
        cities = []

    pois: list[dict[str, Any]] = []
    raw_pois = data.get("pois")
    if not isinstance(raw_pois, list):
        raw_pois = []
    for raw in raw_pois:
        if not isinstance(raw, dict):
            continue
        biz_ext = raw.get("biz_ext")
        pois.append(
            {
                "id": _clean_text(raw.get("id")),
                "name": _clean_text(raw.get("name")),
                "location": _clean_text(raw.get("location")),
                "address": _clean_text(raw.get("address")),
                "type": _clean_text(raw.get("type")),
                "typecode": _clean_text(raw.get("typecode")),
                "pname": _clean_text(raw.get("pname")),
                "cityname": _clean_text(raw.get("cityname")),
                "adname": _clean_text(raw.get("adname")),
                "adcode": _clean_text(raw.get("adcode")),
                "business_area": _clean_text(raw.get("business_area")),
                "tel": _clean_text(raw.get("tel")),
                "biz_ext": biz_ext if isinstance(biz_ext, dict) else {},
            }
        )

    return {
        "suggestion": {
            "keywords": suggestion.get("keywords") or [],
            "cities": [
                {
                    "name": _clean_text(city.get("name")),
                    "citycode": _clean_text(city.get("citycode")),
                    "adcode": _clean_text(city.get("adcode")),
                }
                for city in cities
                if isinstance(city, dict)
            ],
        },
        "pois": pois,
    }


def _maps_text_search(
    keywords: str,
    city: str = "",
    citylimit: str = "false",
) -> dict[str, Any]:
    """Search Amap POIs without discarding coordinates or provider types."""

    api_key = os.getenv("AMAP_MAPS_API_KEY", "").strip()
    if not api_key:
        return {"error": "AMAP_MAPS_API_KEY is required", "pois": []}

    response = httpx.get(
        AMAP_TEXT_SEARCH_URL,
        params={
            "key": api_key,
            "keywords": keywords,
            "city": city,
            "citylimit": citylimit,
            "extensions": "all",
            "output": "json",
        },
        timeout=AMAP_REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("status") != "1":
        return {
            "error": "Amap text search rejected",
            "infocode": _clean_text(
                data.get("infocode") if isinstance(data, dict) else ""
            ),
            "pois": [],
        }
    return _project_text_search_payload(data)


def create_amap_search_server() -> FastMCP:
    """Build the project-owned search server for one stdio lifecycle."""

    server = FastMCP(
        SERVER_NAME,
        instructions=(
            "Search Amap POIs and preserve provider identity, address, type "
            "and coordinates for downstream planning evidence."
        ),
        strict_input_validation=True,
        include_fastmcp_meta=False,
    )
    server.tool(
        _maps_text_search,
        name="maps_text_search",
        description=(
            "关键词搜索高德 POI，并返回名称、地址、类型、行政区和经纬度。"
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        ),
    )
    return server


amap_search_server = create_amap_search_server()


def main() -> None:
    """Run stdio without writing a banner into the MCP protocol stream."""

    amap_search_server.run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
