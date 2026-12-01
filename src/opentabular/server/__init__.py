"""`otab serve` and `otab mcp`.

    app     HTTP routes and the server
    api     request and response shapes of the query endpoints
    auth    sign-in checks
    holder  the loaded project, reloaded when its files change
    mcp     the MCP server for AI clients
    web/    the explorer, dashboards and data pages, and the JavaScript client
"""
from opentabular.server.app import make_handler, make_server  # noqa: F401
from opentabular.server.auth import SignInGuard  # noqa: F401
from opentabular.server.holder import ProjectHolder  # noqa: F401
