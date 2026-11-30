"""Compatibility import for the public SDK child-process lifecycle."""

from akane_plugin.processes import PluginProcessRunner as ProcessRunner
from akane_plugin.processes import drain

__all__ = ["ProcessRunner", "drain"]
