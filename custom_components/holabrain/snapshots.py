"""Keep a pair of diagnostic observations in each account's coordinator."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

SNAPSHOT_SLOTS = ("a", "b")


def _json_equal(left: Any, right: Any) -> bool:
    """Compare JSON values recursively with distinct boolean and number types."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _json_equal(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    return left == right


class SnapshotStore:
    """Keep independent copies of redacted observations for each appliance."""

    def __init__(self) -> None:
        self._by_device: dict[str, dict[str, dict[str, Any]]] = {}

    def capture(self, thing_code: str, slot: str, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Replace one slot and return an independent copy of the captured report."""
        if slot not in SNAPSHOT_SLOTS:
            raise ValueError(f"Unknown snapshot slot: {slot}")
        report = deepcopy(snapshot)
        self._by_device.setdefault(thing_code, {})[slot] = report
        return deepcopy(report)

    def export(self, thing_code: str) -> dict[str, Any]:
        """Return the pair and compare fields when both captures have cached status."""
        slots = self._by_device.get(thing_code, {})
        a = slots.get("a")
        b = slots.get("b")
        before = a.get("status") if a is not None else None
        after = b.get("status") if b is not None else None
        changes: dict[str, dict[str, Any]] = {}
        if before is not None and after is not None:
            for key in sorted(before.keys() | after.keys()):
                if key in before and key in after and _json_equal(before[key], after[key]):
                    continue
                changes[key] = {
                    slot: status[key]
                    for slot, status in (("a", before), ("b", after))
                    if key in status
                }
        return deepcopy({"a": a, "b": b, "changes": changes})

    def forget(self, thing_code: str) -> None:
        """Discard the captures for an appliance removed from the account."""
        self._by_device.pop(thing_code, None)

    def clear(self) -> None:
        """Discard all captures when the account unloads."""
        self._by_device.clear()
