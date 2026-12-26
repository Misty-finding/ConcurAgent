"""Project adapters and their workflow-facing contracts."""

from .adapter import (
    AdapterManifest,
    BuildBundle,
    BuildOutcome,
    InventoryGap,
    ModuleInventory,
    ProjectAdapter,
    ResolvedAnalysisUnit,
    TrialMode,
)
from .group_buy import DriftCheck, GroupBuySuiteAdapter
from .maven_generic import GenericMavenAdapter
from .web_inventory import WebInventoryReport, WebProxyBinding, inspect_web_unit

__all__ = [
    "AdapterManifest",
    "BuildBundle",
    "BuildOutcome",
    "DriftCheck",
    "GenericMavenAdapter",
    "GroupBuySuiteAdapter",
    "InventoryGap",
    "ModuleInventory",
    "ProjectAdapter",
    "ResolvedAnalysisUnit",
    "TrialMode",
    "WebInventoryReport",
    "WebProxyBinding",
    "inspect_web_unit",
]
