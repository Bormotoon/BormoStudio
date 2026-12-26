"""Built-in stdio MCP (JSON-RPC 2.0) server for controlling BormoStudio from AI agents."""

from studio.mcp.server import McpServer, serve_stdio

__all__ = ["McpServer", "serve_stdio"]
