import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import socket
import re
import ssl
import statistics
#import math
import json
import urllib3.exceptions
import requests
import numpy
import logging

from .flask import db
from .flask.miscDb import miscDb


logger = logging.getLogger('indi_allsky')


### Ovation home page
# https://www.spaceweather.gov/products/aurora-30-minute-forecast


### KP-Index home page
# https://www.spaceweather.gov/products/planetary-k-index


### Solar Wind home page
# https://www.spaceweather.gov/products/solar-wind


class IndiAllskyAuroraUpdate(object):

    ovation_json_url = 'https://services.swpc.noaa.gov/json/ovation_aurora_latest.json'

    kpindex_json_url = 'https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json'

    solar_wind_mag_json_url = 'https://services.swpc.noaa.gov/json/rtsw/rtsw_mag_1m.json'
    solar_wind_mag_source = 'SOLAR1'  # SOLAR1 (active), ACE, IMAP, DSCOVR

    solar_wind_plasma_json_url = 'https://services.swpc.noaa.gov/json/rtsw/rtsw_wind_1m.json'
    solar_wind_plasma_source = 'SOLAR1'  # SOLAR1 (active), ACE, IMAP, DSCOVR

    hemi_power_url = 'https://services.swpc.noaa.gov/text/aurora-nowcast-hemi-power.txt'


    def __init__(self, config):
        self.config = config

        self._miscDb = miscDb(self.config)


        ### caching the data allows multiple cameras to be updated in the same run
        self.ovation_json_data = None
        self.kpindex_json_data = None
        self.solar_wind_mag_json_data = None
        self.solar_wind_plasma_json_data = None
        self.hemi_power_data = None


    def update(self, camera):
        """Update the camera record with whichever aurora feeds are available.

        Each data source is handled independently, so a failed feed does not
        prevent successful sources from updating the camera. Downloaded feed
        data is cached on this instance for reuse across cameras in the same
        update run. The database record is committed only if at least one
        source updates successfully.
        """
        latitude = camera.latitude
        longitude = camera.longitude


        if camera.data:
            camera_data = dict(camera.data)
        else:
            camera_data = dict()


        camera_update = False

        try:
            self.update_ovation(camera_data, latitude, longitude)
            camera_update = True
        except AuroraDataUpdateFailure:
            pass
        except AuroraDataProcessingError:
            pass


        try:
            self.update_kpindex(camera_data)
            camera_update = True
        except AuroraDataUpdateFailure:
            pass
        except AuroraDataProcessingError:
            pass


        try:
            self.update_solar_wind_mag_data(camera_data)
            camera_update = True
        except AuroraDataUpdateFailure:
            pass
        except AuroraDataProcessingError:
            pass


        try:
            self.update_solar_wind_plasma_data(camera_data)
            camera_update = True
        except AuroraDataUpdateFailure:
            pass
        except AuroraDataProcessingError:
            pass


        try:
            self.update_hemi_power_data(camera_data)
            camera_update = True
        except AuroraDataUpdateFailure:
            pass
        except AuroraDataProcessingError:
            pass


        if camera_update:
            camera_data['AURORA_DATA_TS'] = int(time.time())
            camera.data = camera_data
            db.session.commit()


    def update_ovation(self, camera_data, latitude, longitude):
        if not self.ovation_json_data:
            try:
                self.ovation_json_data = self.download_json(self.ovation_json_url)
            except json.JSONDecodeError as e:
                logger.error('JSON parse error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.gaierror as e:
                logger.error('Name resolution error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.timeout as e:
                logger.error('Timeout error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectTimeout as e:
                logger.error('Connection timeout: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectionError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ReadTimeout as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except urllib3.exceptions.ReadTimeoutError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except ssl.SSLCertVerificationError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.SSLError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e


        if isinstance(self.ovation_json_data, type(None)):
            # HTTP error condition
            raise AuroraDataUpdateFailure('HTTP error')


        max_ovation, avg_ovation = self.processOvationLocationData(self.ovation_json_data, latitude, longitude)
        logger.info('Max Ovation: %d', max_ovation)
        logger.info('Avg Ovation: %0.2f', avg_ovation)

        camera_data['OVATION_MAX'] = max_ovation


    def processOvationLocationData(self, json_data, latitude, longitude):
        """Return the maximum and mean OVATION scores around an observing site.

        The NOAA grid is searched over a 15-by-19 coordinate grid centred on the
        observing site (15 latitude values and 19 longitude values). The feed uses longitudes in the 0–360 range,
        so the supplied observing longitude is converted when it is negative.
        Returning both values gives callers a peak score and a broader
        indication of nearby auroral activity.

        The input is expected to contain NOAA coordinate records; the result
        is a (maximum_score, mean_score) pair.
        """
        # Check a 15-by-19 coordinate grid and aggregate the available OVATION scores.

        logger.warning('Looking up data for %0.1f, %0.1f', latitude, longitude)

        if longitude < 0:
            longitude = 360 + longitude  # longitude is negative


        # 1 degree is ~69 miles (equator), 7 degrees should be just under 500 miles

        # this will not work exactly right at the north and south poles above 80 degrees latitude
        lat_int = round(latitude)
        lat_list = [lat_int + x for x in range(-7, 8)]

        # longitude gets more compressed the further north/south from equator
        long_int = round(longitude)
        long_list = [long_int + x for x in range(-9, 10)]  # expand a bit


        # fix longitudes that cross 0/360
        for i in long_list:
            if i < 0:
                i = 360 + i  # i is negative
            elif i > 360:
                i = i - 360


        data_list = list()
        for i in json_data['coordinates']:
            #logger.info('%s', i)

            for long_val in long_list:
                for lat_val in lat_list:
                    if i[0] == long_val and i[1] == lat_val:
                        data_list.append(int(i[2]))


        #logger.info('Data: %s', data_list)

        return max(data_list), sum(data_list) / len(data_list)


    def update_kpindex(self, camera_data):
        if not self.kpindex_json_data:
            try:
                self.kpindex_json_data = self.download_json(self.kpindex_json_url)
            except json.JSONDecodeError as e:
                logger.error('JSON parse error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.gaierror as e:
                logger.error('Name resolution error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.timeout as e:
                logger.error('Timeout error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectTimeout as e:
                logger.error('Connection timeout: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectionError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except urllib3.exceptions.ReadTimeoutError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except ssl.SSLCertVerificationError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.SSLError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e


        if isinstance(self.kpindex_json_data, type(None)):
            raise AuroraDataUpdateFailure('No kpindex data')


        kpindex, kpindex_poly = self.processKpindexPoly(self.kpindex_json_data)
        logger.info('kpindex: %0.2f', kpindex)
        logger.info('Data: x = %0.2f, b = %0.2f', kpindex_poly.coef[0], kpindex_poly.coef[1])

        camera_data['KPINDEX_CURRENT'] = round(kpindex, 2)
        camera_data['KPINDEX_COEF'] = round(kpindex_poly.coef[0], 2)


    def processKpindexPoly(self, json_data):
        """Return the latest Kp value and a linear fit to the available data.

        The latest value is kept separately for the current-condition display.
        A degree-one polynomial is fitted to the numeric Kp readings to provide
        a simple trend for callers. Readings that raise ValueError during
        float conversion are skipped; other malformed values may raise an
        exception. The latest record must contain a Kp value convertible to a
        float. The polynomial is converted back from NumPy's scaled fit domain
        before it is returned.
        """
        kp_last = float(json_data[-1]['Kp'])

        kp_list = list()
        for k in json_data:
            try:
                kp_list.append(float(k['Kp']))
            except ValueError:
                logger.error('Invalid float: %s', str(k['Kp']))
                continue


        #logger.info('kpindex data: %s', kp_list)

        x = numpy.arange(0, len(kp_list))
        y = numpy.array(kp_list)

        # use linear regression to calculate general trend
        p_fitted = numpy.polynomial.Polynomial.fit(x, y, deg=1)

        return kp_last, p_fitted.convert()


    def update_solar_wind_mag_data(self, camera_data):
        if not self.solar_wind_mag_json_data:
            try:
                self.solar_wind_mag_json_data = self.download_json(self.solar_wind_mag_json_url)
            except json.JSONDecodeError as e:
                logger.error('JSON parse error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.gaierror as e:
                logger.error('Name resolution error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.timeout as e:
                logger.error('Timeout error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectTimeout as e:
                logger.error('Connection timeout: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectionError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except urllib3.exceptions.ReadTimeoutError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except ssl.SSLCertVerificationError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.SSLError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e


        if isinstance(self.solar_wind_mag_json_data, type(None)):
            raise AuroraDataUpdateFailure('No solar wind data')


        try:
            mean_Bt, mean_gsm_Bz = self.processSolarWindMagData(self.solar_wind_mag_json_data)
        except ValueError as e:
            logger.error('Solar Wind processing error: %s', str(e))
            raise AuroraDataProcessingError from e
        except KeyError as e:
            logger.error('Solar Wind processing error: %s', str(e))
            raise AuroraDataProcessingError from e
        except IndexError as e:
            logger.error('Solar Wind processing error: %s', str(e))
            raise AuroraDataProcessingError from e


        logger.info('Aurora - Bt: %0.2f, GSM Bz: %0.2f', mean_Bt, mean_gsm_Bz)

        camera_data['AURORA_MAG_BT'] = round(mean_Bt, 2)
        camera_data['AURORA_MAG_GSM_BZ'] = round(mean_gsm_Bz, 2)


    def processSolarWindMagData(self, json_data):
        """Return recent mean Bt and GSM Bz readings from the active source.

        The feed can contain measurements from multiple spacecraft, so only
        records matching solar_wind_mag_source are used. Entries with null
        timestamps or magnetic-field values are ignored, and the remaining
        readings are restricted to the last 20 minutes. Non-null timestamps
        and field values are converted directly, so malformed values can raise
        conversion errors. If no valid readings remain in the time window,
        calculating the mean raises StatisticsError.

        Averaging this window smooths individual measurements while keeping
        the result responsive to current solar-wind conditions. The returned
        pair is (mean_Bt, mean_gsm_Bz).
        """
        # Only entries from the correct source
        solar_wind_mag_source_filtered = filter(lambda x: x['source'] == self.solar_wind_mag_source, json_data)

        mag_data_list = list()
        for entry in solar_wind_mag_source_filtered:
            time_tag = entry['time_tag']
            bt = entry['bt']
            bz_gsm = entry['bz_gsm']


            # skip entries with null values
            if isinstance(time_tag, type(None)):
                continue

            if isinstance(bt, type(None)):
                continue

            if isinstance(bz_gsm, type(None)):
                continue


            data = {
                'time_tag'  : datetime.strptime(time_tag, '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc),
                'bt'        : float(bt),
                'bz_gsm'    : float(bz_gsm),
            }

            mag_data_list.append(data)


        now_utc_minus_20m = datetime.now(timezone.utc) - timedelta(minutes=20)
        mag_data_20m = filter(lambda x: x['time_tag'] > now_utc_minus_20m, mag_data_list)


        bt_list = list()
        bz_gsm_list = list()
        for x in mag_data_20m:
            bt_list.append(x['bt'])
            bz_gsm_list.append(x['bz_gsm'])


        mean_Bt = statistics.mean(bt_list)
        mean_gsm_Bz = statistics.mean(bz_gsm_list)


        return mean_Bt, mean_gsm_Bz


    def update_solar_wind_plasma_data(self, camera_data):
        if not self.solar_wind_plasma_json_data:
            try:
                self.solar_wind_plasma_json_data = self.download_json(self.solar_wind_plasma_json_url)
            except json.JSONDecodeError as e:
                logger.error('JSON parse error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.gaierror as e:
                logger.error('Name resolution error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.timeout as e:
                logger.error('Timeout error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectTimeout as e:
                logger.error('Connection timeout: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectionError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except urllib3.exceptions.ReadTimeoutError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except ssl.SSLCertVerificationError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.SSLError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e


        if isinstance(self.solar_wind_plasma_json_data, type(None)):
            raise AuroraDataUpdateFailure('No solar wind plasma data')


        try:
            mean_density, mean_speed, mean_temperature = self.processSolarWindPlasmaData(self.solar_wind_plasma_json_data)
        except ValueError as e:
            logger.error('Solar Wind processing error: %s', str(e))
            raise AuroraDataProcessingError from e
        except KeyError as e:
            logger.error('Solar Wind processing error: %s', str(e))
            raise AuroraDataProcessingError from e
        except IndexError as e:
            logger.error('Solar Wind processing error: %s', str(e))
            raise AuroraDataProcessingError from e


        logger.info('Solar Wind - Density: %0.2f 1/cm^3, Speed: %0.2fkm/s, Temp: %dK', mean_density, mean_speed, mean_temperature)

        camera_data['AURORA_PLASMA_DENSITY'] = round(mean_density, 2)
        camera_data['AURORA_PLASMA_SPEED'] = round(mean_speed, 2)
        camera_data['AURORA_PLASMA_TEMP'] = mean_temperature


    def processSolarWindPlasmaData(self, json_data):
        """Return recent mean proton density, speed and temperature.

        Only records from the configured solar-wind source are used. Entries
        with null timestamps or plasma values are skipped, and the remaining
        readings are restricted to the last 20 minutes. Non-null timestamps
        and values are converted directly, so malformed values can raise
        conversion errors. If no valid readings remain in the time window,
        calculating the means raises StatisticsError.

        The returned tuple contains mean density, mean speed and mean
        temperature; temperature is converted to an integer.
        """
        # Only entries from the correct source
        solar_wind_plasma_source_filtered = filter(lambda x: x['source'] == self.solar_wind_mag_source, json_data)

        plasma_data_list = list()
        for entry in solar_wind_plasma_source_filtered:
            time_tag = entry['time_tag']
            proton_density = entry['proton_density']
            proton_speed = entry['proton_speed']
            proton_temperature = entry['proton_temperature']


            # skip entries with null values
            if isinstance(time_tag, type(None)):
                continue

            if isinstance(proton_density, type(None)):
                continue

            if isinstance(proton_speed, type(None)):
                continue

            if isinstance(proton_temperature, type(None)):
                continue


            data = {
                'time_tag'    : datetime.strptime(time_tag, '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc),
                'density'     : float(proton_density),
                'speed'       : float(proton_speed),
                'temperature' : int(proton_temperature),
            }

            plasma_data_list.append(data)


        now_utc_minus_20m = datetime.now(timezone.utc) - timedelta(minutes=20)
        plasma_data_20m = filter(lambda x: x['time_tag'] > now_utc_minus_20m, plasma_data_list)


        density_list = list()
        speed_list = list()
        temperature_list = list()
        for x in plasma_data_20m:
            density_list.append(x['density'])
            speed_list.append(x['speed'])
            temperature_list.append(x['temperature'])


        mean_density = statistics.mean(density_list)
        mean_speed = statistics.mean(speed_list)
        mean_temperature = int(statistics.mean(temperature_list))


        return mean_density, mean_speed, mean_temperature


    def update_hemi_power_data(self, camera_data):
        if not self.hemi_power_data:
            try:
                self.hemi_power_data = self.download_txt(self.hemi_power_url)
            except socket.gaierror as e:
                logger.error('Name resolution error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except socket.timeout as e:
                logger.error('Timeout error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectTimeout as e:
                logger.error('Connection timeout: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.ConnectionError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except urllib3.exceptions.ReadTimeoutError as e:
                logger.error('Connection error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except ssl.SSLCertVerificationError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e
            except requests.exceptions.SSLError as e:
                logger.error('Certificate error: %s', str(e))
                raise AuroraDataUpdateFailure from e


        if isinstance(self.hemi_power_data, type(None)):
            raise AuroraDataUpdateFailure('No hemispheric power data')


        try:
            n_hemi_gw, s_hemi_gw = self.processHemiPowerData(self.hemi_power_data)
        except IndexError as e:
            logger.error('Hemispheric power processing error: %s', str(e))
            raise AuroraDataProcessingError from e
        except KeyError as e:
            logger.error('Hemispheric power processing error: %s', str(e))
            raise AuroraDataProcessingError from e
        except ValueError as e:
            logger.error('Hemispheric power processing error: %s', str(e))
            raise AuroraDataProcessingError from e


        logger.info('Hemispheric Power - N: %d GW, S: %d GW', n_hemi_gw, s_hemi_gw)

        camera_data['AURORA_N_HEMI_GW'] = n_hemi_gw
        camera_data['AURORA_S_HEMI_GW'] = s_hemi_gw


    def processHemiPowerData(self, text_data):
        """Return the latest north and south hemispheric power readings.

        Comment lines and rows that do not match the expected feed format are
        skipped. The last matching row supplies the two integer values, in
        gigawatts. If no rows match, indexing the result raises IndexError.
        """
        re_power = re.compile(r'^(?P<obs_str>\S+)\s+(?P<forecast_str>\S+)\s+(?P<n_gw>\d+)\s+(?P<s_gw>\d+)$')

        power_data = list()
        for line in text_data.splitlines():
            if line.startswith('#'):
                continue

            m = re.search(re_power, line)
            if not m:
                #logger.error('Hemispheric power regex parse error')
                continue

            d = {
                ### do not need timestamps at this time
                #'obs' : datetime.strptime(m.group('obs_str'), '%Y-%m-%d_%H:%M').replace(tzinfo=timezone.utc),
                #'forecast' : datetime.strptime(m.group('forecast_str'), '%Y-%m-%d_%H:%M').replace(tzinfo=timezone.utc),
                'n_gw' : int(m.group('n_gw')),
                's_gw' : int(m.group('s_gw')),
            }

            power_data.append(d)


        # use last value
        last_n_hemi_gw = power_data[-1]['n_gw']
        last_s_hemi_gw = power_data[-1]['s_gw']

        return last_n_hemi_gw, last_s_hemi_gw


    def download_json(self, url):
        logger.warning('Downloading %s', url)

        r = requests.get(url, allow_redirects=True, verify=True, timeout=(15.0, 30.0))

        if r.status_code >= 400:
            logger.error('URL returned %d', r.status_code)
            return None

        json_data = json.loads(r.text)
        #logger.warning('Response: %s', json_data)

        return json_data


    def download_txt(self, url):
        logger.warning('Downloading %s', url)

        r = requests.get(url, allow_redirects=True, verify=True, timeout=(15.0, 30.0))

        if r.status_code >= 400:
            logger.error('URL returned %d', r.status_code)
            return None

        data = r.text
        #logger.warning('Response: %s', data)

        return data


class AuroraDataUpdateFailure(Exception):
    pass


class AuroraDataProcessingError(Exception):
    pass
