"""Switch platform for VELUX Active automatic ventilation and silent mode."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import VeluxActiveConfigEntry, VeluxActiveDataUpdateCoordinator
from .cover import _module_is_window
from .entity import VeluxActiveEntity

_LOGGER = logging.getLogger(__name__)

# Values the official app writes to toggle the algorithm (from the APK).
WRITE_MODE_ON = "algo_available"
WRITE_MODE_OFF = "manual"
# Modes reported on read. "algo_available"/"algo_active" are algorithm-on
# states; "algo_disabled" is a read-only off state.
_ON_MODES = frozenset({"algo_available", "algo_active"})
_OFF_MODES = frozenset({"manual", "algo_disabled"})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VeluxActiveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up VELUX window/shutter switches."""
    coordinator = entry.runtime_data
    entities: list[SwitchEntity] = []
    for module_id, module in sorted(coordinator.data.covers.items()):
        if getattr(module, "silent", None) is not None:
            entities.append(VeluxSilentModeSwitch(coordinator, module_id))
        if _module_is_window(module_id, module):
            entities.append(VeluxAlgorithmSwitch(coordinator, module_id))
    async_add_entities(entities)


class VeluxAlgorithmSwitch(VeluxActiveEntity, SwitchEntity):
    """Switch to enable or disable automatic ventilation for a window."""

    _attr_icon = "mdi:air-filter"

    def __init__(
        self,
        coordinator: VeluxActiveDataUpdateCoordinator,
        module_id: str,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, module_id)
        # Set after super().__init__, which resets _attr_name to None.
        self._attr_name = "Auto Ventilation"
        self._attr_unique_id = f"{module_id}_auto_ventilation"

    @property
    def is_on(self) -> bool | None:
        """Return True/False for known algorithm modes, None if unknown."""
        mode = getattr(self.module, "mode", None)
        if mode in _ON_MODES:
            return True
        if mode in _OFF_MODES:
            return False
        return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable automatic ventilation."""
        _LOGGER.debug(
            "Setting automatic ventilation mode %s for %s",
            WRITE_MODE_ON,
            self._module_id,
        )
        await self._async_set_module_state(
            {"mode": WRITE_MODE_ON}, action="Auto ventilation command"
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable automatic ventilation."""
        _LOGGER.debug(
            "Setting automatic ventilation mode %s for %s",
            WRITE_MODE_OFF,
            self._module_id,
        )
        await self._async_set_module_state(
            {"mode": WRITE_MODE_OFF}, action="Auto ventilation command"
        )


class VeluxSilentModeSwitch(VeluxActiveEntity, SwitchEntity):
    """Switch to enable or disable silent operation for a cover."""

    _attr_icon = "mdi:volume-mute"

    def __init__(
        self,
        coordinator: VeluxActiveDataUpdateCoordinator,
        module_id: str,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, module_id)
        self._attr_name = "Silent Operation"
        self._attr_unique_id = f"{module_id}_silent_operation"

    @property
    def is_on(self) -> bool | None:
        """Return whether silent operation is enabled."""
        return getattr(self.module, "silent", None)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable silent operation."""
        _LOGGER.debug("Setting silent operation to True for %s", self._module_id)
        await self._async_set_module_state(
            {"silent": True}, action="Silent operation command"
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable silent operation."""
        _LOGGER.debug("Setting silent operation to False for %s", self._module_id)
        await self._async_set_module_state(
            {"silent": False}, action="Silent operation command"
        )
