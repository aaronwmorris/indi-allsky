"""Readable name for the location selected as the system timezone by setup.sh."""

from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import TZPATH

from .companion_astronomy import camera_timezone
from .overlay.countryFlagChoices import COUNTRY_FLAG_CHOICES


TIMEZONE_FILE = Path('/etc/timezone')


def get_install_timezone():
    """Return the system timezone name, such as Australia/Brisbane, or an empty string."""
    system_zone = camera_timezone(SimpleNamespace(local=True, tz=None, utc_offset=0))
    name = getattr(system_zone, 'key', None)
    if not name:
        # /etc/localtime can be a copy, which does not identify its timezone.
        try:
            name = TIMEZONE_FILE.read_text(encoding='utf-8').strip()
        except (OSError, UnicodeDecodeError):
            name = ''
    return name


@lru_cache(maxsize=8)
def _timezone_country(name):
    for root in TZPATH:
        try:
            table = Path(root, 'zone.tab').read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue

        for line in table.splitlines():
            columns = line.split('\t')
            if len(columns) > 2 and columns[2] == name:
                return dict(COUNTRY_FLAG_CHOICES).get(columns[0], '')
    return ''


def describe_timezone(name):
    """Turn a timezone name into 'City, Country'.

    Zones that are not places, such as UTC or Etc/GMT+10, return an empty string.
    """
    region, separator, place = name.partition('/')
    if not separator or region == 'Etc':
        return ''

    city = place.rsplit('/', 1)[-1].replace('_', ' ')
    country = _timezone_country(name)
    if not country or country == city:
        return city
    return '{0:s}, {1:s}'.format(city, country)


def get_install_location():
    """Return the location selected during setup as text, or an empty string."""
    return describe_timezone(get_install_timezone())
