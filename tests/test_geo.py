import pytest

from storm_monitor.geo import (
    bearing_deg,
    compass_it,
    destination,
    distance_km,
    latlon_to_locator,
    locator_to_latlon,
)


def test_locator():
    assert locator_to_latlon("JN61") == pytest.approx((41.5, 13.0))
    assert locator_to_latlon("jn61fv") == pytest.approx((41.8958, 12.4583), abs=1e-3)
    assert latlon_to_locator(41.8958, 12.4583) == "JN61fv"


@pytest.mark.parametrize("bad", ["", "JN6", "ZZ99", "JN61zz", "1234"])
def test_locator_invalid(bad):
    with pytest.raises(ValueError):
        locator_to_latlon(bad)


def test_distance_and_bearing():
    assert distance_km(41.9, 12.5, 45.46, 9.19) == pytest.approx(477, abs=3)
    assert bearing_deg(0, 0, 0, 1) == pytest.approx(90)
    assert [compass_it(d) for d in (0, 45, 225, 270, 315, 359)] == [
        "N",
        "NE",
        "SO",
        "O",
        "NO",
        "N",
    ]


@pytest.mark.parametrize("start", [(42.0, 12.5), (0.0, 179.99), (89.99, 10.0), (-60.0, -180.0)])
@pytest.mark.parametrize("bearing", [0, 45, 315])
def test_destination_is_at_the_given_distance(start, bearing):
    lat, lon = destination(*start, bearing, 10)
    assert -90 <= lat <= 90 and -180 <= lon <= 180
    assert distance_km(*start, lat, lon) == pytest.approx(10)
    assert bearing_deg(*start, lat, lon) == pytest.approx(bearing, abs=1e-6)
