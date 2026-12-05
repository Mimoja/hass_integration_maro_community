"""Buttons of a MARO espresso machine."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import MaroConfigEntry, MaroProfilesCoordinator
from .entity import MaroEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""
    async_add_entities([MaroReloadProfilesButton(entry.runtime_data.profiles)])


class MaroReloadProfilesButton(MaroEntity[MaroProfilesCoordinator], ButtonEntity):
    """Reload the brew profiles, e.g. after editing them on the machine."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "reload_profiles"

    def __init__(self, coordinator: MaroProfilesCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator, "reload_profiles")

    @property
    def available(self) -> bool:
        """Allow reloading even when the last reload failed."""
        return True

    async def async_press(self) -> None:
        """Reload the brew profiles."""
        self.coordinator.async_set_updated_data(
            await self._async_call(self.coordinator.client.get_profiles())
        )
