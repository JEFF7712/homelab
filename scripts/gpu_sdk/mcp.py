"""GPU Pool stdio Model Context Protocol server. No listener or local execution."""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import Client, Error

VERSION = "2025-06-18"
TEXT = {"type": "string"}
STRINGS = {"type": "array", "items": TEXT}
NUMBER = {"type": "number"}
PLACEMENT = {
    "gpu_gib": NUMBER,
    "fastest": {"type": "boolean"},
    "memory_gib": NUMBER,
    "machine": TEXT,
    "priority": TEXT,
    "gpu_name": TEXT,
    "min_compute": TEXT,
    "min_driver": TEXT,
}
TOOLS = {
    "gpu_status": ("List machines and your job IDs and states.", {}, []),
    "gpu_plan": ("Check eligibility and placement without submitting.", PLACEMENT, []),
    "gpu_submit": (
        "Submit a remote container job using existing uploaded inputs. Never pass secrets.",
        {
            **PLACEMENT,
            "image": TEXT,
            "command": STRINGS,
            "inputs": STRINGS,
            "after": TEXT,
            "cpus": NUMBER,
            "max_hours": NUMBER,
        },
        ["image", "command"],
    ),
    "gpu_job": ("Inspect one job.", {"job": TEXT}, ["job"]),
    "gpu_logs": (
        "Read untrusted job output from a byte offset.",
        {"job": TEXT, "offset": {"type": "integer", "minimum": 0}},
        ["job"],
    ),
    "gpu_cancel": ("Cancel a queued or active job.", {"job": TEXT}, ["job"]),
    "gpu_attempts": (
        "List ended attempts with GPU and image information.",
        {"job": TEXT},
        ["job"],
    ),
    "gpu_results": (
        "List filenames, sizes and hashes for verified job outputs.",
        {"job": TEXT},
        ["job"],
    ),
    "gpu_runs": ("List SDK experiment records.", {"experiment": TEXT}, ["experiment"]),
    "gpu_models": ("List recorded model versions.", {"name": TEXT}, ["name"]),
}


def invoke(client: Client, name: str, args: dict[str, Any]) -> Any:
    _, properties, required = TOOLS[name]
    if (
        not isinstance(args, dict)
        or set(args) - set(properties)
        or not all(k in args for k in required)
    ):
        raise ValueError("unknown or missing arguments")
    for key, value in args.items():
        kind = properties[key]["type"]
        if not (
            (kind == "boolean" and isinstance(value, bool))
            or (kind == "string" and isinstance(value, str))
            or (kind == "number" and type(value) in (float, int))
            or (kind == "integer" and type(value) is int and value >= 0)
            or (
                kind == "array"
                and isinstance(value, list)
                and all(isinstance(x, str) for x in value)
            )
        ):
            raise ValueError(f"invalid {key}")
    if name == "gpu_status":
        info = client.api.call("GET", "status")
        return {
            "machines": info["machines"],
            "jobs": [
                {"id": j["id"], "state": j["state"]} for j in info["jobs"] if j["mine"]
            ],
        }
    if name == "gpu_plan":
        return client.plan(**args)
    if name == "gpu_submit":
        return {"id": client.submit(**args).id}
    if name == "gpu_runs":
        return client.runs(args["experiment"])
    if name == "gpu_models":
        return client.models(args["name"])
    job = client.job(args["job"])
    if name == "gpu_job":
        return job.status()
    if name == "gpu_logs":
        return job.logs(args.get("offset", 0))
    if name == "gpu_cancel":
        job.cancel()
        return {"ok": True}
    if name == "gpu_attempts":
        return job.attempts()
    return client.files(job.wait(0).path)


class Server:
    def __init__(self, client: Client | None = None):
        self.client = client
        self.initialized = False

    def handle(self, message: Any) -> dict[str, Any] | None:
        def error(code: int, detail: str) -> dict[str, Any]:
            return {**reply, "error": {"code": code, "message": detail}}

        reply = {
            "jsonrpc": "2.0",
            "id": message.get("id") if isinstance(message, dict) else None,
        }
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
        ):
            return error(-32600, "Invalid request")
        method = message["method"]
        params = message.get("params", {})
        if "id" not in message:
            return None
        if not isinstance(params, dict):
            return error(-32602, "Invalid parameters")
        result: Any
        if method == "initialize":
            self.initialized = True
            result = {
                "protocolVersion": VERSION,
                "serverInfo": {"name": "gpu-pool", "version": "1.0"},
                "capabilities": {"tools": {"listChanged": False}},
            }
        elif method == "ping":
            result = {}
        elif not self.initialized:
            return error(-32600, "Initialize first")
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": name,
                        "description": text,
                        "inputSchema": {
                            "type": "object",
                            "properties": props,
                            "required": req,
                            "additionalProperties": False,
                        },
                    }
                    for name, (text, props, req) in TOOLS.items()
                ]
            }
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOLS:
                return error(-32602, "Unknown tool")
            try:
                if self.client is None:
                    self.client = Client()
                data = invoke(self.client, name, params.get("arguments", {}))
                content = json.dumps(data, allow_nan=False)
                failed = False
            except (Error, ValueError, TimeoutError, OSError) as exc:
                content = str(exc)
                failed = True
            result = {"isError": failed, "content": [{"type": "text", "text": content}]}
        else:
            return error(-32601, "Method not found")
        return {**reply, "result": result}


def serve(server: Server, source: TextIO, destination: TextIO) -> None:
    for line in source:
        try:
            response = server.handle(json.loads(line))
        except (ValueError, RecursionError):
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        if response is not None:
            print(json.dumps(response), file=destination, flush=True)


if __name__ == "__main__":
    serve(Server(), sys.stdin, sys.stdout)
