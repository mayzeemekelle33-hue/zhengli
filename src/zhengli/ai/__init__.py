"""Strict-offline local LLM / VLM client (Niko1221/Strata + OpenAI-compat) and structured prompts."""

from zhengli.ai.client import (
    RECOMMENDED_STRATA_MODELS,
    LocalAIClient,
    build_strata_install_command,
    fallback_classify,
    find_strata_executable,
    get_strata_inventory,
    list_strata_profiles,
    start_local_strata,
    stop_local_strata,
)
from zhengli.ai.idle_manager import StrataAutoStopManager
from zhengli.ai.prompts import ClassificationOutput, build_messages, parse_classification_json

__all__ = [
    "RECOMMENDED_STRATA_MODELS",
    "ClassificationOutput",
    "LocalAIClient",
    "StrataAutoStopManager",
    "build_messages",
    "build_strata_install_command",
    "fallback_classify",
    "find_strata_executable",
    "get_strata_inventory",
    "list_strata_profiles",
    "parse_classification_json",
    "start_local_strata",
    "stop_local_strata",
]
