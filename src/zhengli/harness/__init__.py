"""Zhengli built-in Local File Agent Harness package."""

from zhengli.harness.executor import execute_proposal, undo_proposal
from zhengli.harness.mcp_client import McpClientManager
from zhengli.harness.runner import HarnessRunner
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.tools import ToolContext, ToolRegistry
from zhengli.harness.types import Citation, HarnessRunResult, ToolSpec

__all__ = [
    "Citation",
    "HarnessRunResult",
    "HarnessRunner",
    "McpClientManager",
    "ScopeGuard",
    "ToolContext",
    "ToolRegistry",
    "ToolSpec",
    "execute_proposal",
    "undo_proposal",
]
