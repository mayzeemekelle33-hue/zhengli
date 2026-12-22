"""Directory scanner with project-folder protection and paired sidecar grouping."""

from zhengli.scanner.walker import (
    EXTENSION_KIND_MAP,
    ScannedUnit,
    ScanResult,
    classify_media_kind,
    is_ignored_file,
    is_project_directory,
    resolve_unit_with_sidecars,
    scan_directory,
)

__all__ = [
    "EXTENSION_KIND_MAP",
    "ScanResult",
    "ScannedUnit",
    "classify_media_kind",
    "is_ignored_file",
    "is_project_directory",
    "resolve_unit_with_sidecars",
    "scan_directory",
]
