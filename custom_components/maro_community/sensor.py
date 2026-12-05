"""Sensors of a MARO espresso machine."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import STATUS_OFFLINE, STATUSES
from .coordinator import MaroConfigEntry, MaroStatusCoordinator
from .entity import MaroEntity

PARALLEL_UPDATES = 0

OPTIONS = [*STATUSES, STATUS_OFFLINE]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    async_add_entities([MaroStatusSensor(entry.runtime_data.status)])


class MaroStatusSensor(MaroEntity[MaroStatusCoordinator], SensorEntity):
    """What the machine is doing."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = OPTIONS
    _attr_translation_key = "status"

    def __init__(self, coordinator: MaroStatusCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "status")

    @property
    def native_value(self) -> str | None:
        """Return the status."""
        status = self.coordinator.data
        return status if status in OPTIONS else None
