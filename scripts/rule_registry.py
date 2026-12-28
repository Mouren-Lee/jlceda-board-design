"""Load and evaluate the machine-readable JLCEDA constraint registry."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SCHEMA_ID = "jlceda-constraints-v1"
DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parents[1] / "rules" / "constraints.json"
VALID_OPERATORS = {"==", "!=", "<", "<=", ">", ">="}
VALID_ENFORCEMENT = {"hard", "advisory"}
MISSING = object()


class RegistryError(ValueError):
    """Raised when the constraint registry is missing or malformed."""


def resolve_registry_path(path: Optional[Path] = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.environ.get("JLCEDA_CONSTRAINTS_PATH")
    return Path(override) if override else DEFAULT_REGISTRY_PATH


def _validate_conditions(conditions: Any, label: str) -> None:
    if conditions is None:
        return
    if not isinstance(conditions, list):
        raise RegistryError(f"{label} must be a list")
    for index, condition in enumerate(conditions):
        if not isinstance(condition, dict):
            raise RegistryError(f"{label}[{index}] must be an object")
        if not isinstance(condition.get("path"), str) or not condition["path"]:
            raise RegistryError(f"{label}[{index}].path is required")
        if "equals" not in condition:
            raise RegistryError(f"{label}[{index}].equals is required")


def validate_registry(registry: Any) -> Dict[str, Any]:
    if not isinstance(registry, dict):
        raise RegistryError("registry root must be an object")
    if registry.get("schema") != SCHEMA_ID:
        raise RegistryError(
            f"registry schema must be {SCHEMA_ID!r}, got {registry.get('schema')!r}"
        )
    if not isinstance(registry.get("version"), str) or not registry["version"]:
        raise RegistryError("registry version is required")
    thresholds = registry.get("thresholds")
    if not isinstance(thresholds, dict):
        raise RegistryError("registry thresholds must be an object")
    for name, value in thresholds.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RegistryError(f"threshold {name!r} must be numeric")
    rules = registry.get("rules")
    if not isinstance(rules, list) or not rules:
        raise RegistryError("registry rules must be a non-empty list")
    seen = set()
    for index, rule in enumerate(rules):
        label = f"rules[{index}]"
        if not isinstance(rule, dict):
            raise RegistryError(f"{label} must be an object")
        rule_id = rule.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            raise RegistryError(f"{label}.id is required")
        if rule_id in seen:
            raise RegistryError(f"duplicate rule id: {rule_id}")
        seen.add(rule_id)
        if rule.get("enforcement") not in VALID_ENFORCEMENT:
            raise RegistryError(f"{rule_id}.enforcement must be hard or advisory")
        if rule.get("status") not in ("active", "planned"):
            raise RegistryError(f"{rule_id}.status must be active or planned")
        if rule.get("status") != "active":
            continue
        if not isinstance(rule.get("metric"), str) or not rule["metric"]:
            raise RegistryError(f"{rule_id}.metric is required for active rules")
        if rule.get("operator") not in VALID_OPERATORS:
            raise RegistryError(f"{rule_id}.operator is invalid")
        threshold = rule.get("threshold")
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            raise RegistryError(f"{rule_id}.threshold must be numeric")
        _validate_conditions(rule.get("when"), f"{rule_id}.when")
        _validate_conditions(rule.get("requires"), f"{rule_id}.requires")
    return registry


def load_registry(path: Optional[Path] = None) -> Tuple[Dict[str, Any], Path]:
    """Load and validate the registry, returning (registry, resolved_path)."""
    resolved = resolve_registry_path(path)
    try:
        raw = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise RegistryError(f"cannot read constraint registry {resolved}: {exc}") from exc
    try:
        registry = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RegistryError(f"invalid JSON in {resolved}: {exc}") from exc
    return validate_registry(registry), resolved


def load_thresholds(path: Optional[Path] = None) -> Dict[str, float]:
    registry, _ = load_registry(path)
    return {key: float(value) for key, value in registry["thresholds"].items()}


def get_threshold(name: str, default: Optional[float] = None, path: Optional[Path] = None) -> float:
    """Return one threshold; fail closed when a registry exists or is explicitly selected."""
    try:
        thresholds = load_thresholds(path)
    except RegistryError:
        explicit_override = path is not None or bool(
            os.environ.get("JLCEDA_CONSTRAINTS_PATH")
        )
        if explicit_override or DEFAULT_REGISTRY_PATH.exists():
            raise
        if default is not None:
            return float(default)
        raise
    if name not in thresholds:
        if default is not None:
            return float(default)
        raise RegistryError(f"unknown threshold: {name}")
    return thresholds[name]


def get_path(context: Dict[str, Any], dotted_path: str) -> Any:
    current: Any = context
    for token in dotted_path.split("."):
        if isinstance(current, dict) and token in current:
            current = current[token]
            continue
        if isinstance(current, list) and token.isdigit():
            index = int(token)
            if 0 <= index < len(current):
                current = current[index]
                continue
        return MISSING
    return current


def _conditions_match(conditions: Optional[Iterable[Dict[str, Any]]], context: Dict[str, Any]) -> bool:
    for condition in conditions or []:
        expected = condition["equals"]
        observed = get_path(context, condition["path"])
        if observed is MISSING or observed != expected:
            return False
    return True


def compare(observed: Any, operator: str, expected: Any) -> bool:
    if isinstance(observed, (int, float)) and not isinstance(observed, bool) and isinstance(
        expected, (int, float)
    ) and not isinstance(expected, bool):
        left, right = float(observed), float(expected)
    else:
        left, right = observed, expected
    if operator == "==":
        return left == right
    if operator == "!=":
        return left != right
    if operator == "<":
        return left < right
    if operator == "<=":
        return left <= right
    if operator == ">":
        return left > right
    if operator == ">=":
        return left >= right
    raise RegistryError(f"unsupported operator: {operator}")


def evaluate_rules(
    registry: Dict[str, Any],
    context: Dict[str, Any],
    scope: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Evaluate active rules against a report context and preserve evidence fields."""
    results: List[Dict[str, Any]] = []
    for rule in registry.get("rules", []):
        if rule.get("status") != "active":
            continue
        if scope is not None and rule.get("scope") != scope:
            continue
        result: Dict[str, Any] = {
            "id": rule["id"],
            "title": rule.get("title", rule["id"]),
            "description": rule.get("description", ""),
            "enforcement": rule.get("enforcement"),
            "severity": rule.get("severity"),
            "source": rule.get("source"),
            "metric": rule.get("metric"),
            "operator": rule.get("operator"),
            "threshold": rule.get("threshold"),
            "unit": rule.get("unit"),
            "evidence_fields": list(rule.get("evidence_fields") or []),
        }
        if not _conditions_match(rule.get("when"), context):
            result["status"] = "not_applicable"
            result["observed"] = get_path(context, rule["metric"])
            if result["observed"] is MISSING:
                result["observed"] = None
            results.append(result)
            continue
        if not _conditions_match(rule.get("requires"), context):
            result["status"] = "unverified"
            result["observed"] = get_path(context, rule["metric"])
            if result["observed"] is MISSING:
                result["observed"] = None
            result["reason"] = "required coverage data is unavailable"
            results.append(result)
            continue
        observed = get_path(context, rule["metric"])
        if observed is MISSING or observed is None:
            result["status"] = "unverified"
            result["observed"] = None
            result["reason"] = f"metric path is unavailable: {rule['metric']}"
            results.append(result)
            continue
        result["observed"] = observed
        result["status"] = (
            "pass"
            if compare(observed, rule["operator"], rule["threshold"])
            else "fail"
        )
        results.append(result)
    return results
