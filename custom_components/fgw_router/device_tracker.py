"""Device tracker for Altice / MEO FiberGateway routers."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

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

from .const import (
    HARDCODED_SCAN_INTERVAL,
    HARDCODED_TRACK_NEW_DEVICES,
    HARDCODED_USE_ROUTER_HOSTNAMES,
    MANUAL_MACS_FILENAME,
)
from .manual_macs import file_mtime, load_manual_macs
from .router import CannotConnect, FGWDevice, fetch_fgw_data

_LOGGER = logging.getLogger(__name__)

_UID_PREFIX = "fgw_"

FGWCoordinator = DataUpdateCoordinator[dict[str, FGWDevice]]


def _mac_from_unique_id(unique_id: str | None) -> str | None:
    """Rebuild 'AA:BB:CC:DD:EE:FF' from the unique_id 'fgw_aabbccddeeff'."""
    if not unique_id or not unique_id.startswith(_UID_PREFIX):
        return None
    raw = unique_id[len(_UID_PREFIX):]
    if len(raw) != 12:
        return None
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2)).upper()


def _resolve_name(
    mac: str,
    manual_names: dict[str, str],
    device: FGWDevice | None,
    previous_name: str | None,
) -> str:
    """Name priority: manual file > router hostname > previously stored name > 'Device MAC'."""
    if mac in manual_names:
        return manual_names[mac]
    if HARDCODED_USE_ROUTER_HOSTNAMES and device and device.hostname:
        return device.hostname
    return previous_name or f"Device {mac}"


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

    # manual_macs.txt lives in the Home Assistant config folder
    manual_path = hass.config.path(MANUAL_MACS_FILENAME)
    manual_names = await hass.async_add_executor_job(load_manual_macs, manual_path)
    manual_mtime = await hass.async_add_executor_job(file_mtime, manual_path)

    async def _async_update() -> dict[str, FGWDevice]:
        nonlocal manual_mtime
        try:
            data = await fetch_fgw_data(host, port, username, password)
        except CannotConnect as err:
            # Entities become "unavailable" instead of wrongly flipping to "away"
            raise UpdateFailed(str(err)) from err

        # Apply edits to manual_macs.txt without restarting Home Assistant
        current_mtime = await hass.async_add_executor_job(file_mtime, manual_path)
        if current_mtime != manual_mtime:
            manual_mtime = current_mtime
            _LOGGER.info("%s changed, reloading FiberGateway integration", MANUAL_MACS_FILENAME)
            hass.config_entries.async_schedule_reload(entry.entry_id)
        return data

    coordinator: FGWCoordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        config_entry=entry,
        name=f"FGW Router Tracker {host}",
        update_method=_async_update,
        update_interval=timedelta(seconds=HARDCODED_SCAN_INTERVAL),
    )
    await coordinator.async_config_entry_first_refresh()

    # Devices already known to the entity registry (so offline devices keep a proper state)
    ent_reg = er.async_get(hass)
    previous_names: dict[str, str | None] = {}
    for reg_entry in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if mac := _mac_from_unique_id(reg_entry.unique_id):
            previous_names[mac] = reg_entry.original_name

    # Everything we already created an entity for during this session
    tracked: set[str] = set(manual_names) | set(previous_names)

    def _build(mac: str, enabled_by_default: bool) -> FGWScannerEntity:
        device = (coordinator.data or {}).get(mac)
        name = _resolve_name(mac, manual_names, device, previous_names.get(mac))
        return FGWScannerEntity(coordinator, mac, name, enabled_by_default)

    # 1. Manual + previously known devices, online or offline.
    #    Manual devices are enabled by default; the flag only matters for brand-new registry entries.
    if tracked:
        async_add_entities(
            [
                _build(mac, mac in manual_names or HARDCODED_TRACK_NEW_DEVICES)
                for mac in sorted(tracked)
            ]
        )

    # 2. Devices that appear in the router table later.
    @callback
    def _async_discover() -> None:
        new_macs = set(coordinator.data or {}) - tracked
        if not new_macs:
            return
        tracked.update(new_macs)
        async_add_entities(
            [_build(mac, HARDCODED_TRACK_NEW_DEVICES) for mac in sorted(new_macs)]
        )

    entry.async_on_unload(coordinator.async_add_listener(_async_discover))

    # 3. Devices seen in the first refresh.
    _async_discover()


class FGWScannerEntity(CoordinatorEntity[FGWCoordinator], ScannerEntity):
    """A device tracked through the FiberGateway DHCP table."""

    _attr_has_entity_name = True
    # Empty DeviceInfo = "this tracker has no device of its own"
    _attr_device_info = DeviceInfo()

    def __init__(
        self,
        coordinator: FGWCoordinator,
        mac: str,
        name: str,
        enabled_by_default: bool = True,
    ) -> None:
        """Initialize the tracker entity."""
        super().__init__(coordinator)
        self._mac = mac.upper()
        self._attr_unique_id = f"{_UID_PREFIX}{self._mac.replace(':', '').lower()}"
        self._attr_name = name
        self._attr_entity_registry_enabled_default = enabled_by_default

    @property
    def _device(self) -> FGWDevice | None:
        """The router's current entry for this MAC (None when offline)."""
        return (self.coordinator.data or {}).get(self._mac)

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
        return self._device is not None

    @property
    def ip_address(self) -> str | None:
        """Return the current IP address, if the router reports one."""
        return (self._device.ip or None) if self._device else None

    @property
    def hostname(self) -> str | None:
        """Return the router-reported hostname, if any."""
        return (self._device.hostname or None) if self._device else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose the router port (e.g. wl0 = Wi-Fi, eth2.0 = wired) while connected."""
        if self._device and self._device.port:
            return {"router_port": self._device.port}
        return None
