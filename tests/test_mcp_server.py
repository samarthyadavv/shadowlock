"""Talk to the server the way a coding agent does: a real client over stdio."""

import sys

import anyio
from mcp import Client, StdioServerParameters


def call(server: str, folder, name: str, arguments: dict):
    async def go():
        command = StdioServerParameters(
            command=sys.executable,
            args=["-m", "shadowlock.cli", "--dir", str(folder), "--server", server, "mcp"],
        )
        async with Client(command) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            return tools, await client.call_tool(name, arguments)

    return anyio.run(go)


def test_agent_can_rehearse_but_cannot_loosen_the_policy(server, make_project, tmp_path):
    make_project()
    tools, result = call(
        server, tmp_path, "rehearse_migration", {"sql": "ALTER TABLE users ALTER COLUMN phone SET NOT NULL"}
    )
    assert set(tools) == {"list_tables", "rehearse_migration"}
    assert set(tools["rehearse_migration"].input_schema["properties"]) == {"sql"}
    assert result.structured_content["verdict"] == "unsafe"
    assert result.structured_content["reasons"][0]["code"] == "migration_failed"


def test_bad_sql_is_reported_as_not_tested(server, make_project, tmp_path):
    make_project()
    _, result = call(server, tmp_path, "rehearse_migration", {"sql": "ALTER TABEL users"})
    assert result.structured_content["verdict"] == "not_tested"
