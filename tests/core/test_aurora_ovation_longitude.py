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
