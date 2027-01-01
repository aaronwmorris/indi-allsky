import re
import socket
import time
import json
import ssl
import requests
import logging

from .sensorBase import SensorBase
from ... import constants
from ..exceptions import SensorReadException


logger = logging.getLogger('indi_allsky')


_VAL_UNIT_RE = re.compile(r'^\s*([+-]?\d+(?:\.\d+)?)\s*(.*?)\s*$')


class TempApiEcowittLocal(SensorBase):
    """Ecowitt local gateway HTTP API sensor (/get_livedata_info)."""

    URL_TEMPLATE = '{base_url:s}/get_livedata_info'

    METADATA = {
        'name' : 'Ecowitt Local API',
        'description' : 'Ecowitt Local Gateway HTTP API Sensor',
        'count' : 10,
        'labels' : (
            'Temperature',
            'Feels Like Temperature',
            'Relative Humidity',
            'Pressure',
            'Wind Speed',
            'Wind Gusts',
            '1 Hour Rain',
            'Solar Radiation',
            'UV',
            'Dew Point',
        ),
        'types' : (
            constants.SENSOR_TEMPERATURE,
            constants.SENSOR_TEMPERATURE,
            constants.SENSOR_RELATIVE_HUMIDITY,
            constants.SENSOR_ATMOSPHERIC_PRESSURE,
            constants.SENSOR_WIND_SPEED,
            constants.SENSOR_WIND_SPEED,
            constants.SENSOR_PRECIPITATION,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_TEMPERATURE,
        ),
    }


    def __init__(self, *args, **kwargs):
        super(TempApiEcowittLocal, self).__init__(*args, **kwargs)

        logger.warning('Initializing [%s] Ecowitt Local API Sensor', self.name)

        host = self.config.get('TEMP_SENSOR', {}).get('ECOWITT_LOCAL_HOST', '').strip()
        if not host:
            raise Exception('Ecowitt Local Gateway host is empty')

        if host.startswith('http://') or host.startswith('https://'):
            base_url = host.rstrip('/')
        else:
            base_url = 'http://{0:s}'.format(host.rstrip('/'))

        self.url = self.URL_TEMPLATE.format(base_url=base_url)

        self.data = {
            'data' : tuple(),
        }

        self.next_run = time.time()  # run immediately
        self.next_run_offset = 60  # one minute


    @staticmethod
    def _parse_val_unit(val_raw, unit_raw=''):
        if val_raw is None:
            return None, ''

        val_str = str(val_raw).strip()
        if not val_str or val_str in ('--', 'None', 'null'):
            return None, ''

        m = _VAL_UNIT_RE.match(val_str)
        if not m:
            return None, ''

        num = float(m.group(1))
        unit = (unit_raw or m.group(2) or '').strip()
        return num, unit


    def _to_celsius(self, val, unit):
        if val is None:
            return 0.0

        u = unit.lower().lstrip('°')
        if u == 'f':
            return self.f2c(val)
        if u == 'k':
            return self.k2c(val)
        return val


    def _to_mph(self, val, unit):
        if val is None:
            return 0.0

        u = unit.lower()
        if u in ('km/h', 'kmph', 'kph'):
            return self.kmph2miph(val)
        if u in ('m/s', 'mps', ''):
            return self.mps2miph(val)
        if u in ('knots', 'knot', 'kt', 'kts'):
            return val / 0.8689762419
        return val  # mph


    def _to_hpa(self, val, unit):
        if val is None:
            return 0.0

        u = unit.lower()
        if u == 'inhg':
            return self.inHg2hpa(val)
        if u == 'mmhg':
            return val / 0.7500637554192107
        if u == 'psi':
            return val / 0.014503768077999999
        return val  # hpa / mb


    @staticmethod
    def _index_items(items):
        indexed = {}
        if not isinstance(items, (list, tuple)):
            return indexed
        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = item.get('id')
            if item_id is not None:
                indexed[str(item_id).lower()] = item
        return indexed


    def _get_item_val(self, indexed, *keys):
        for k in keys:
            item = indexed.get(k.lower())
            if item is not None:
                val, unit = self._parse_val_unit(item.get('val'), item.get('unit', ''))
                if val is not None:
                    return val, unit
        return None, ''


    def update(self):
        now = time.time()
        if now < self.next_run:
            return self.data

        self.next_run = now + self.next_run_offset

        try:
            r = requests.get(self.url, verify=True, timeout=(5.0, 10.0))
        except socket.gaierror as e:
            raise SensorReadException(str(e)) from e
        except socket.timeout as e:
            raise SensorReadException(str(e)) from e
        except requests.exceptions.ConnectTimeout as e:
            raise SensorReadException(str(e)) from e
        except requests.exceptions.ConnectionError as e:
            raise SensorReadException(str(e)) from e
        except requests.exceptions.ReadTimeout as e:
            raise SensorReadException(str(e)) from e
        except ssl.SSLCertVerificationError as e:
            raise SensorReadException(str(e)) from e
        except requests.exceptions.SSLError as e:
            raise SensorReadException(str(e)) from e

        if r.status_code >= 400:
            raise SensorReadException('Ecowitt Local API returned {0:d}'.format(r.status_code))

        try:
            r_data = r.json()
        except json.JSONDecodeError as e:
            raise SensorReadException(str(e)) from e

        if not isinstance(r_data, dict):
            raise SensorReadException('Ecowitt Local API returned invalid JSON object')

        common = self._index_items(r_data.get('common_list'))
        rain_items = self._index_items(r_data.get('rain'))
        piezo_items = self._index_items(r_data.get('piezoRain'))

        temp_val, temp_unit = self._get_item_val(common, '0x02')
        temp_c = self._to_celsius(temp_val, temp_unit)

        fl_val, fl_unit = self._get_item_val(common, '3', '0x04', '0x05')
        feels_like_c = self._to_celsius(fl_val, fl_unit) if fl_val is not None else temp_c

        rh_val, _ = self._get_item_val(common, '0x07')
        rel_h = rh_val if rh_val is not None else 0.0

        dp_val, dp_unit = self._get_item_val(common, '0x03')
        dewpt_c = self._to_celsius(dp_val, dp_unit) if dp_val is not None else None

        # Pressure may live in wh25 or in common_list (0x09 rel / 0x08 abs)
        pressure_val, pressure_unit = (None, '')
        wh25_list = r_data.get('wh25')
        if isinstance(wh25_list, (list, tuple)) and wh25_list and isinstance(wh25_list[0], dict):
            wh25 = wh25_list[0]
            pressure_val, pressure_unit = self._parse_val_unit(
                wh25.get('rel') or wh25.get('abs'),
                wh25.get('unit_pressure', ''),
            )
        if pressure_val is None:
            pressure_val, pressure_unit = self._get_item_val(common, '0x09', '0x08')
        pressure_hpa = self._to_hpa(pressure_val, pressure_unit)

        ws_val, ws_unit = self._get_item_val(common, '0x0b')
        wind_speed_mph = self._to_mph(ws_val, ws_unit)

        wg_val, wg_unit = self._get_item_val(common, '0x0c')
        wind_gust_mph = self._to_mph(wg_val, wg_unit)

        wd_val, _ = self._get_item_val(common, '0x0a')
        wind_dir = wd_val if wd_val is not None else 0.0

        rain_val, rain_unit = self._get_item_val(rain_items, '0x0e')
        if rain_val is None:
            rain_val, rain_unit = self._get_item_val(piezo_items, '0x0e')
        if rain_val is None:
            rain_val, rain_unit = self._get_item_val(common, '0x0e')
        rain_rate = rain_val if rain_val is not None else 0.0

        solar_val, _ = self._get_item_val(common, '0x15')
        solar_radiation = solar_val if solar_val is not None else 0.0

        uv_val, _ = self._get_item_val(common, '0x17', '0x16')
        uv = uv_val if uv_val is not None else 0.0

        logger.info('[%s] Ecowitt Local API - temp: %0.1fc, feels like: %0.1fc, humidity: %d%%', self.name, temp_c, feels_like_c, rel_h)

        try:
            dew_point_c = self.get_dew_point_c(temp_c, rel_h)
            frost_point_c = self.get_frost_point_c(temp_c, dew_point_c)
        except ValueError as e:
            logger.error('Dew Point calculation error - ValueError: %s', str(e))
            dew_point_c = 0.0
            frost_point_c = 0.0

        if dewpt_c is None:
            dewpt_c = dew_point_c

        heat_index_c = self.get_heat_index_c(temp_c, rel_h)

        rain_unit_lower = rain_unit.lower()
        if self.config.get('TEMP_DISPLAY') == 'f':
            current_temp = self.c2f(temp_c)
            current_dp = self.c2f(dew_point_c)
            current_dewpt = self.c2f(dewpt_c)
            current_fp = self.c2f(frost_point_c)
            current_hi = self.c2f(heat_index_c)
            current_fl = self.c2f(feels_like_c)
            current_rain = self.mm2in(rain_rate) if rain_unit_lower.startswith('mm') else rain_rate
        elif self.config.get('TEMP_DISPLAY') == 'k':
            current_temp = self.c2k(temp_c)
            current_dp = self.c2k(dew_point_c)
            current_dewpt = self.c2k(dewpt_c)
            current_fp = self.c2k(frost_point_c)
            current_hi = self.c2k(heat_index_c)
            current_fl = self.c2k(feels_like_c)
            current_rain = rain_rate * 25.4 if rain_unit_lower.startswith('in') else rain_rate
        else:
            current_temp = temp_c
            current_dp = dew_point_c
            current_dewpt = dewpt_c
            current_fp = frost_point_c
            current_hi = heat_index_c
            current_fl = feels_like_c
            current_rain = rain_rate * 25.4 if rain_unit_lower.startswith('in') else rain_rate

        if self.config.get('WINDSPEED_DISPLAY') == 'mph':
            current_wind_speed = wind_speed_mph
            current_wind_gust = wind_gust_mph
        elif self.config.get('WINDSPEED_DISPLAY') == 'knots':
            current_wind_speed = self.mph2knots(wind_speed_mph)
            current_wind_gust = self.mph2knots(wind_gust_mph)
        elif self.config.get('WINDSPEED_DISPLAY') == 'kph':
            current_wind_speed = self.mph2kmph(wind_speed_mph)
            current_wind_gust = self.mph2kmph(wind_gust_mph)
        else:
            current_wind_speed = self.mph2mps(wind_speed_mph)
            current_wind_gust = self.mph2mps(wind_gust_mph)

        if self.config.get('PRESSURE_DISPLAY') == 'psi':
            current_pressure = self.hPa2psi(pressure_hpa)
        elif self.config.get('PRESSURE_DISPLAY') == 'inHg':
            current_pressure = self.hPa2inHg(pressure_hpa)
        elif self.config.get('PRESSURE_DISPLAY') == 'mmHg':
            current_pressure = self.hPa2mmHg(pressure_hpa)
        else:
            current_pressure = pressure_hpa

        self.data = {
            'dew_point' : current_dp,
            'frost_point' : current_fp,
            'heat_index' : current_hi,
            'wind_degrees' : wind_dir,
            'data' : (
                current_temp,
                current_fl,
                rel_h,
                current_pressure,
                current_wind_speed,
                current_wind_gust,
                current_rain,
                solar_radiation,
                uv,
                current_dewpt,
            ),
        }

        return self.data
