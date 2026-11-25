"""Minimal desktop MCP server for the stdio integration test."""

import base64
import io

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, ImageContent
from PIL import Image

app = FastMCP("Test desktop")


@app.tool()
def screenshot(display_id: str = "main") -> CallToolResult:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 32), color="blue").save(buffer, format="PNG")
    return CallToolResult(
        content=[
            ImageContent(
                type="image",
                mimeType="image/png",
                data=base64.b64encode(buffer.getvalue()).decode(),
            )
        ],
        structuredContent={
            "display_id": display_id,
            "frame_id": "test-frame",
            "width": 64,
            "height": 32,
        },
    )


if __name__ == "__main__":
    app.run(transport="stdio")
