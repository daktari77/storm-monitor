import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from storm_monitor.sources import space_weather as sw

FIXTURES = Path(__file__).parent / "fixtures"
WWV = (FIXTURES / "wwv.txt").read_text()
XRAY, KP, SSN = (
    json.loads((FIXTURES / f"{name}.json").read_text()) for name in ("xray", "kp_forecast", "ssn")
)
BAND = "0.1-0.8nm"


def test_wwv():
    assert sw.parse_wwv(WWV).value == {"sfi": 105, "a_index": 6, "k_index": 3.0}


@pytest.mark.parametrize("text", ["", "<html>errore</html>", WWV.split("The estimated")[0]])
def test_wwv_rejects_wrong_reply(text):
    with pytest.raises(ValueError):
        sw.parse_wwv(text)


def test_xray_class():
    fluxes = (5e-8, 2.5e-7, 1e-6, 3.2e-5, 1.2e-4)
    assert [sw.xray_class(f) for f in fluxes] == ["A5.0", "B2.5", "C1.0", "M3.2", "X1.2"]


def test_xray_class_boundaries():
    fluxes = (1e-7, 9.96e-8, 9.96e-7, 9.996e-5, 2.8e-3, 1e-9)
    expected = ["B1.0", "B1.0", "C1.0", "X1.0", "X28.0", "A0.1"]
    assert [sw.xray_class(f) for f in fluxes] == expected


@pytest.mark.parametrize("flux", [0, -1e-6, float("nan"), float("inf")])
def test_xray_class_rejects_invalid_flux(flux):
    with pytest.raises(ValueError):
        sw.xray_class(flux)


def xray_row(time_tag, flux, energy=BAND):
    return {"time_tag": time_tag, "flux": flux, "energy": energy}


def test_parse_xray_uses_latest_valid_long_band():
    data = [
        xray_row("2026-12-29T10:02:00Z", 3.2e-5),
        xray_row("2026-12-29T10:01:00Z", 1e-6),
        xray_row("2026-12-29T10:03:00Z", 0),
        xray_row("2026-12-29T10:04:00Z", None),
        xray_row("2026-12-29T10:05:00Z", 1.2e-4, "0.05-0.4nm"),
    ]
    reading = sw.parse_xray(data)
    assert (reading.value, reading.at) == ("M3.2", datetime(2026, 12, 29, 10, 2, tzinfo=UTC))
    latest = [r for r in XRAY if r["energy"] == BAND][-1]
    assert sw.parse_xray(XRAY).value == sw.xray_class(latest["flux"])


@pytest.mark.parametrize("data", [{}, [], [1], [xray_row("2026-12-29T10:00:00Z", 0)]])
def test_parse_xray_rejects_wrong_reply(data):
    with pytest.raises(ValueError):
        sw.parse_xray(data)


def test_kp_forecast_excludes_observed():
    predicted = [r for r in KP if r["observed"] == "predicted"]
    assert len(predicted) == 3 and {r["observed"] for r in KP} == {
        "observed",
        "estimated",
        "predicted",
    }
    assert sw.parse_kp_forecast(KP).value == [
        (datetime.fromisoformat(r["time_tag"]).replace(tzinfo=UTC), r["kp"]) for r in predicted
    ]


@pytest.mark.parametrize("data", [{}, [], [["time_tag", "kp"]], [{"kp": 1}]])
def test_kp_forecast_rejects_wrong_reply(data):
    with pytest.raises(ValueError):
        sw.parse_kp_forecast(data)


def test_ssn_uses_latest_date():
    assert sw.parse_ssn(SSN).value == 86
    assert sw.parse_ssn([SSN[3], SSN[0], SSN[2], {"Obsdate": "x"}, SSN[1]]).value == 86


@pytest.mark.parametrize("data", [{}, [], [{"Obsdate": "2026-12-29T00:00:00"}]])
def test_ssn_rejects_wrong_reply(data):
    with pytest.raises(ValueError):
        sw.parse_ssn(data)


def test_build_space_weather():
    forecast = [(datetime(2026, 12, 30, tzinfo=UTC), 2.0)]
    wwv = {"sfi": 105, "a_index": 6, "k_index": 3.0}
    assert sw.build_space_weather(wwv, "C1.0", forecast, 86) == sw.SpaceWeather(
        105, 6, 3.0, 86, "C1.0", forecast
    )
    empty = sw.SpaceWeather(None, None, None, None, None, [])
    assert sw.build_space_weather(None, None, None, None) == empty


@pytest.mark.parametrize(
    ("fetch", "path", "body", "expected"),
    [
        ("fetch_wwv", "text/wwv.txt", WWV, {"sfi": 105, "a_index": 6, "k_index": 3.0}),
        (
            "fetch_xray",
            "json/goes/primary/xrays-6-hour.json",
            json.dumps([xray_row("2026-12-29T10:00:00Z", 1e-6)]),
            "C1.0",
        ),
        (
            "fetch_kp_forecast",
            "products/noaa-planetary-k-index-forecast.json",
            json.dumps([{"time_tag": "2026-12-30T00:00:00", "kp": 2, "observed": "predicted"}]),
            [(datetime(2026, 12, 30, tzinfo=UTC), 2.0)],
        ),
        ("fetch_ssn", "json/solar-cycle/swpc_observed_ssn.json", json.dumps(SSN), 86),
    ],
)
async def test_fetch(fetch, path, body, expected):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, text=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert (await getattr(sw, fetch)(client)).value == expected
    assert seen == ["https://services.swpc.noaa.gov/" + path]


def test_intervals():
    assert (
        sw.WWV_INTERVAL_S,
        sw.XRAY_INTERVAL_S,
        sw.KP_FORECAST_INTERVAL_S,
        sw.SSN_INTERVAL_S,
    ) == (1800, 300, 10800, 86400)


# --- Età propria dei dati ---


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def predicted(*times):
    return [{"time_tag": time, "kp": 2, "observed": "predicted"} for time in times]


@pytest.mark.parametrize(
    ("reading", "time", "last_good", "first_old"),
    [
        (sw.parse_wwv(WWV), "2026-12-29T18:05", "2026-12-30T03:05", "2026-12-30T03:06"),
        (
            sw.parse_xray([xray_row("2026-12-29T10:00:00Z", 1e-6)]),
            "2026-12-29T10:00",
            "2026-12-29T10:30",
            "2026-12-29T10:31",
        ),
        (sw.parse_ssn(SSN), "2026-12-29T00:00", "2027-01-01T00:00", "2027-01-01T00:01"),
        # L'ultima fascia prevista comincia alle 6 e finisce alle 9.
        (sw.parse_kp_forecast(KP), "2026-12-30T00:00", "2026-12-30T09:00", "2026-12-30T09:01"),
    ],
)
def test_data_age_limits(reading, time, last_good, first_old):
    assert reading.at == at(time)
    assert reading.is_old(at(last_good)) is False
    assert reading.is_old(at(first_old)) is True


def test_old_valid_xray_row_behind_invalid_ones_is_old():
    rows = [xray_row(f"2026-12-29T10:{minute}:00Z", 0) for minute in range(10, 59)]
    reading = sw.parse_xray([xray_row("2026-12-29T10:00:00Z", 1e-6), *rows])
    assert reading.value == "C1.0" and reading.is_old(at("2026-12-29T10:59"))


@pytest.mark.parametrize(
    "reading",
    [
        sw.parse_wwv(WWV.replace("2026 Dec 29 1805", "2030 Dec 29 1805")),
        sw.parse_xray([xray_row("2030-12-29T10:00:00Z", 1e-6)]),
        sw.parse_ssn([{"Obsdate": "2030-12-29T00:00:00", "swpc_ssn": 5}]),
        sw.parse_kp_forecast(predicted("2030-12-29T00:00:00")),
    ],
)
def test_data_from_the_future_is_not_current(reading):
    assert reading.is_old(at("2026-12-29T20:00")) is True


def test_small_clock_differences_are_tolerated():
    reading = sw.parse_xray([xray_row("2026-12-29T10:05:00Z", 1e-6)])
    assert reading.is_old(at("2026-12-29T10:00")) is False


def test_wrong_kp_slot_in_the_future_does_not_extend_the_forecast():
    reading = sw.parse_kp_forecast(predicted("2026-12-29T00:00:00", "2099-01-01T00:00:00"))
    assert reading.is_old(at("2026-12-29T02:00")) is False
    assert reading.is_old(at("2027-01-10T00:00")) is True


def test_kp_reply_without_predictions_is_old():
    row = {"time_tag": "2026-12-29T18:00:00", "kp": 2, "observed": "observed"}
    reading = sw.parse_kp_forecast([row])
    assert reading.value == [] and reading.is_old(at("2026-12-29T18:00"))


@pytest.mark.parametrize(
    "issued", ["", ":Issued: 2026 Foo 29 1805 UTC", ":Issued: 2026 Dec 45 1805 UTC"]
)
def test_wwv_without_a_valid_time_is_rejected(issued):
    with pytest.raises(ValueError):
        sw.parse_wwv(WWV.replace(":Issued: 2026 Dec 29 1805 UTC", issued))


@pytest.mark.parametrize(
    "time", [f"{hour:02}:{minute}" for hour in range(24) for minute in ("01", "59")]
)
def test_kp_forecast_is_current_all_day_long(time):
    """Forma reale: la giornata in corso è stimata e il primo valore previsto è a mezzanotte."""
    kinds = {"2026-12-28T21:00:00": "observed", "2026-12-29T00:00:00": "observed"}
    kinds |= {"2026-12-29T03:00:00": "observed"}
    kinds |= {f"2026-12-29T{hour:02}:00:00": "estimated" for hour in range(6, 24, 3)}
    kinds |= {
        f"2026-12-{day}T{hour:02}:00:00": "predicted"
        for day in (30, 31)
        for hour in range(0, 24, 3)
    }
    rows = [{"time_tag": when, "kp": 2, "observed": kind} for when, kind in kinds.items()]
    reading = sw.parse_kp_forecast(rows)
    for day in (29, 30, 31):
        assert reading.is_old(at(f"2026-12-{day}T{time}")) is False
    assert reading.is_old(at("2027-01-01T00:01")) is True
    assert reading.is_old(at("2026-12-28T12:00")) is True


@pytest.mark.parametrize("year", ["0001", "1999", "2100", "9999"])
@pytest.mark.parametrize("zone", ["", "+14:00", "-12:00"])
def test_rows_with_an_implausible_date_are_ignored(year, zone):
    when = f"{year}-01-01T00:00:00{zone}"
    if year == "9999":
        when = f"9999-12-31T23:59:59{zone}"
    good = "2026-12-29T10:00:00"
    kp = {"time_tag": when, "kp": 2, "observed": "predicted"}
    for parse, bad, valid in (
        (sw.parse_xray, xray_row(when, 1e-6), xray_row(good, 1e-6)),
        (sw.parse_ssn, {"Obsdate": when, "swpc_ssn": 5}, {"Obsdate": good, "swpc_ssn": 5}),
        (sw.parse_kp_forecast, kp, {**kp, "time_tag": good}),
    ):
        with pytest.raises(ValueError):
            parse([bad])
        assert parse([bad, valid]).at == at("2026-12-29T10:00")


@pytest.mark.parametrize("year", ["0001", "1999", "2100", "9999"])
def test_wwv_with_an_implausible_date_is_rejected(year):
    with pytest.raises(ValueError):
        sw.parse_wwv(WWV.replace("2026 Dec 29", f"{year} Dec 31"))
