"""Base entity for Velux Active with Netatmo."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import aiohttp
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import (
    DEFAULT_TIMEOUT,
    SyncSetstateError,
    VeluxActiveCannotConnect,
    VeluxActiveInvalidAuth,
    async_send_sync_setstate,
    is_gateway_module,
)
from .const import CONTROL_URL, DOMAIN, MANUFACTURER
from .coordinator import VeluxActiveDataUpdateCoordinator
from .signing import resolve_bridge_id

MODULE_MODELS: dict[str, str] = {
    "NXO": "Opening",
    "NXS": "Indoor Climate Sensor",
    "NXD": "Departure Switch",
}


class VeluxActiveEntity(CoordinatorEntity[VeluxActiveDataUpdateCoordinator]):
    """Shared entity helpers for VELUX ACTIVE devices."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: VeluxActiveDataUpdateCoordinator,
        module_id: str,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._module_id = module_id
        self._attr_unique_id = module_id
        self._attr_name = None

    @property
    def module(self):
        """Return the current pyatmo module."""
        return self.coordinator.data.covers[self._module_id]

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info for the module."""
        model = (self.module.velux_type or "cover").replace("_", " ").title()
        return module_device_info(
            self.module.entity_id,
            model=model,
            name=self.module.name,
            suggested_area=self._module_room_name(),
            firmware_revision=getattr(self.module, "firmware_revision", None),
        )

    def _module_room_name(self) -> str | None:
        """Return the owning room name for suggested HA area assignment."""
        room_id = getattr(self.module, "room_id", None)
        if not room_id:
            return None
        home = self._get_home()
        room = home.rooms.get(room_id) if home is not None else None
        return room.name if room is not None else None

    # ------------------------------------------------------------------
    # Gateway / setstate helpers shared by the control platforms
    # ------------------------------------------------------------------

    def _get_home(self):
        """Return the pyatmo Home object that owns this module."""
        for home in self.coordinator.data.homes.values():
            if self._module_id in home.modules:
                return home
        return None

    def _get_bridge_id(self, home) -> str | None:
        """Return the gateway module ID for this module's owning home.

        Prefer the module's own ``bridge`` link so accounts with multiple
        gateways route commands to the correct one, only falling back to a
        home-wide lookup when that home has exactly one gateway.
        """
        nxg_ids = [
            module_id
            for module_id, module in home.modules.items()
            if is_gateway_module(module)
        ]
        return resolve_bridge_id(getattr(self.module, "bridge", None), nxg_ids)

    def _get_timezone(self) -> str:
        """Return the HA configured timezone string."""
        return str(self.coordinator.hass.config.time_zone)

    async def _async_setstate(
        self, home, modules: list[dict], *, action: str = "Command"
    ) -> None:
        """POST a setstate request for this entity's coordinator/home."""
        await async_post_setstate(
            self.coordinator.hass,
            self.coordinator.client,
            home.entity_id,
            self._get_timezone(),
            modules,
            action=action,
        )

    async def _async_set_module_state(
        self,
        fields: dict[str, Any],
        *,
        action: str,
    ) -> None:
        """Send an unsigned per-module setstate update and refresh coordinator state."""
        home = self._get_home()
        bridge_id = self._get_bridge_id(home) if home is not None else None
        if home is None or bridge_id is None:
            raise HomeAssistantError("Could not find home or gateway")

        await self._async_setstate(
            home,
            [{"id": self._module_id, "bridge": bridge_id, **fields}],
            action=action,
        )
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


def gateway_device_info(gateway_id: str) -> DeviceInfo:
    """Return shared metadata for a VELUX gateway device."""
    return DeviceInfo(
        configuration_url=CONTROL_URL,
        identifiers={(DOMAIN, gateway_id)},
        manufacturer=MANUFACTURER,
        model="Gateway",
        name="VELUX Gateway",
    )


def module_device_info(
    module_id: str,
    *,
    model: str,
    name: str | None,
    suggested_area: str | None = None,
    firmware_revision: Any = None,
) -> DeviceInfo:
    """Return shared HA device metadata for a VELUX module."""
    sw_version = (
        str(firmware_revision)
        if firmware_revision is not None and str(firmware_revision)
        else None
    )
    info = DeviceInfo(
        configuration_url=CONTROL_URL,
        identifiers={(DOMAIN, module_id)},
        manufacturer=MANUFACTURER,
        model=model,
        name=name or module_id,
        sw_version=sw_version,
    )
    if suggested_area is not None:
        info["suggested_area"] = suggested_area
    return info


def sensor_module_device_info(
    module_id: str,
    module: Mapping[str, Any],
    *,
    default_model: str = "Sensor Module",
) -> DeviceInfo:
    """Return HA device metadata for a physical VELUX NXS/NXD module."""
    return module_device_info(
        module_id,
        model=MODULE_MODELS.get(str(module.get("type") or ""), default_model),
        name=module.get("name"),
        suggested_area=module.get("room_name"),
        firmware_revision=module.get("firmware_revision"),
    )


async def async_post_setstate(
    hass,
    client,
    home_id: str,
    timezone: str,
    modules: list[dict],
    *,
    action: str = "Command",
) -> None:
    """POST setstate and translate expected failures into HomeAssistantError.

    Shared by the control platforms; signed and unsigned
    commands differ only in the per-module fields the caller supplies.
    """
    try:
        await async_send_sync_setstate(
            async_get_clientsession(hass),
            client.async_get_access_token,
            home_id,
            timezone,
            modules,
            action=action,
            timeout=DEFAULT_TIMEOUT,
        )
    except SyncSetstateError as err:
        if err.api_response:
            client.handle_command_response(err.api_response)
        raise HomeAssistantError(str(err)) from (err.__cause__ or err)
    except VeluxActiveInvalidAuth as err:
        raise HomeAssistantError(
            f"{action} failed: VELUX authentication failed; "
            "reauthenticate the integration"
        ) from err
    except TimeoutError as err:
        raise HomeAssistantError(
            f"{action} timed out waiting for the VELUX service"
        ) from err
    except (aiohttp.ClientError, VeluxActiveCannotConnect) as err:
        reason = str(err).strip() or type(err).__name__
        raise HomeAssistantError(f"{action} failed: {reason}") from err
    except UnicodeDecodeError as err:
        raise HomeAssistantError(
            f"{action} returned an invalid response encoding"
        ) from err
