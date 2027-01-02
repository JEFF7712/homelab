"""A module missing from the hub's pages or the ConfigMap leaves a blank dashboard."""

import re
from urllib.request import urlopen

from tests.test_gpu_hub import APP, HubCase, hub_module


class DashboardTests(HubCase):
    def test_every_module_the_page_loads_is_served_and_shipped(self) -> None:
        shipped = (APP.parent / "kustomization.yaml").read_text()
        waiting, seen = ["/"], set()
        while waiting:
            path = waiting.pop()
            if path in seen:
                continue
            seen.add(path)
            with urlopen(self.url + path, timeout=10) as reply:
                text = reply.read().decode()
                kind = reply.headers["Content-Type"]
            self.assertIn("html" if path == "/" else "javascript", kind)
            self.assertIn(f"- app/{hub_module.PAGES[path][0]}\n", shipped)
            waiting += re.findall(
                r'(?:from |import\(|import |<script[^>]* src=)"(/[^"]+)"', text
            )
        self.assertEqual(seen, {"/", *(f"/{name}.js" for name in hub_module.MODULES)})
