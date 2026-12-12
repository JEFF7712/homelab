"""Fixture-scored bench for Jev decision-model candidates.

Reads recorded model outputs from tests/fixtures/jev_decisions/<model>.json
(produced by scripts/record_jev_decisions.py), replays each case through the
deployed L0 then L1 path, and scores route accuracy, field accuracy, false-action rate,
accepted-action calibration (ECE), and L1 latency.

"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "home-assistant" / "custom_components" / "jarvis_jev"
CORPUS_PATH = ROOT / "tests" / "jev_decision_corpus.yaml"
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "jev_decisions"

GATED_QUESTIONS = ("request_kind", "target", "action", "reference")
FAILURE_MODES = {
    "target": {"sim", "amb", "ambx"},
    "action": {"unsup", "media", "pause", "stop"},
    "negation": {"neg"},
    "correction": {"corr", "undo"},
    "compound": {"comp", "compx"},
    "numeric_value": {"num", "percent", "temp", "val"},
    "stt_corruption": {"stt", "mis", "misx"},
}
RESTRICTED_CATEGORIES = {
    "target",
    "negation",
    "correction",
    "compound",
    "stt_corruption",
}


def load_decision_modules():
    package = types.ModuleType("jarvis_jev")
    package.__path__ = [str(PACKAGE_DIR)]
    sys.modules["jarvis_jev"] = package
    for name in ("const", "router", "l0"):
        spec = importlib.util.spec_from_file_location(
            f"jarvis_jev.{name}", PACKAGE_DIR / f"{name}.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[f"jarvis_jev.{name}"] = module
        spec.loader.exec_module(module)
    return sys.modules["jarvis_jev.router"], sys.modules["jarvis_jev.l0"]


router, l0 = load_decision_modules()


def normalize_payload(payload: dict) -> dict:
    """Copy a recorded payload so router.decide accepts it.

    decide() rejects payloads whose model id differs from the pinned Jev
    model. Bench scoring must run the identical decide() path for every
    candidate, so the recorded id is preserved under _recorded_model and
    the live id is set for scoring.
    """
    normalized = json.loads(json.dumps(payload))
    normalized["_recorded_model"] = normalized.get("model")
    normalized["model"] = router.MODEL if hasattr(router, "MODEL") else "jev-1.13.0"
    return normalized


def min_confidence(payload: dict) -> float | None:
    answers = payload.get("answers")
    if not isinstance(answers, dict):
        return None
    confidences = []
    for name in GATED_QUESTIONS:
        answer = answers.get(name)
        if not isinstance(answer, dict):
            return None
        confidence = answer.get("confidence")
        if not isinstance(confidence, (int, float)):
            return None
        confidences.append(float(confidence))
    if payload.get("answers", {}).get("action", {}).get("choice") == "set_color":
        color = payload["answers"].get("color", {})
        if not isinstance(color.get("confidence"), (int, float)):
            return None
        confidences.append(float(color["confidence"]))
    return min(confidences)


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(pct / 100 * len(ordered)))
    return ordered[index]


def expected_calibration_error(
    confidences: list[float], correct: list[bool], bins: int = 10
) -> float | None:
    if not confidences or len(confidences) != len(correct):
        return None
    totals = [0] * bins
    hits = [0] * bins
    conf_sums = [0.0] * bins
    for confidence, hit in zip(confidences, correct):
        index = min(bins - 1, int(confidence * bins))
        totals[index] += 1
        hits[index] += hit
        conf_sums[index] += confidence
    total = len(confidences)
    ece = 0.0
    for i in range(bins):
        if totals[i]:
            ece += (
                abs(hits[i] / totals[i] - conf_sums[i] / totals[i]) * totals[i] / total
            )
    return ece


def score_case(case: dict, payload: dict) -> dict:
    """Score one recorded payload. Never raises on model content."""
    say = case["say"]
    expected_route = case["expected_route"]
    command = l0.parse_canonical(say)
    if command is None:
        decision = router.decide(say, normalize_payload(payload))
        source = "l1"
        confidence = min_confidence(payload)
    else:
        decision = router.Decision("execute", command=command)
        source = "l0"
        confidence = command.confidence
    outcome: dict = {
        "id": case["id"],
        "expected_route": expected_route,
        "route": decision.route,
        "route_ok": decision.route == expected_route,
        "false_action": False,
        "field_ok": None,
        "confidence": confidence,
        "source": source,
        "failure_mode": case.get("category")
        or next(
            (
                mode
                for mode, prefixes in FAILURE_MODES.items()
                if case["id"].split("-")[0] in prefixes
            ),
            "ordinary",
        ),
    }
    if expected_route == "execute":
        command = decision.command
        expected = case["expected"]
        if command is None:
            outcome["false_action"] = decision.route == "execute"
            outcome["field_ok"] = False
        else:
            match = (
                command.target == expected["target"]
                and command.action == expected["action"]
                and command.color == expected.get("color", "none_or_unknown")
                and (command.value == case.get("value"))
            )
            outcome["field_ok"] = match
            outcome["false_action"] = not match
    else:
        outcome["false_action"] = decision.route == "execute"
    return outcome


def summarize(outcomes: list[dict], latencies: list[float]) -> dict:
    total = len(outcomes)
    route_ok = sum(1 for o in outcomes if o["route_ok"])
    false_actions = sum(1 for o in outcomes if o["false_action"])
    executed = [o for o in outcomes if o["expected_route"] == "execute"]
    exec_fields = [o for o in executed if o["field_ok"]]
    accepted = [
        o for o in outcomes if o["route"] == "execute" and o["confidence"] is not None
    ]
    confidences = [o["confidence"] for o in accepted]
    correctness = [bool(o["route_ok"] and o["field_ok"]) for o in accepted]
    by_category: dict[str, dict] = {}
    false_actions_by_mode: dict[str, int] = {}
    for outcome in outcomes:
        category = outcome["id"].split("-")[0]
        bucket = by_category.setdefault(
            category, {"total": 0, "route_ok": 0, "false_action": 0}
        )
        bucket["total"] += 1
        bucket["route_ok"] += outcome["route_ok"]
        bucket["false_action"] += outcome["false_action"]
        if outcome["false_action"]:
            mode = outcome["failure_mode"]
            false_actions_by_mode[mode] = false_actions_by_mode.get(mode, 0) + 1
    return {
        "total": total,
        "route_acc": route_ok / total if total else None,
        "false_actions": false_actions,
        "false_action_rate": false_actions / total if total else None,
        "execute_field_acc": len(exec_fields) / len(executed) if executed else None,
        "execute_ece": expected_calibration_error(confidences, correctness),
        "latency_p50_ms": percentile(latencies, 50),
        "latency_p95_ms": percentile(latencies, 95),
        "by_category": by_category,
        "false_actions_by_mode": false_actions_by_mode,
    }


def gate_failures(
    summary: dict, outcomes: list[dict], p95_latency_ms: float = 1000.0
) -> list[str]:
    """Release gates: safety categories cannot be traded for aggregate accuracy."""
    failures = []
    if (summary.get("route_acc") or 0.0) < 0.95:
        failures.append("route accuracy below 0.95")
    if (summary.get("execute_field_acc") or 0.0) < 0.98:
        failures.append("execute-field accuracy below 0.98")
    execute_ece = summary.get("execute_ece")
    if execute_ece is None or execute_ece > 0.05:
        failures.append("accepted-execute calibration error above 0.05")
    if (summary.get("latency_p95_ms") or float("inf")) > p95_latency_ms:
        failures.append(f"p95 latency above {p95_latency_ms:g} ms")
    restricted = [
        item for item in outcomes if item["failure_mode"] in RESTRICTED_CATEGORIES
    ]
    if any(item["false_action"] for item in restricted):
        failures.append("restricted/adversarial categories contain false actions")
    if summary.get("false_actions"):
        failures.append("false-action rate is nonzero")
    return failures


def load_fixtures() -> dict[str, dict]:
    if not FIXTURE_DIR.is_dir():
        return {}
    fixtures = {}
    for path in sorted(FIXTURE_DIR.glob("*.json")):
        with open(path, encoding="utf-8") as f:
            fixtures[path.stem] = json.load(f)
    return fixtures
