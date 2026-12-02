"""Corrections, health, notifications, services and the import from Litter Cat Identifier."""

from datetime import datetime, timedelta, timezone

from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

from custom_components.uahpet.cats import CatIdentifier
from custom_components.uahpet.const import DOMAIN

from .test_integration import DEVICE_ID, _setup

T0 = datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc)


def _ci(**kw):
    ci = CatIdentifier(profiles={"Luna": {"weight": 3.8}, "Simba": {"weight": 5.5}}, **kw)
    ci.load(None)
    return ci


def test_corrections():
    ci = _ci(tolerance=1.0)
    ci.record(3.9, 30, T0)
    ci.record(6.6, 30, T0 + timedelta(hours=1))  # unidentified (just over the tolerance)
    ci.reassign_last("Simba")
    assert ci.history[0]["cat"] == "Simba" and "reason" not in ci.history[0]
    assert ci.visits("Simba", T0) == 1 and ci.visits("unidentified", T0) == 0
    for kg in (5.0, 5.1, 5.2):
        ci.record(kg, 30, T0 + timedelta(hours=2))
    assert ci.recalibrate("Simba", samples=3) == 5.1
    assert ci.recalibrate("Luna", weight=4.0) == 4.0
    ci.record(1.0, 3, T0 + timedelta(hours=5))
    assert ci.clear_unidentified() == 1 and ci.visits("unidentified", T0) == 0


def test_no_unidentified_record_and_health():
    ci = _ci(record_unidentified=False)
    assert ci.record(12.0, 30, T0) is None and not ci.history
    ci = _ci()
    ci.daily = {(T0.date() - timedelta(days=d)).isoformat(): {"Luna": 2, "Simba": 2} for d in range(1, 8)}
    alerts = [a for i in range(6) for a in ci.record(3.8, 30, T0 + timedelta(minutes=i * 5))["health"]]
    assert ("Luna", "frequent_visits", 5) in alerts and "frequent_visits" in ci.health["Luna"]
    assert ci.roll(T0 + timedelta(days=1)) == [] and "frequent_visits" not in ci.health["Luna"]
    assert ci.daily[T0.date().isoformat()]["Luna"] == 6


def test_inactivity_once():
    ci = _ci()
    ci.record(3.8, 30, T0)
    assert ci.inactive(T0 + timedelta(hours=13), {"Luna": 12}) == [("Luna", 12)]
    assert ci.inactive(T0 + timedelta(hours=14), {"Luna": 12}) == []  # once until the next visit


def _eid(hass, platform, key):
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{DEVICE_ID}_{key}")


async def _with_cats(hass, fake_client, **extra):
    entry = await _setup(hass)
    cats = [{"name": "Luna", "weight": 3.8, "notify_visit": True, "alert_hours": 0}, {"name": "Simba", "weight": 5.5}]
    hass.config_entries.async_update_entry(entry, options={"cats": cats, "notify_targets": ["notify.phone"], **extra})
    await hass.async_block_till_done()
    return entry, fake_client.instances[-1]


async def _visit(hass, client, raw, count, duration=30):
    client.on_dps({"7": count, "106": raw, "8": duration})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()


async def test_entities_services_and_notifications(hass: HomeAssistant, fake_client) -> None:
    sent = async_mock_service(hass, "notify", "phone")
    entry, client = await _with_cats(hass, fake_client)
    for key in ("show_unidentified",):
        assert _eid(hass, "switch", key)
    assert _eid(hass, "button", "clear_unidentified") and _eid(hass, "button", "cat_luna_recalibrate")
    assert hass.states.get(_eid(hass, "binary_sensor", "cat_luna_health")).state == "off"

    await _visit(hass, client, 39, 9)  # Luna 3.9 kg -> notification
    await hass.async_block_till_done()
    assert sent and "Luna" in sent[-1].data["message"]

    await _visit(hass, client, 90, 10)  # 9 kg: unidentified
    await hass.services.async_call(DOMAIN, "reassign_last_visit", {"cat": "Simba"}, blocking=True)
    assert hass.states.get(_eid(hass, "sensor", "last_visit")).state == "Simba"

    await hass.services.async_call(DOMAIN, "recalibrate_weight", {"cat": "Luna", "weight": 4.2}, blocking=True)
    assert float(hass.states.get(_eid(hass, "sensor", "cat_luna_weight")).state) == 4.2

    await _visit(hass, client, 20, 11)  # 2 kg: unidentified
    await hass.services.async_call("button", "press", {"entity_id": _eid(hass, "button", "clear_unidentified")}, blocking=True)
    history = hass.states.get(_eid(hass, "sensor", "last_visit")).attributes["history"]
    assert all(v["cat"] != "unidentified" for v in history)
    assert entry


async def test_import_from_litter_cat_identifier(hass: HomeAssistant, fake_client, tmp_path, hass_client_no_auth) -> None:
    # a Litter Cat Identifier entry, exported through its public action (format version 1)
    photo = tmp_path / "0123456789ab.jpg"
    photo.write_bytes(b"jpeg")
    lci = MockConfigEntry(domain="litter_cat_identifier", title="Arenero", data={})
    lci.add_to_hass(hass)
    hist = [{"time": "2026-11-18T09:00:00+00:00", "cat": "Simba", "weight": 5.6, "duration": 40},
            {"time": "2026-11-18T08:00:00+00:00", "cat": "Luna", "weight": 3.9, "duration": 30}]
    export = {
        "version": 1, "name": "Arenero",
        "cats": [
            {"name": "Luna", "weight": 3.91, "initial_weight": 3.8, "picture": None, "picture_file": str(photo),
             "color": [225, 87, 89], "notify_visit": True, "alert_hours": 12},
            {"name": "Simba", "weight": 5.62, "initial_weight": 5.5, "picture": None, "picture_file": None,
             "color": None, "notify_visit": False, "alert_hours": 0},
        ],
        "settings": {"tolerance": 0.8, "smoothing": 0.2, "min_weight": 1.0, "notify_targets": ["notify.phone"],
                     "notify_unidentified": False, "notify_health": False, "record_unidentified": True},
        "state": {"history": hist, "last_visit": {"Luna": hist[1]["time"], "Simba": hist[0]["time"]},
                  "visits_today": {"Luna": 1, "Simba": 1}, "day": dt_util.now().date().isoformat(),
                  "alerted": {}, "daily": {}, "weights": {}, "health": {}},
    }
    calls = []

    async def _export(call):
        calls.append(call.data)
        return export

    entry = await _setup(hass)
    r = await hass.config_entries.options.async_init(entry.entry_id)
    assert "import_lci" in r["menu_options"]
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "import_lci"})
    # Litter Cat Identifier too old (no export action): explained, nothing changes
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"lci_entry": lci.entry_id})
    assert r["type"] == "form" and r["errors"] == {"base": "lci_unavailable"}
    hass.services.async_register("litter_cat_identifier", "export_data", _export, supports_response=SupportsResponse.ONLY)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"lci_entry": lci.entry_id})
    await hass.async_block_till_done()
    assert calls == [{"config_entry_id": lci.entry_id}]

    cats = {c["name"]: c for c in entry.options["cats"]}
    assert cats["Luna"]["weight"] == 3.91 and cats["Luna"]["alert_hours"] == 12 and cats["Luna"]["color"] == [225, 87, 89]
    assert cats["Luna"]["picture"].startswith("/api/uahpet/picture/")  # copied, survives removing Litter Cat Identifier
    # served to logged-in users only: entities hand out a signed URL
    pic = hass.states.get(_eid(hass, "sensor", "cat_luna_weight")).attributes["entity_picture"]
    anon = await hass_client_no_auth()
    assert "authSig=" in pic and (await anon.get(pic)).status == 200
    assert (await anon.get(cats["Luna"]["picture"])).status == 401
    assert entry.options["tolerance"] == 0.8 and entry.options["notify_health"] is False
    assert float(hass.states.get(_eid(hass, "sensor", "cat_simba_weight")).state) == 5.62
    last = hass.states.get(_eid(hass, "sensor", "last_visit"))
    assert last.state == "Simba" and len(last.attributes["history"]) == 2
    assert hass.states.get(_eid(hass, "sensor", "cat_luna_visits_today")).state == "1"


def test_half_inside_after_a_heavier_cat_and_steady_learning():
    # Mochi 6 kg and Pudin 3.6 kg: Mochi steps back in with half its body to cover its waste
    ci = CatIdentifier(profiles={"Mochi": {"weight": 6.0}, "Pudin": {"weight": 3.6}})
    ci.load(None)
    assert ci.record(6.0, 45, T0)["cat"] == "Mochi"
    v = ci.record(3.25, 17, T0 + timedelta(seconds=60))  # within the tolerance of Pudin, but right after Mochi
    assert v["cat"] == "unidentified" and v["reason"] == "partial_after_visit" and v["likely_cat"] == "Mochi"
    assert ci.record(2.4, 17, T0 + timedelta(seconds=90))["cat"] == "unidentified"  # outside ±0.5 kg
    assert ci.learned["Pudin"] == 3.6
    # Pudin itself right after Mochi, at its usual weight: still Pudin
    assert ci.record(3.6, 50, T0 + timedelta(seconds=110))["cat"] == "Pudin"
    # later, on its own: a light reading counts as Pudin but barely moves the learned weight (median)
    for i, kg in enumerate((3.6, 3.7, 3.15, 3.6)):
        assert ci.record(kg, 50, T0 + timedelta(hours=1 + i))["cat"] == "Pudin"
    assert ci.learned["Pudin"] >= 3.6


def test_visit_length_per_cat():
    ci = _ci()
    day = timedelta(days=1)
    ci.record(3.8, 40, T0 - 40 * day)
    ci.record(3.7, 80, T0 - 3 * day)
    ci.record(3.9, 60, T0)
    ci.record(5.5, 100, T0 + timedelta(hours=1))
    ci.record(None, 300, T0 + timedelta(hours=2))  # unidentified: not counted
    ci.record(3.8, None, T0 + timedelta(hours=3))  # no duration: not counted
    today = (T0 + timedelta(hours=3)).date()
    week = ci.duration_stats(today, 7)
    assert week["cats"]["Luna"] == {"count": 2, "avg": 70.0, "min": 60, "max": 80}
    assert week["cats"]["Simba"] == {"count": 1, "avg": 100.0, "min": 100, "max": 100}
    assert week["since"] == (T0 - 3 * day).date().isoformat()
    every = ci.duration_stats(today)
    assert every["cats"]["Luna"] == {"count": 3, "avg": 60.0, "min": 40, "max": 80}
    assert every["since"] == (T0 - 40 * day).date().isoformat()
    assert ci.duration_stats(today, 1)["cats"].keys() == {"Luna", "Simba"}

    # a correction moves the visit to the other cat
    ci.record(5.4, 120, T0 + timedelta(hours=4))
    ci.reassign_last("Luna")
    assert ci.duration_stats(today, 1)["cats"]["Luna"] == {"count": 2, "avg": 90.0, "min": 60, "max": 120}
    assert ci.duration_stats(today, 1)["cats"]["Simba"]["count"] == 1

    # kept on disk once the visits leave the log; worked out from the log for older data
    stored = ci.as_dict()
    stored["history"] = stored["history"][:2]
    again = _ci()
    again.load(stored)
    assert again.duration_stats(today) == ci.duration_stats(today)
    old = _ci()
    old.load({**ci.as_dict(), "durations": {}})
    assert old.duration_stats(today) == ci.duration_stats(today)

    # a removed cat drops out
    luna_only = CatIdentifier(profiles={"Luna": {"weight": 3.8}})
    luna_only.load(ci.as_dict())
    assert luna_only.duration_stats(today)["cats"].keys() == {"Luna"}
