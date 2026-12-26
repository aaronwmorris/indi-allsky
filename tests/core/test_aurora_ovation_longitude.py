from datetime import datetime, timedelta, timezone

from indi_allsky.aurora import IndiAllskyAuroraUpdate


def test_ovation_longitude_wraps_across_zero_degrees():
    updater = IndiAllskyAuroraUpdate.__new__(IndiAllskyAuroraUpdate)
    json_data = {
        'coordinates': [
            [359, 0, 10],
            [0, 0, 20],
            [1, 0, 30],
        ],
    }

    maximum, average = updater.processOvationLocationData(
        json_data,
        latitude=0,
        longitude=0,
    )

    assert maximum == 30
    assert average == 20


def test_ovation_longitude_wraps_past_360_degrees():
    updater = IndiAllskyAuroraUpdate.__new__(IndiAllskyAuroraUpdate)
    json_data = {
        'coordinates': [
            [358, 0, 10],
            [359, 0, 20],
            [0, 0, 30],
        ],
    }

    maximum, average = updater.processOvationLocationData(
        json_data,
        latitude=0,
        longitude=359,
    )

    assert maximum == 30
    assert average == 20


def test_solar_wind_plasma_uses_plasma_source_not_magnetic_source():
    updater = IndiAllskyAuroraUpdate.__new__(IndiAllskyAuroraUpdate)
    updater.solar_wind_plasma_source = 'PLASMA'
    updater.solar_wind_mag_source = 'MAG'
    now = datetime.now(timezone.utc)

    def reading(source, minutes_ago, density, speed, temperature):
        return {
            'source': source,
            'time_tag': (now - timedelta(minutes=minutes_ago)).strftime('%Y-%m-%dT%H:%M:%S'),
            'proton_density': density,
            'proton_speed': speed,
            'proton_temperature': temperature,
        }

    result = updater.processSolarWindPlasmaData([
        reading('PLASMA', 1, 2, 400, 200),
        reading('PLASMA', 2, 4, 600, 400),
        reading('MAG', 1, 99, 900, 900),
        reading('PLASMA', 30, 99, 900, 900),
    ])

    assert result == (3, 500, 300)

def test_ovation_negative_longitude_is_converted_to_noaa_range():
    updater = IndiAllskyAuroraUpdate.__new__(IndiAllskyAuroraUpdate)
    json_data = {
        'coordinates': [
            [351, 0, 10],
            [359, 0, 20],
            [0, 0, 30],
            [8, 0, 40],
        ],
    }

    maximum, average = updater.processOvationLocationData(
        json_data,
        latitude=0,
        longitude=-1,
    )

    assert maximum == 40
    assert average == 25
