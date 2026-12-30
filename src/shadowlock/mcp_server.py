"""Give coding agents two tools: see table sizes, and rehearse a migration.

The agent can't pass a limit, a server address or a profile. Those come from files a human
commits, so an agent that wants its migration to pass has to write a better migration.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import anyio
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from shadowlock import pipeline
from shadowlock.models import Project, ShadowlockError

INSTRUCTIONS = """\
Before you add or change a Postgres migration, call rehearse_migration with its SQL.
Do not say a migration is safe until the verdict is "safe".
If it is "unsafe", read reasons[].fix. If safer_sql is present, it was rehearsed too and passed,
so prefer it. Then rehearse your final SQL again.
Do not edit policy.json or profile.json to get a pass. Tell the user instead.
"""


def build(server_dsn: str, folder: Path) -> MCPServer:
    server = MCPServer("shadowlock", instructions=INSTRUCTIONS)

    @server.tool()
    def list_tables() -> dict[str, int]:
        """Production row count of every table. Check this before you write a migration."""
        return {name: table.rows for name, table in Project.load(folder).tables.items()}

    @server.tool()
    async def rehearse_migration(sql: str, ctx: Context) -> dict[str, Any]:
        """Run migration SQL on a throwaway production-sized database under app traffic.

        Returns verdict "safe" or "unsafe", how long the app would freeze, why, and, when one
        passed its own rehearsal, a safer version. Takes from 10 seconds to a few minutes.
        """
        done = 0

        def say(message: str) -> None:
            nonlocal done
            done += 1
            anyio.from_thread.run(ctx.report_progress, done, None, message)

        try:
            project = Project.load(folder)
            report = await anyio.to_thread.run_sync(pipeline.run, server_dsn, project, sql, say)
        except ShadowlockError as error:
            return {"verdict": "not_tested", "summary": str(error)}
        return report.to_dict()

    return server
