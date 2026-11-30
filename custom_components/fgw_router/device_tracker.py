"""Device tracker for Altice / MEO FiberGateway routers."""

from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.components.device_tracker import ScannerEntity, SourceType
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import HARDCODED_SCAN_INTERVAL, HARDCODED_TRACK_NEW_DEVICES
from .router import CannotConnect, fetch_fgw_data

_LOGGER = logging.getLogger(__name__)

_UID_PREFIX = "fgw_"


def _mac_from_unique_id(unique_id: str | None) -> str | None:
    """Rebuild 'AA:BB:CC:DD:EE:FF' from the unique_id 'fgw_aabbccddeeff'."""
    if not unique_id or not unique_id.startswith(_UID_PREFIX):
        return None
    raw = unique_id[len(_UID_PREFIX):]
    if len(raw) != 12:
        return None
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2)).upper()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up FiberGateway device tracker entities from a config entry."""
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]

    async def _async_update() -> set[str]:
        try:
            return await fetch_fgw_data(host, port, username, password)
        except CannotConnect as err:
            # Entities become "unavailable" instead of wrongly flipping to "away"
            raise UpdateFailed(str(err)) from err

    coordinator = DataUpdateCoordinator[set[str]](
        hass,
        _LOGGER,
        config_entry=entry,
        name=f"FGW Router Tracker {host}",
        update_method=_async_update,
        update_interval=timedelta(seconds=HARDCODED_SCAN_INTERVAL),
    )

    await coordinator.async_config_entry_first_refresh()

    # 1. Restore every device already known to the entity registry (online or offline).
    ent_reg = er.async_get(hass)
    tracked_macs: set[str] = {
        mac
        for reg_entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        if (mac := _mac_from_unique_id(reg_entity.unique_id))
    }

    if tracked_macs:
        async_add_entities(
            [
                FGWScannerEntity(coordinator, mac, HARDCODED_TRACK_NEW_DEVICES)
                for mac in tracked_macs
            ]
        )

    # 2. Add entities for devices that show up later.
    @callback
    def _async_discover_devices() -> None:
        """Add entities for MACs that appeared in the router table."""
        new_macs = (coordinator.data or set()) - tracked_macs
        if not new_macs:
            return

        tracked_macs.update(new_macs)
        async_add_entities(
            [
                FGWScannerEntity(coordinator, mac, HARDCODED_TRACK_NEW_DEVICES)
                for mac in new_macs
            ]
        )

    entry.async_on_unload(coordinator.async_add_listener(_async_discover_devices))

    # 3. Pick up devices seen in the first refresh.
    _async_discover_devices()


class FGWScannerEntity(
    CoordinatorEntity[DataUpdateCoordinator[set[str]]], ScannerEntity
):
    """A device tracked through the FiberGateway DHCP table."""

    _attr_has_entity_name = True
    # Empty DeviceInfo = "this tracker has no device" (silences the HA 2027.11 warning).
    # To attach trackers to devices created by other integrations (e.g. Shelly) by MAC,
    # use DeviceInfo(connections={(CONNECTION_NETWORK_MAC, mac)}) in __init__ instead.
    _attr_device_info = DeviceInfo()

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[set[str]],
        mac: str,
        enabled_by_default: bool = True,
    ) -> None:
        """Initialize the tracker entity."""
        super().__init__(coordinator)
        self._mac = mac.upper()
        self._attr_unique_id = f"{_UID_PREFIX}{self._mac.replace(':', '').lower()}"
        self._attr_name = f"Device {self._mac}"
        self._attr_entity_registry_enabled_default = enabled_by_default

    @property
    def source_type(self) -> SourceType:
        """Return the tracking source type."""
        return SourceType.ROUTER

    @property
    def mac_address(self) -> str:
        """Return the MAC address of the device."""
        return self._mac

    @property
    def is_connected(self) -> bool:
        """Return True if the device is currently active on the router."""
        return self._mac in (self.coordinator.data or set())
