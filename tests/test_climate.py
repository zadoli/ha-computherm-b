"""Tests for the climate entity, run through a real Home Assistant core."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from homeassistant import loader
from homeassistant.bootstrap import async_load_base_functionality
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.climate.const import DATA_COMPONENT
from homeassistant.config_entries import ConfigEntries
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.computherm_b.climate import ComputhermThermostat
from custom_components.computherm_b.const import DeviceAttributes as DA

SERIAL = "1111111111"
REPO_ROOT = Path(__file__).parent.parent


@pytest_asyncio.fixture
async def hass(tmp_path):
    """A minimal Home Assistant core with the climate component set up."""
    hass = HomeAssistant(str(tmp_path))
    loader.async_setup(hass)
    hass.config_entries = ConfigEntries(hass, {})
    assert await async_load_base_functionality(hass)
    assert await async_setup_component(hass, CLIMATE_DOMAIN, {})
    await hass.async_block_till_done()
    yield hass
    await hass.async_stop(force=True)


def _response():
    """A successful API response, usable as an async context manager."""
    response = MagicMock(json=AsyncMock(return_value={}))
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=False)
    return context


def _coordinator(**device_data):
    """A coordinator stand-in holding one online device."""
    return SimpleNamespace(
        devices={SERIAL: {DA.DEVICE_ID: 42}},
        device_data={SERIAL: {
            DA.ONLINE: True,
            "base_info": {"name": "thermostat"},
            "relays": {"1": {"configs": {"setpoint_min": 5, "setpoint_max": 30}}},
            **device_data,
        }},
        data={SERIAL: {}},
        last_update_success=True,
        auth_token="token",
        session=MagicMock(post=MagicMock(return_value=_response())),
        async_add_listener=MagicMock(return_value=lambda: None),
        async_request_refresh=AsyncMock(),
    )


async def _add_thermostat(hass, coordinator):
    """Add the thermostat to Home Assistant and return its state."""
    await hass.data[DATA_COMPONENT].async_add_entities([ComputhermThermostat(coordinator, SERIAL)])
    await hass.async_block_till_done()
    [state] = hass.states.async_all(CLIMATE_DOMAIN)
    return state


@pytest.mark.asyncio
async def test_state_shows_temperatures_in_celsius(hass):
    """The state must carry the current and target temperature and the limits, in Celsius."""
    state = await _add_thermostat(hass, _coordinator(
        **{DA.CURRENT_TEMPERATURE: 25.4, DA.TARGET_TEMPERATURE: 28.5}))

    assert state.attributes["current_temperature"] == 25.4
    assert state.attributes["temperature"] == 28.5
    assert state.attributes["temperature_unit"] == UnitOfTemperature.CELSIUS
    assert state.attributes["min_temp"] == 5
    assert state.attributes["max_temp"] == 30


@pytest.mark.asyncio
async def test_state_converts_from_celsius(hass):
    """The device reports Celsius, a Fahrenheit system must show converted values."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    state = await _add_thermostat(hass, _coordinator(
        **{DA.CURRENT_TEMPERATURE: 25.0, DA.TARGET_TEMPERATURE: 30.0}))

    assert state.attributes["current_temperature"] == 77
    assert state.attributes["temperature"] == 86


@pytest.mark.asyncio
async def test_current_temperature_falls_back_to_temperature(hass):
    """Without a controlling sensor reading the plain temperature is used."""
    state = await _add_thermostat(hass, _coordinator(**{DA.TEMPERATURE: 21.5}))

    assert state.attributes["current_temperature"] == 21.5


@pytest.mark.asyncio
async def test_missing_temperatures_are_none(hass):
    """Missing readings must not break the state."""
    state = await _add_thermostat(hass, _coordinator())

    assert state.attributes["current_temperature"] is None
    assert state.attributes["temperature"] is None


@pytest.mark.asyncio
async def test_set_temperature_service_sends_the_set_point(hass):
    """The climate.set_temperature action must reach the API with the requested set point."""
    coordinator = _coordinator(**{DA.TARGET_TEMPERATURE: 28.5})
    state = await _add_thermostat(hass, coordinator)

    await hass.services.async_call(
        CLIMATE_DOMAIN, "set_temperature", {"entity_id": state.entity_id, "temperature": 27.3}, blocking=True)

    coordinator.session.post.assert_called_once()
    assert coordinator.session.post.call_args.kwargs["json"] == {"relay": 1, "manual_set_point": 27.3}
    coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_set_temperature_service_rejects_out_of_range(hass):
    """A set point above the device limit must be rejected without an API call."""
    coordinator = _coordinator(**{DA.TARGET_TEMPERATURE: 28.5})
    state = await _add_thermostat(hass, coordinator)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN, "set_temperature", {"entity_id": state.entity_id, "temperature": 35}, blocking=True)

    coordinator.session.post.assert_not_called()


def test_import_logs_no_deprecation():
    """Defining the entity class must not trigger Home Assistant's deprecation warnings.

    They are logged once, when the class is defined, so this needs a fresh
    interpreter. The integration's own log handler writes them to stderr.
    """
    result = subprocess.run(
        [sys.executable, "-c", "import custom_components.computherm_b.climate"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True)

    assert "deprecated" not in result.stdout + result.stderr
