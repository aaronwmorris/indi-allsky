from types import SimpleNamespace

import pytest

from indi_allsky import install_location


@pytest.fixture
def zone_table(monkeypatch, tmp_path):
    (tmp_path / 'zone.tab').write_text(
        '# comment\n'
        'AU\t-2728+15302\tAustralia/Brisbane\tQueensland (most areas)\n'
        'US\t+404251-0740023\tAmerica/New_York\tEastern (most areas)\n'
        'AR\t-3436-05827\tAmerica/Argentina/Buenos_Aires\tBuenos Aires\n'
        'SG\t+0117+10351\tAsia/Singapore\n',
        encoding='utf-8',
    )
    monkeypatch.setattr(install_location, 'TZPATH', (str(tmp_path / 'missing'), str(tmp_path)))
    install_location._timezone_country.cache_clear()
    yield
    install_location._timezone_country.cache_clear()


@pytest.mark.parametrize(
    ('name', 'expected'),
    [
        ('Australia/Brisbane', 'Brisbane, Australia'),
        ('America/New_York', 'New York, United States'),
        ('America/Argentina/Buenos_Aires', 'Buenos Aires, Argentina'),
        ('Asia/Singapore', 'Singapore'),
        ('Australia/Queensland', 'Queensland'),  # alias without a country entry
        ('Etc/GMT+10', ''),
        ('UTC', ''),
        ('', ''),
    ],
)
def test_describe_timezone(zone_table, name, expected):
    assert install_location.describe_timezone(name) == expected


def test_install_location_prefers_system_zone_then_timezone_file(zone_table, monkeypatch, tmp_path):
    timezone_file = tmp_path / 'timezone'
    monkeypatch.setattr(install_location, 'TIMEZONE_FILE', timezone_file)
    monkeypatch.setattr(install_location, 'camera_timezone', lambda camera: SimpleNamespace(key=None))
    assert install_location.get_install_location() == ''

    timezone_file.write_text('Australia/Brisbane\n', encoding='utf-8')
    assert install_location.get_install_location() == 'Brisbane, Australia'

    monkeypatch.setattr(install_location, 'camera_timezone', lambda camera: SimpleNamespace(key='America/New_York'))
    assert install_location.get_install_location() == 'New York, United States'
