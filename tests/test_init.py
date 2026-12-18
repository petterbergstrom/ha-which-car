"""End-to-end test against Home Assistant with faked Nord Pool, weather and diesel sources."""

from datetime import date, datetime, timedelta

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.which_car.const import (
    DEFAULTS,
    DIESEL_PAGE_URL,
    DIESEL_XLSX_URL,
    DOMAIN,
    OPT_PRICE_PLAN,
    PLAN_CHEAPEST,
)

from .bulletin import PAGE_HTML, XLSX_URL, bulletin_xlsx

WEATHER = "weather.forecast_home"
DATA = {"nordpool_entry": "np1", "area": "SE3", "weather_entity": WEATHER}
DIESEL_EUR = 1.9584643  # EUR/L in the fake bulletin
STALE_ISSUE = "diesel_price_stale"


def days_ago(n: int) -> date:
    return dt_util.now().date() - timedelta(days=n)


def fake_sources(hass: HomeAssistant, aioclient_mock, calls: list, diesel_day: date | None = None) -> None:
    if hass.config_entries.async_get_entry("np1") is None:
        MockConfigEntry(domain="nordpool", entry_id="np1").add_to_hass(hass)

    async def prices(call: ServiceCall):
        calls.append((str(call.data["date"]), call.data["currency"]))
        assert call.data["areas"] == "SE3"
        day = datetime.fromisoformat(str(call.data["date"])).replace(tzinfo=dt_util.UTC)
        k = 1000.0 if call.data["currency"] == "SEK" else 1000.0 / 11.0
        return {
            "SE3": [
                {
                    "start": (day + timedelta(minutes=15 * i)).isoformat(),
                    "end": (day + timedelta(minutes=15 * (i + 1))).isoformat(),
                    "price": (0.3 + 0.6 * (i % 96) / 96) * k,
                }
                for i in range(96)
            ]
        }

    async def forecasts(call: ServiceCall):
        hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        return {
            WEATHER: {
                "forecast": [
                    {
                        "datetime": (hour + timedelta(hours=i)).isoformat(),
                        "temperature": -5.0,
                        "precipitation": 0.0,
                        "wind_speed": 18.0,
                        "condition": "cloudy",
                    }
                    for i in range(48)
                ]
            }
        }

    hass.services.async_register("nordpool", "get_prices_for_date", prices, supports_response=SupportsResponse.ONLY)
    hass.services.async_register("weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY)
    hass.states.async_set(
        WEATHER, "cloudy", {"temperature": -5.0, "temperature_unit": "°C", "wind_speed": 18.0, "wind_speed_unit": "km/h"}
    )
    aioclient_mock.get(DIESEL_PAGE_URL, text=PAGE_HTML)
    aioclient_mock.get(XLSX_URL, content=bulletin_xlsx(diesel_day or days_ago(4)))


async def setup(hass, aioclient_mock, options=None, data=None, diesel_day=None):
    calls: list = []
    fake_sources(hass, aioclient_mock, calls, diesel_day)
    entry = MockConfigEntry(domain=DOMAIN, data=data or DATA, options={**DEFAULTS, **(options or {})})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, calls


async def test_sensors(hass: HomeAssistant, aioclient_mock) -> None:
    entry, calls = await setup(hass, aioclient_mock)

    diesel = hass.states.get("sensor.which_car_today_diesel_price")
    assert abs(float(diesel.state) - DIESEL_EUR * 11) < 0.01  # EUR price times the derived exchange rate
    assert diesel.attributes["week_of"] == days_ago(4).isoformat()
    assert diesel.attributes["source"] == "oil_bulletin"
    assert diesel.attributes["age_days"] == 4
    assert diesel.attributes["stale"] is False
    assert ir.async_get(hass).async_get_issue(DOMAIN, STALE_ISSUE) is None

    assert hass.states.get("sensor.which_car_today_short_trip_recommendation").state == "ex40"
    rec = hass.states.get("sensor.which_car_today_long_trip_recommendation")
    assert rec.state == "ex40"
    assert rec.attributes["temperature_c"] == -5.0
    assert rec.attributes["wind_ms"] == 5.0
    assert rec.attributes["ex40_weather_effect_pct"] > rec.attributes["passat_weather_effect_pct"] > 0

    home = hass.states.get("sensor.which_car_today_home_electricity_price")
    assert home.attributes["price_plan"] == "monthly_average"
    # month-to-date average spot is ~0.6 in the fake data: (0.6+0.08)*1.25+0.45+0.3895
    assert abs(float(home.state) - 1.686) < 0.02

    ev = float(hass.states.get("sensor.which_car_today_long_trip_ex40_cost").state)
    d = float(hass.states.get("sensor.which_car_today_long_trip_passat_cost").state)
    assert abs(float(hass.states.get("sensor.which_car_today_long_trip_saving").state) - (d - ev)) < 0.01
    cost = hass.states.get("sensor.which_car_today_long_trip_ex40_cost").attributes
    assert cost["distance_km"] == 300.0
    assert cost["per_km"] == round(ev / 300, 2)
    saving = hass.states.get("sensor.which_car_today_long_trip_saving").attributes
    assert abs(saving["per_km"] - (d - ev) / 300) < 0.01
    assert cost["device_class"] == "monetary"
    assert "state_class" not in cost
    assert home.attributes["state_class"] == "measurement"

    # Changing the distance recalculates.
    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.which_car_today_long_trip_distance", "value": 600}, blocking=True
    )
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.which_car_today_long_trip_ex40_cost").state) > ev * 1.8

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_spot_plan_and_battery_sensor(hass: HomeAssistant, aioclient_mock) -> None:
    hass.states.async_set("sensor.ex40_battery_charge_level", "35")
    await setup(
        hass,
        aioclient_mock,
        options={OPT_PRICE_PLAN: PLAN_CHEAPEST},
        data={**DATA, "battery_entity": "sensor.ex40_battery_charge_level"},
    )
    home = hass.states.get("sensor.which_car_today_home_electricity_price")
    assert home.attributes["month_to_date_spot_sek_per_kwh"] is None
    assert home.attributes["ex40_battery_pct"] == 35.0
    long = hass.states.get("sensor.which_car_today_long_trip_recommendation")
    assert long.attributes["ex40_fast_charge_kwh"] > 40  # only 25% of the battery usable


async def test_config_flow(hass: HomeAssistant, aioclient_mock) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "nordpool_missing"

    fake_sources(hass, aioclient_mock, [])
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], DATA)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"]["grid_ore"] == 38.95
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert "diesel_price_entity" in result["data_schema"].schema
    result = await hass.config_entries.options.async_configure(result["flow_id"], {**DEFAULTS, "markup_ore": 5.0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["markup_ore"] == 5.0

    # The optional price entity can be set and cleared again.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**DEFAULTS, "fast_price_entity": "sensor.fast_price"}
    )
    await hass.async_block_till_done()
    assert entry.options["fast_price_entity"] == "sensor.fast_price"
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], dict(DEFAULTS))
    await hass.async_block_till_done()
    assert "fast_price_entity" not in entry.options


async def test_nordpool_error_is_shown(hass: HomeAssistant, aioclient_mock) -> None:
    fake_sources(hass, aioclient_mock, [])

    async def failing(call: ServiceCall):
        raise ServiceValidationError("Nord Pool entry np1 is not loaded")

    hass.services.async_register("nordpool", "get_prices_for_date", failing, supports_response=SupportsResponse.ONLY)
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, options=dict(DEFAULTS))
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "np1 is not loaded" in entry.reason


async def test_fast_price_from_entity(hass: HomeAssistant, aioclient_mock) -> None:
    hass.states.async_set("sensor.fast_price", "650", {"unit_of_measurement": "öre/kWh"})
    entry, _ = await setup(hass, aioclient_mock, options={"fast_price_entity": "sensor.fast_price"})

    price = hass.states.get("sensor.which_car_today_public_charging_price")
    assert float(price.state) == 6.5
    assert price.attributes["source"] == "entity"
    long = hass.states.get("sensor.which_car_today_long_trip_recommendation").attributes
    assert long["ex40_from_battery_kwh"] == 63.2  # 79 kWh between 90% and 10%
    assert abs(long["ex40_fast_charge_cost_sek"] - long["ex40_fast_charge_kwh"] * 6.5) < 0.5

    # An unusable entity value falls back to the fixed setting.
    hass.states.async_set("sensor.fast_price", "unavailable")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    price = hass.states.get("sensor.which_car_today_public_charging_price")
    assert float(price.state) == DEFAULTS["fast_price"]
    assert price.attributes["source"] == "fixed"


async def test_reconfigure(hass: HomeAssistant, aioclient_mock) -> None:
    entry, _ = await setup(hass, aioclient_mock)
    hass.states.async_set(
        "weather.other", "sunny", {"temperature": 3.0, "temperature_unit": "°C", "wind_speed": 5.0, "wind_speed_unit": "km/h"}
    )
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**DATA, "weather_entity": "weather.other"}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.data["weather_entity"] == "weather.other"
    assert entry.state is ConfigEntryState.LOADED


async def test_missing_nordpool_entry(hass: HomeAssistant, aioclient_mock) -> None:
    fake_sources(hass, aioclient_mock, [])
    entry = MockConfigEntry(domain=DOMAIN, data={**DATA, "nordpool_entry": "gone"}, options=dict(DEFAULTS))
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "Reconfigure" in entry.reason


async def test_diagnostics(hass: HomeAssistant, aioclient_mock, hass_client) -> None:
    entry, _ = await setup(hass, aioclient_mock)
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diag["data"]["area"] == "SE3"
    assert diag["nordpool_entry_exists"] is True
    assert diag["result"]["long"]["recommendation"] == "ex40"
    assert "daily_avg" in diag["cache"]


async def test_diesel_price_from_entity(hass: HomeAssistant, aioclient_mock) -> None:
    hass.states.async_set("sensor.diesel", "18.90", {"unit_of_measurement": "SEK/L"})
    entry, _ = await setup(hass, aioclient_mock, options={"diesel_price_entity": "sensor.diesel"})
    coordinator = entry.runtime_data

    diesel = hass.states.get("sensor.which_car_today_diesel_price")
    assert float(diesel.state) == 18.9
    assert diesel.attributes["source"] == "entity"
    assert diesel.attributes["week_of"] == days_ago(4).isoformat()  # the bulletin is still fetched
    assert coordinator.data["long"].diesel_price == 18.9

    hass.states.async_set("sensor.diesel", "1990", {"unit_of_measurement": "öre/L"})
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.which_car_today_diesel_price").state) == 19.9

    # An unusable entity value falls back to the bulletin.
    hass.states.async_set("sensor.diesel", "unavailable")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    diesel = hass.states.get("sensor.which_car_today_diesel_price")
    assert abs(float(diesel.state) - DIESEL_EUR * 11) < 0.01
    assert diesel.attributes["source"] == "oil_bulletin"


async def test_stale_diesel_price_raises_issue(hass: HomeAssistant, aioclient_mock) -> None:
    hass.states.async_set("sensor.diesel", "unavailable")
    entry, _ = await setup(
        hass, aioclient_mock, options={"diesel_price_entity": "sensor.diesel"}, diesel_day=days_ago(30)
    )
    diesel = hass.states.get("sensor.which_car_today_diesel_price")
    assert diesel.attributes["stale"] is True
    issue = ir.async_get(hass).async_get_issue(DOMAIN, STALE_ISSUE)
    assert issue is not None and issue.translation_placeholders == {"week": days_ago(30).isoformat()}

    # A usable diesel price sensor means the old bulletin price no longer matters.
    hass.states.async_set("sensor.diesel", "19.0", {"unit_of_measurement": "SEK/L"})
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.which_car_today_diesel_price").attributes["stale"] is False
    assert ir.async_get(hass).async_get_issue(DOMAIN, STALE_ISSUE) is None

    # Removing the integration removes the issue too.
    hass.states.async_set("sensor.diesel", "unavailable")
    await entry.runtime_data.async_refresh()
    assert ir.async_get(hass).async_get_issue(DOMAIN, STALE_ISSUE) is not None
    await hass.config_entries.async_remove(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, STALE_ISSUE) is None


async def test_bulletin_page_down_uses_known_link(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.get(DIESEL_PAGE_URL, status=503)
    aioclient_mock.get(DIESEL_XLSX_URL, content=bulletin_xlsx(days_ago(2), 1800))
    await setup(hass, aioclient_mock)
    diesel = hass.states.get("sensor.which_car_today_diesel_price")
    assert abs(float(diesel.state) - 1.8 * 11) < 0.01


async def test_no_diesel_price(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.get(DIESEL_PAGE_URL, status=503)
    aioclient_mock.get(DIESEL_XLSX_URL, status=404)
    fake_sources(hass, aioclient_mock, [])
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, options=dict(DEFAULTS))
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "No diesel price" in entry.reason

    # A diesel price sensor is enough on its own.
    hass.states.async_set("sensor.diesel", "19.0", {"unit_of_measurement": "SEK/L"})
    hass.config_entries.async_update_entry(entry, options={**DEFAULTS, "diesel_price_entity": "sensor.diesel"})
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.which_car_today_diesel_price").attributes["source"] == "entity"
