"""Source-qualified state names, classification rules and local transitions."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from tree_sitter import Node

VALUE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}")
AXIS = re.compile(r"(?:state|status|phase|stage|power|operator|mode|lock)$", re.I)


def scalar(n: Node | None) -> str:
    if n is None or n.type not in {"number", "string", "true", "false"}:
        return ""
    text = n.text.decode().strip("'\"")
    return text if VALUE.fullmatch(text) else ""


def walk(root: Node, skip: set[str] | None = None) -> Iterator[Node]:
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        if not skip or node.type not in skip or node == root:
            pending.extend(reversed(node.named_children))


def ancestor(n: Node, *kinds: str) -> Node | None:
    parent = n.parent
    while parent and parent.type not in kinds:
        parent = parent.parent
    return parent


@dataclass
class Machine:
    namespace: str = ""
    module: int | None = None
    sources: dict = field(default_factory=dict)
    states: dict = field(default_factory=dict)
    rules: list[dict] = field(default_factory=list)
    transitions: list[dict] = field(default_factory=list)

    def at(self, n: Node) -> dict:
        row, col = n.start_point
        return {"source": self.namespace, "line": row + 1, "column": col + 1, "module": self.module}

    def state(self, axis: str, name: str, site: Node, label: str = "") -> str:
        key = f"{self.namespace}.{axis}.{name}"
        entry = self.states.setdefault(key, {"axis": axis, "name": name, "at": self.at(site)})
        if label:
            entry["label"] = label
        return key

    def rule(self, target: str, guard: str, site: Node, kind: str) -> None:
        self.rules.append({"target": target, "guard": guard, "kind": kind, "at": self.at(site)})

    def action(
        self,
        source: str | None,
        target: str | None,
        event: str,
        site: Node,
        guard: str = "",
        command: dict | None = None,
        writes: list[dict] | None = None,
    ) -> None:
        self.transitions.append(
            {
                "source": source,
                "target": target,
                "event": event,
                "guard": guard,
                "command": command or {},
                "kind": "local" if target else "request",
                "writes": writes or [],
                "at": self.at(site),
            }
        )
