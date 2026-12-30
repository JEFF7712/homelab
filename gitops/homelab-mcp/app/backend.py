"""Bounded, fixed-destination reads. Never forward the service token on a redirect."""

import json
import ssl
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
HOSTS = {
    "forgejo": "http://forgejo.cloudflare.svc:3000/api/v1/repos/JEFF7712/homelab",
    "woodpecker": "http://woodpecker.cloudflare.svc:8000/api/repos/1",
    "relay": "http://observations.homelab-mcp:8081",
    "kube": "https://kubernetes.default.svc",
    "alerts": "http://kube-prometheus-stack-alertmanager.observability:9093",
    "prom": "http://kube-prometheus-stack-prometheus.observability:9090",
    "loki": "http://loki.observability:3100",
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:
        return None


def read(service: str, path: str, raw: bool = False, **params: Any) -> Any:
    request = urllib.request.Request(HOSTS[service] + path + "?" + urlencode(params))
    handlers = [NoRedirect(), urllib.request.ProxyHandler({})]
    if service in ("forgejo", "woodpecker"):
        scheme = "token " if service == "forgejo" else "Bearer "
        request.add_header(
            "Authorization", scheme + (Path("/sources") / service).read_text().strip()
        )
    if service == "kube":
        request.add_header(
            "Authorization", "Bearer " + (SA / "token").read_text().strip()
        )
        handlers.append(
            urllib.request.HTTPSHandler(
                context=ssl.create_default_context(cafile=str(SA / "ca.crt"))
            )
        )
    with urllib.request.build_opener(*handlers).open(request, timeout=15) as response:
        body = response.read(8_388_609)
    if len(body) > 8_388_608:
        raise ValueError("Narrow the query")
    return body.decode(errors="replace") if raw else json.loads(body)


def metric(expr: str, window: int = 0, step: int = 60) -> Any:
    now = int(time.time())
    params = (
        {"start": now - window, "end": now, "step": max(step, window // 1000)}
        if window
        else {}
    )
    return read(
        "prom",
        "/api/v1/query_range" if window else "/api/v1/query",
        query=expr,
        timeout="14s",
        limit=500,
        **params,
    )["data"]["result"][:500]
