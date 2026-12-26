"""Opens the asking admin's own MCP connection, uses it once, and closes it."""
import json

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from . import config, connections


async def call(user_id, provider, tool, args, confirmed_action=None) -> dict:
    headers = {"Authorization": f"Bearer {connections.mcp_pass(user_id, provider, confirmed_action)}"}
    async with httpx2.AsyncClient(headers=headers, timeout=60) as http:
        async with Client(streamable_http_client(f"{config.MCP_URL}/{provider}/", http_client=http)) as client:
            result = await client.call_tool(tool, args)
    text = "\n".join(c.text for c in result.content if c.type == "text")
    if result.is_error:
        raise RuntimeError(text.removeprefix(f"Error executing tool {tool}: ") or f"The {connections.LABELS[provider]} tool failed")
    return result.structured_content or json.loads(text)


async def list_tools(user_id, provider):
    headers = {"Authorization": f"Bearer {connections.mcp_pass(user_id, provider)}"}
    async with httpx2.AsyncClient(headers=headers, timeout=30) as http:
        async with Client(streamable_http_client(f"{config.MCP_URL}/{provider}/", http_client=http)) as client:
            return (await client.list_tools()).tools
