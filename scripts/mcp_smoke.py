"""Talk to the plangraph MCP server over stdio like a real client would.

PG_PLAN: the plan path inside the scratch vault (default: Projects/Example App/Plan.md)."""
import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

P = os.environ.get("PG_PLAN", "Projects/Example App/Plan.md")


async def main() -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "plangraph.mcp_server"],
                                   env={**os.environ})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("tools:", sorted(t.name for t in tools.tools))
            for name, args in [("plan_list", {}), ("plan_next", {"path": P}),
                               ("plan_apply", {"path": P, "ops": [{"op": "status", "node": "identity", "value": "done"}]})]:
                res = await s.call_tool(name, args)
                text = "".join(getattr(c, "text", "") for c in res.content)
                print(f"\n== {name} ==\n{text[:900]}")


asyncio.run(main())
