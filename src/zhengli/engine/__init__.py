"""Core organization engine: rules, rulebook, tree diff, dedup, executor, coordinator, and watcher."""

from zhengli.engine.coordinator import EventBus, ZhengliEngine
from zhengli.engine.dedup import find_duplicate_folders, find_duplicate_groups
from zhengli.engine.executor import (
    execute_items,
    quarantine_batch,
    quarantine_folder_batch,
    quarantine_item,
    resolve_same_volume_quarantine_dir,
    trash_item,
    trash_quarantined_batch,
    undo_batch,
    undo_transaction,
)
from zhengli.engine.rulebook import (
    export_rulebook,
    get_rule_pack,
    import_rulebook,
    list_rule_packs,
)
from zhengli.engine.rules import (
    RuleEvaluation,
    evaluate_rules,
    find_matching_rule,
    match_builtin_asset_rule,
    match_rule,
    preset_static_rules,
    rule_needs_extraction,
    simulate_rule,
)
from zhengli.engine.tree_diff import build_plan_tree
from zhengli.engine.watcher import FolderWatcher

__all__ = [
    "EventBus",
    "FolderWatcher",
    "RuleEvaluation",
    "ZhengliEngine",
    "build_plan_tree",
    "evaluate_rules",
    "execute_items",
    "export_rulebook",
    "find_duplicate_folders",
    "find_duplicate_groups",
    "find_matching_rule",
    "get_rule_pack",
    "import_rulebook",
    "list_rule_packs",
    "match_builtin_asset_rule",
    "match_rule",
    "preset_static_rules",
    "quarantine_batch",
    "quarantine_folder_batch",
    "quarantine_item",
    "resolve_same_volume_quarantine_dir",
    "rule_needs_extraction",
    "simulate_rule",
    "trash_item",
    "trash_quarantined_batch",
    "undo_batch",
    "undo_transaction",
]
