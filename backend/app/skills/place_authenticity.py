"""Typed place-authenticity workflow over the nearby-life MCP server."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
from typing import Any, Optional

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from pydantic import ValidationError

from app.domain.place_evidence import (
    PlaceEvidenceBatchResult,
    PlaceEvidenceRequest,
)
from app.mcp_servers.nearby_life_contract import (
    ASSESS_PLACE_CANDIDATES_TOOL,
    SERVER_NAME,
)
from app.services.mcp_client import MCPClientAdapter
from app.services.tool_gateway import (
    TOOL_INVALID_RESPONSE,
    TOOL_UNAVAILABLE,
    ToolCall,
    ToolGateway,
    ToolOperationError,
    ToolPolicy,
    ToolResult,
    get_tool_gateway,
)


NEARBY_LIFE_SERVER_MODULE = "app.mcp_servers.nearby_life_server"
NEARBY_LIFE_INIT_TIMEOUT_SECONDS = 20.0
NEARBY_LIFE_DISCOVERY_TIMEOUT_SECONDS = 5.0
PLACE_AUTHENTICITY_TIMEOUT_SECONDS = 5.0
_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_place_authenticity_skill: Optional["PlaceAuthenticitySkill"] = None
_place_authenticity_skill_lock = threading.Lock()


class PlaceAuthenticitySkill:
    """Assess provider candidates without mutating a plan or hiding failures."""

    def __init__(
        self,
        *,
        mcp_client: MCPClientAdapter,
        tool_gateway: Optional[ToolGateway] = None,
        timeout_seconds: float = PLACE_AUTHENTICITY_TIMEOUT_SECONDS,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        self._mcp_client = mcp_client
        self._tool_gateway = tool_gateway or get_tool_gateway()
        self._timeout_seconds = timeout_seconds
        self._state_lock = threading.Lock()
        self._closed = False

    def assess(
        self,
        request: PlaceEvidenceRequest,
    ) -> ToolResult[PlaceEvidenceBatchResult]:
        """Run one typed assessment; zero accepted candidates is still success."""

        if not isinstance(request, PlaceEvidenceRequest):
            raise TypeError("request must be a PlaceEvidenceRequest")

        arguments = {
            "request": request.model_dump(mode="json"),
        }
        return self._tool_gateway.execute(
            ToolCall(
                provider="smart_horse",
                transport="mcp",
                operation=ASSESS_PLACE_CANDIDATES_TOOL,
            ),
            ToolPolicy(timeout_seconds=self._timeout_seconds),
            lambda applied_timeout: self._invoke(
                arguments,
                timeout_seconds=applied_timeout,
            ),
        )

    def close(self) -> None:
        """Idempotently close the owned local MCP client lifecycle."""

        with self._state_lock:
            if self._closed:
                return
            self._closed = True
        self._mcp_client.close()

    @property
    def closed(self) -> bool:
        with self._state_lock:
            return self._closed

    def _invoke(
        self,
        arguments: dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> PlaceEvidenceBatchResult:
        with self._state_lock:
            if self._closed:
                raise ToolOperationError(
                    TOOL_UNAVAILABLE,
                    retryable=False,
                )

        tools = self._mcp_client.list_tools()
        if ASSESS_PLACE_CANDIDATES_TOOL not in {
            tool.name for tool in tools
        }:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            )

        text = self._mcp_client.call_tool_text(
            ASSESS_PLACE_CANDIDATES_TOOL,
            arguments,
            timeout_seconds=timeout_seconds,
        )
        return self._parse_result(text)

    @staticmethod
    def _parse_result(text: str) -> PlaceEvidenceBatchResult:
        try:
            payload = json.loads(text)
            return PlaceEvidenceBatchResult.model_validate(payload)
        except (json.JSONDecodeError, TypeError, ValidationError) as exc:
            raise ToolOperationError(
                TOOL_INVALID_RESPONSE,
                retryable=False,
            ) from exc


def _create_local_server_client() -> Client:
    transport = StdioTransport(
        command=sys.executable,
        args=["-m", NEARBY_LIFE_SERVER_MODULE],
        cwd=str(_BACKEND_ROOT),
        keep_alive=True,
    )
    return Client(
        transport,
        timeout=NEARBY_LIFE_INIT_TIMEOUT_SECONDS,
        init_timeout=NEARBY_LIFE_INIT_TIMEOUT_SECONDS,
    )


def create_place_authenticity_skill(
    *,
    tool_gateway: Optional[ToolGateway] = None,
    timeout_seconds: float = PLACE_AUTHENTICITY_TIMEOUT_SECONDS,
) -> PlaceAuthenticitySkill:
    """Create one explicitly owned Skill and local stdio MCP lifecycle."""

    client = MCPClientAdapter(
        tool_name=SERVER_NAME,
        client_factory=_create_local_server_client,
        init_timeout_seconds=NEARBY_LIFE_INIT_TIMEOUT_SECONDS,
        discovery_timeout_seconds=NEARBY_LIFE_DISCOVERY_TIMEOUT_SECONDS,
    )
    return PlaceAuthenticitySkill(
        mcp_client=client,
        tool_gateway=tool_gateway,
        timeout_seconds=timeout_seconds,
    )


def get_place_authenticity_skill() -> PlaceAuthenticitySkill:
    """Return the lazy process-wide production Skill singleton."""

    global _place_authenticity_skill

    if _place_authenticity_skill is None:
        with _place_authenticity_skill_lock:
            if _place_authenticity_skill is None:
                _place_authenticity_skill = create_place_authenticity_skill()
    return _place_authenticity_skill


def shutdown_place_authenticity_skill() -> None:
    """Close and clear the production Skill singleton."""

    global _place_authenticity_skill

    with _place_authenticity_skill_lock:
        skill = _place_authenticity_skill
        _place_authenticity_skill = None
    if skill is not None:
        skill.close()
