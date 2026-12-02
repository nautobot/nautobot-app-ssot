"""Utility functions for nautobot_ssot integrations."""

import logging
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Generator

from django.conf import settings

logger = logging.getLogger("nautobot.ssot")


def each_enabled_integration() -> Generator[str, None, None]:
    """Return all enabled integrations."""
    config = settings.PLUGINS_CONFIG.get("nautobot_ssot", {})

    for path in Path(__file__).parent.iterdir():
        if config.get(f"enable_{path.name}", False):
            yield path.name


def each_enabled_integration_module(module_name: str) -> Generator[ModuleType, None, None]:
    """For each enabled integration, import the module name."""
    for name in each_enabled_integration():
        module_path = f"nautobot_ssot.integrations.{name}.{module_name}"
        try:
            module = import_module(module_path)
        except ModuleNotFoundError as err:
            # err.name is the module Python failed to find. It is the requested module (or a parent package) when the
            # integration lacks that module, and otherwise something the module imports.
            module_is_absent = bool(err.name) and f"{module_path}.".startswith(f"{err.name}.")
            if module_is_absent and err.name.startswith("nautobot_ssot.integrations."):
                logger.debug("Integration %s does not have a %s module, skipping.", name, module_name)
            elif err.name:
                # The module exists but something it imports is missing, usually the integration's dependencies.
                logger.warning(
                    "Integration %s is enabled but its %s module could not be loaded because the `%s` package is "
                    "not installed. Install the dependencies for the %s integration to use it.",
                    name,
                    module_name,
                    err.name,
                    name,
                )
            else:
                logger.warning(
                    "Integration %s is enabled but its %s module could not be loaded: %s. Install the dependencies "
                    "for the %s integration to use it.",
                    name,
                    module_name,
                    err,
                    name,
                )
            continue

        yield module
