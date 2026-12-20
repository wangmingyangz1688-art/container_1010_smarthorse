"""Project-owned nearby-life MCP server with deterministic domain tools."""

from __future__ import annotations

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from app.domain.place_evidence import (
    PlaceEvidenceBatchResult,
    PlaceEvidenceRequest,
    assess_place_candidates,
)
from app.mcp_servers.nearby_life_contract import (
    ASSESS_PLACE_CANDIDATES_TOOL,
    SERVER_NAME,
)


def _assess_place_candidates_tool(
    request: PlaceEvidenceRequest,
) -> PlaceEvidenceBatchResult:
    """Assess provider evidence without claiming live business status."""

    return assess_place_candidates(request)


def create_nearby_life_server() -> FastMCP:
    """Build a fresh server for tests or one stdio process lifecycle."""

    server = FastMCP(
        SERVER_NAME,
        instructions=(
            "Evaluate provider-backed nearby-life place evidence. "
            "An accepted result means the supplied provider record passes "
            "the deterministic policy; it does not guarantee live opening status."
        ),
        strict_input_validation=True,
        include_fastmcp_meta=False,
    )
    server.tool(
        _assess_place_candidates_tool,
        name=ASSESS_PLACE_CANDIDATES_TOOL,
        description=(
            "Batch-assess provider POI records for stable identity, specific name, "
            "address, coordinates, required keyword, avoid-list and optional radius."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    return server


nearby_life_server = create_nearby_life_server()


def main() -> None:
    """Run stdio without a banner so stdout remains MCP-protocol only."""

    nearby_life_server.run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
