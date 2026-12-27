"""Minimal read-only stdio MCP server for the OpenCode acceptance check."""

import json
import sys
import tomllib
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
TOOL = {
    "name": "get_project_version",
    "description": "Read the Lagoa version from pyproject.toml",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
}


def reply(request: dict[str, Any]) -> dict[str, Any]:
    method = request.get("method")
    params = request.get("params", {})
    response = {"jsonrpc": "2.0", "id": request["id"]}
    if method == "initialize":
        response["result"] = {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "version", "version": "1.0.0"},
        }
    elif method == "tools/list":
        response["result"] = {"tools": [TOOL]}
    elif method == "tools/call" and params.get("name") == TOOL["name"] and not params.get("arguments"):
        with PROJECT.open("rb") as file:
            version = tomllib.load(file)["project"]["version"]
        response["result"] = {"content": [{"type": "text", "text": version}]}
    elif method == "ping":
        response["result"] = {}
    else:
        response["error"] = {"code": -32601, "message": "Unsupported request"}
    return response


if __name__ == "__main__":
    for line in sys.stdin:
        request = json.loads(line)
        if "id" in request:
            print(json.dumps(reply(request)), flush=True)
