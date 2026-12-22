"""Shared types and schemas for the Zhengli built-in Local File Agent Harness."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolSpec:
    """OpenAI-compatible function tool specification decoupled from runner internals."""

    name: str
    description: str
    parameters: dict[str, Any]
    readonly: bool
    handler: Callable[[dict[str, Any], Any], dict[str, Any]]

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass
class Citation:
    """Grounded file/volume reference attached to an assistant answer."""

    index: int
    ref: str
    item_id: str = ""
    name: str = ""
    path: str = ""
    media_kind: str = ""
    size_bytes: int = 0
    volume_id: str = ""
    volume_label: str = ""
    mount_letter: str = ""
    is_online: bool = True
    sensitive: bool = False
    location: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "ref": self.ref,
            "item_id": self.item_id,
            "name": self.name,
            "path": self.path,
            "media_kind": self.media_kind,
            "size_bytes": self.size_bytes,
            "volume_id": self.volume_id,
            "volume_label": self.volume_label,
            "mount_letter": self.mount_letter,
            "is_online": self.is_online,
            "sensitive": self.sensitive,
            "location": self.location,
        }


@dataclass
class HarnessRunResult:
    """Final persisted payload returned by a Harness turn."""

    content: str
    reasoning_content: str = ""
    trace: list[dict[str, Any]] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    proposals: list[dict[str, Any]] = field(default_factory=list)
    sensitive_blocks: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    cancelled: bool = False
