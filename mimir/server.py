"""Mimir as an MCP server, the open standard most AI coding tools speak
(Claude Code, Gemini CLI, Codex CLI, Cursor, VS Code Copilot, ...).

Two transports:
  stdio  the AI tool starts Mimir itself (most tools; the default)
  http   Mimir runs as a local web service the AI connects to by URL

Run with the CLI:  mimir serve <project>   or   mimir serve <project> --http
"""
from __future__ import annotations

import hmac
import ipaddress
import os

from mcp.server.mcpserver import MCPServer

from .api import Mimir


# Tool descriptions are sent to the AI at the start of every session, so they
# are kept short: every character here costs tokens in every conversation.
SERVER_NOTE = ("Structured access to the Python/Java project at {root}. Read with outline/get_symbol "
               "instead of whole files. For small edits use your own edit tool, then call check; "
               "replace_symbol rewrites a whole symbol. Names: 'f', 'Class.method', 'path:Class.method', "
               "'Cart.add@27' for an overload.")


def build(m: Mimir) -> MCPServer:
    mcp = MCPServer("mimir", instructions=SERVER_NOTE.format(root=m.root))

    def tool(description: str):
        # results are plain text, so no output schema (it would only add tokens)
        return mcp.tool(description=description, structured_output=False)

    @tool("Map of the project: each file with its classes, methods and functions.")
    def repo_map() -> str:
        return m.repo_map()

    @tool("A file's signatures, doc lines and line ranges, without bodies.")
    def outline(file: str) -> str:
        return m.outline(file)

    @tool("Source of one function, method or class, with line numbers.")
    def get_symbol(name: str) -> str:
        return m.get_symbol(name)

    @tool("Every call site of a function or method (matched by name).")
    def who_calls(name: str) -> str:
        return m.who_calls(name)

    @tool("Rewrite a whole function/method/class (signature included). Refuses broken syntax; "
          "runs related tests. For a few changed lines, use your own edit tool and then check.")
    def replace_symbol(name: str, new_source: str) -> str:
        return m.replace_symbol(name, new_source)

    @tool("Add a function/method/class to a file: into=CLASS, after=NAME, or at the end. "
          "Indentation handled; refuses broken syntax; runs related tests.")
    def insert_symbol(file: str, new_source: str, after: str = "", into: str = "") -> str:
        return m.insert_symbol(file, new_source, after=after or None, into=into or None)

    @tool("Create a new file. Never overwrites; refuses code that does not parse.")
    def create_file(path: str, content: str) -> str:
        return m.create_file(path, content)

    @tool("Syntax, lint and tests: for the given files and their related tests, or everything if none.")
    def check(files: list[str] = []) -> str:  # noqa: B006 - never mutated
        return m.check(files or None)

    @tool("Snapshot the project before a risky change.")
    def checkpoint(label: str = "") -> str:
        return m.checkpoint(label)

    @tool("List saved checkpoints.")
    def list_checkpoints() -> str:
        return m.list_checkpoints()

    @tool("Diff of everything changed since a checkpoint.")
    def diff_since(checkpoint_id: str) -> str:
        return m.diff_since(checkpoint_id)

    @tool("Roll back to a checkpoint (itself undoable).")
    def restore(checkpoint_id: str) -> str:
        return m.restore(checkpoint_id)

    return mcp


class _BearerAuth:
    """Tiny ASGI wrapper: every HTTP request must carry 'Authorization: Bearer <token>'."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            given = headers.get(b"authorization", b"")
            if not hmac.compare_digest(given, b"Bearer " + self.token):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain"), (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": b"Missing or wrong Mimir token"})
                return
        await self.app(scope, receive, send)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def serve_stdio(m: Mimir) -> None:
    build(m).run("stdio")


def serve_http(m: Mimir, host: str = "127.0.0.1", port: int = 8000,
               allow_hosts: list[str] | None = None) -> None:
    """Serve MCP over HTTP at http://host:port/mcp.
    MIMIR_TOKEN, if set, is required as a Bearer token. It is mandatory when
    listening beyond this computer, since Mimir can edit files and run tests."""
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    token = os.environ.get("MIMIR_TOKEN", "")
    if not _is_loopback(host) and not token:
        raise SystemExit("Refusing to listen on a non-local address without MIMIR_TOKEN set.")

    allowed = [f"127.0.0.1:{port}", f"localhost:{port}", *(allow_hosts or [])]
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=allowed,
                                         allowed_origins=[f"http://{h}" for h in allowed] +
                                                         [f"https://{h}" for h in allowed])
    app = build(m).streamable_http_app(host=host, transport_security=security)
    if token:
        app = _BearerAuth(app, token)
    print(f"Mimir MCP over HTTP: http://{host}:{port}/mcp  (token {'required' if token else 'off'})")
    uvicorn.run(app, host=host, port=port, log_level="warning")


def main():
    """Backward-compatible entry: python -m mimir.server <project>"""
    from .cli import main as cli_main
    import sys
    cli_main(["serve", *sys.argv[1:]])


if __name__ == "__main__":
    main()
