from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from scripts.netbird_agent_workspaces import ReconcileError, build_plan

MANIFEST = json.loads(
    (
        Path(__file__).resolve().parents[1] / "config/netbird/agent-workspaces.json"
    ).read_text()
)
# The API fixtures below model these two workspaces.
MANIFEST["workspaces"] = [
    workspace for workspace in MANIFEST["workspaces"] if workspace["id"] != "rupan2"
]


def api_state() -> tuple[list[dict[str, Any]], ...]:
    networks = [{"id": "network-id", "name": "agent-workspaces"}]
    peers = [
        {"id": "router-id", "name": "adguard-netbird-01"},
        {"id": "rupan-peer-id", "name": "laptop-nixos"},
        {"id": "dalh81rl0ubs73c198v0", "name": "HPSPECTRE - Sam"},
        {"id": "dbv2eq5kf8rc73eem090", "name": "pop-os"},
        {"id": "dcpi4lo4fkgc73d1dv20", "name": "pop-os"},
    ]
    routers = [
        {
            "peer": "router-id",
            "enabled": True,
            "masquerade": True,
            "metric": 9999,
        }
    ]
    resources = [
        {
            "id": "sam-resource-id",
            "name": "sam-workspace",
            "address": "172.31.10.6/32",
            "enabled": True,
            "groups": None,
        }
    ]
    policies = [
        {
            "id": "sam-policy-id",
            "name": "sam-to-workspace",
            "enabled": True,
            "rules": [
                {
                    "name": "sam-to-workspace",
                    "enabled": True,
                    "action": "accept",
                    "bidirectional": False,
                    "protocol": "tcp",
                    "ports": ["22", "443"],
                    "sources": [
                        {"id": "sam-group-id", "name": "Sam", "peers_count": 3}
                    ],
                    "destinationResource": {"id": "sam-resource-id", "type": "host"},
                }
            ],
        }
    ]
    groups = [
        {
            "id": "sam-group-id",
            "name": "Sam",
            "peers": [
                {"id": "dalh81rl0ubs73c198v0"},
                {"id": "dbv2eq5kf8rc73eem090"},
                {"id": "dcpi4lo4fkgc73d1dv20"},
            ],
        }
    ]
    return networks, peers, routers, resources, policies, groups


class NetBirdPlanTests(unittest.TestCase):
    def test_plan_adds_only_rupan_resource_and_policy(self) -> None:
        plan = build_plan(MANIFEST, *api_state())

        self.assertEqual(
            [action[:2] for action in plan],
            [
                ("create-resource", "rupan-workspace"),
                ("create-policy", "rupan-to-workspace"),
                ("create-policy", "rupan-to-workspace-udp"),
            ],
        )
        self.assertEqual(plan[0][2]["address"], "172.31.10.2/32")
        rule = plan[1][2]["rules"][0]
        self.assertEqual(
            rule["sourceResource"], {"id": "rupan-peer-id", "type": "peer"}
        )
        self.assertEqual(
            rule["destinationResource"],
            {"id": "planned:rupan-workspace", "type": "host"},
        )
        udp_rule = plan[2][2]["rules"][0]
        self.assertEqual(udp_rule["protocol"], "udp")
        self.assertEqual(udp_rule["port_ranges"], [{"start": 60000, "end": 61000}])
        self.assertNotIn("ports", udp_rule)

    def test_plan_rejects_a_router_peer_drift(self) -> None:
        networks, peers, routers, resources, policies, groups = api_state()
        routers[0]["peer"] = "unexpected-peer"

        with self.assertRaisesRegex(ReconcileError, "router"):
            build_plan(MANIFEST, networks, peers, routers, resources, policies, groups)

    def test_plan_rejects_source_group_membership_drift(self) -> None:
        state = list(api_state())
        state[5][0]["peers"] = state[5][0]["peers"][:2]

        with self.assertRaisesRegex(ReconcileError, "membership differs"):
            build_plan(MANIFEST, *state)

    def _rupan_tcp_only_state(self) -> tuple[list[dict[str, Any]], ...]:
        networks, peers, routers, resources, policies, groups = api_state()
        resources.append(
            {
                "id": "rupan-resource-id",
                "name": "rupan-workspace",
                "address": "172.31.10.2/32",
                "enabled": True,
                "groups": [],
            }
        )
        policies.append(
            {
                "id": "rupan-policy-id",
                "name": "rupan-to-workspace",
                "enabled": True,
                "rules": [
                    {
                        "name": "rupan-to-workspace",
                        "enabled": True,
                        "action": "accept",
                        "bidirectional": False,
                        "protocol": "tcp",
                        "ports": ["22", "443"],
                        "sourceResource": {"id": "rupan-peer-id", "type": "peer"},
                        "destinationResource": {
                            "id": "rupan-resource-id",
                            "type": "host",
                        },
                    }
                ],
            }
        )
        return networks, peers, routers, resources, policies, groups

    def test_plan_creates_udp_policy_when_missing(self) -> None:
        plan = build_plan(MANIFEST, *self._rupan_tcp_only_state())

        self.assertEqual(
            [action[:2] for action in plan],
            [("create-policy", "rupan-to-workspace-udp")],
        )
        body = plan[0][2]
        self.assertEqual(body["rules"][0]["protocol"], "udp")
        self.assertEqual(
            body["rules"][0]["port_ranges"], [{"start": 60000, "end": 61000}]
        )

    def test_plan_rejects_policy_with_an_undeclared_extra_rule(self) -> None:
        state = self._rupan_tcp_only_state()
        state[4][1]["rules"].append(
            {
                "name": "rupan-to-workspace-extra",
                "enabled": True,
                "action": "accept",
                "bidirectional": False,
                "protocol": "tcp",
                "ports": ["22"],
                "sourceResource": {"id": "rupan-peer-id", "type": "peer"},
                "destinationResource": {
                    "id": "rupan-resource-id",
                    "type": "host",
                },
            }
        )

        with self.assertRaisesRegex(
            ReconcileError, "policy rupan-to-workspace differs"
        ):
            build_plan(MANIFEST, *state)

    def test_plan_rejects_broader_existing_workspace_policy(self) -> None:
        networks, peers, routers, resources, policies, groups = api_state()
        resources.append(
            {
                "id": "rupan-resource-id",
                "name": "rupan-workspace",
                "address": "172.31.10.2/32",
                "enabled": True,
                "groups": [],
            }
        )
        policies.append(
            {
                "id": "rupan-policy-id",
                "name": "rupan-to-workspace",
                "enabled": True,
                "rules": [
                    {
                        "name": "rupan-to-workspace",
                        "enabled": True,
                        "action": "accept",
                        "bidirectional": True,
                        "protocol": "tcp",
                        "ports": ["22", "443"],
                        "sourceResource": {"id": "rupan-peer-id", "type": "peer"},
                        "destinationResource": {
                            "id": "rupan-resource-id",
                            "type": "host",
                        },
                    }
                ],
            }
        )

        with self.assertRaisesRegex(
            ReconcileError, "policy rupan-to-workspace differs"
        ):
            build_plan(MANIFEST, networks, peers, routers, resources, policies, groups)
