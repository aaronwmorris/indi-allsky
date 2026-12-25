# Data references
# https://www.adsbexchange.com/version-2-api-wip/
# https://github.com/adsb-related-code/dump1090-mutability/blob/master/README-json.md

from datetime import datetime
import math
import socket
import ssl
import json
import requests
import logging

from . import constants

from threading import Thread

requests.packages.urllib3.disable_warnings(requests.packages.urllib3.exceptions.InsecureRequestWarning)


logger = logging.getLogger('indi_allsky')


class AdsbAircraftHttpWorker(Thread):

    R_EARTH_m = 6378100  # Radius of earth in meters


    def __init__(
        self,
        idx,
        config,
        adsb_aircraft_q,
        position_av,
    ):
        super(AdsbAircraftHttpWorker, self).__init__()

        self.name = 'AdsbHttp-{0:d}'.format(idx)

        self.config = config
        self.adsb_aircraft_q = adsb_aircraft_q

        self.position_av = position_av


    def run(self):
        url = self.config.get('ADSB', {}).get('DUMP1090_URL')

        username = self.config.get('ADSB', {}).get('USERNAME')
        password = self.config.get('ADSB', {}).get('PASSWORD')

        cert_bypass = self.config.get('ADSB', {}).get('CERT_BYPASS', True)


        if username:
            basic_auth = requests.auth.HTTPBasicAuth(username, password)
        else:
            basic_auth = None


        if cert_bypass:
            verify = False
        else:
            verify = True


        try:
            r = requests.get(
                url,
                allow_redirects=True,
                verify=verify,
                auth=basic_auth,
                timeout=(4.0, 2.0),
            )
        except socket.gaierror as e:
            logger.error('Socket error: %s', str(e))
            self.adsb_aircraft_q.put([])
            return
        except socket.timeout as e:
            logger.error('Socket timeout: %s', str(e))
            self.adsb_aircraft_q.put([])
            return
        except requests.exceptions.ConnectTimeout as e:
            logger.error('Connect timeout: %s', str(e))
            self.adsb_aircraft_q.put([])
            return
        except requests.exceptions.ConnectionError as e:
            logger.error('Connect error: %s', str(e))
            self.adsb_aircraft_q.put([])
            return
        except requests.exceptions.ReadTimeout as e:
            logger.error('Read timeout: %s', str(e))
            self.adsb_aircraft_q.put([])
            return
        except ssl.SSLCertVerificationError as e:
            logger.error('SSL Certificate Validation failed: %s', str(e))
            self.adsb_aircraft_q.put([])
            return
        except requests.exceptions.SSLError as e:
            logger.error('SSL Error: %s', str(e))
            self.adsb_aircraft_q.put([])
            return



        if r.status_code >= 400:
            logger.error('URL returned %d', r.status_code)
            self.adsb_aircraft_q.put([])
            return


        try:
            r_data = r.json()
        except json.JSONDecodeError as e:
            logger.error('JSON decode error: %s', str(e))
            self.adsb_aircraft_q.put([])
            return


        now = datetime.now()
        if abs(now.timestamp() - r_data.get('now', 0.0)) > 60:
            logger.error('aircraft.json data is out of date')
            self.adsb_aircraft_q.put([])
            return


        aircraft_data = self.adsb_calculate(r_data)


        self.adsb_aircraft_q.put(aircraft_data)


    def adsb_calculate(self, adsb_data):
        """Build a list of aircraft that are above the observer's horizon.

        Dump1090 can report several altitude fields, so geometric altitude is
        preferred, followed by barometric altitude and then the generic
        altitude field. Records without an altitude or required coordinate
        keys are skipped. Coordinate values and numeric altitude values are
        converted directly; malformed values can raise conversion errors.
        Earth-curvature drop-off is subtracted before calculating apparent
        altitude; this avoids treating distant aircraft below the geometric
        horizon as visible. The configured minimum apparent altitude is then
        applied to keep low aircraft out of the overlay.

        Results include identifying, position, distance, elevation, altitude
        and azimuth fields, and are sorted by apparent altitude (highest first).
        """
        alt_min_deg = self.config.get('ADSB', {}).get('ALT_DEG_MIN', 20.0)


        aircraft_list = []

        for aircraft in adsb_data.get('aircraft', []):
            alt_geom = aircraft.get('alt_geom')
            alt_baro = aircraft.get('alt_baro')
            altitude = aircraft.get('altitude')

            if alt_geom:
                aircraft_altitude = alt_geom
            elif alt_baro:
                aircraft_altitude = alt_baro
            elif altitude:
                aircraft_altitude = altitude
            else:
                #logger.warning('Aircraft without altitude')
                continue


            if isinstance(aircraft_altitude, str):
                # value might be 'ground' if landed
                #logger.warning('Aircraft altitude: %s', aircraft_altitude)
                continue
            elif isinstance(aircraft_altitude, type(None)):
                continue


            try:
                aircraft_lat = float(aircraft['lat'])
                aircraft_lon = float(aircraft['lon'])
                aircraft_elevation_m = int(aircraft_altitude) * 0.3048  # convert to meters
            except KeyError as e:  # noqa: F841
                #logger.error('KeyError: %s', str(e))
                continue


            aircraft_flight = aircraft.get('flight')
            aircraft_squawk = aircraft.get('squawk')
            aircraft_hex = aircraft.get('hex')


            if aircraft_flight:
                aircraft_flight = aircraft_flight.rstrip()


            if aircraft_flight:
                aircraft_id = str(aircraft_flight)
            elif aircraft_squawk:
                aircraft_id = str(aircraft_squawk)
            elif aircraft_hex:
                aircraft_id = str(aircraft_hex)
            else:
                aircraft_id = 'Unknown'


            # "great circle" distance
            aircraft_distance_m = self.haversine(self.position_av[constants.POSITION_LONGITUDE], self.position_av[constants.POSITION_LATITUDE], aircraft_lon, aircraft_lat)

            # calculate dropoff of earths curvature
            elevation_dropoff_m = self.dropoff(aircraft_distance_m)
            #logger.info('Dropoff: %0.3fm', elevation_dropoff_m)

            # this is still only approximate since the aircraft is offset at an angle due to earths curvature
            aircraft_elevation_m_rel = aircraft_elevation_m - elevation_dropoff_m


            if aircraft_elevation_m_rel <= 0:
                # aircraft below horizon
                continue


            # calculate observer info (alt/az astronomy terms)
            aircraft_alt = math.degrees(math.atan(aircraft_elevation_m_rel / aircraft_distance_m))  # not offsetting by local elevation


            lat_dist_m = self.haversine(self.position_av[constants.POSITION_LONGITUDE], self.position_av[constants.POSITION_LATITUDE], self.position_av[constants.POSITION_LONGITUDE], aircraft_lat)
            long_dist_m = self.haversine(self.position_av[constants.POSITION_LONGITUDE], self.position_av[constants.POSITION_LATITUDE], aircraft_lon, self.position_av[constants.POSITION_LATITUDE])

            if self.position_av[constants.POSITION_LATITUDE] > aircraft_lat:
                lat_dist_m *= -1

            if self.position_av[constants.POSITION_LONGITUDE] > aircraft_lon:
                long_dist_m *= -1


            aircraft_angle = math.degrees(math.atan2(lat_dist_m, long_dist_m))


            if aircraft_angle > 90:
                aircraft_az = 450 - aircraft_angle
            else:
                aircraft_az = 90 - aircraft_angle


            if aircraft_distance_m > 250000:
                logger.warning('Aircraft more than 250km away, geographic lat/long may be wrong')


            #aircraft_distance_nmi = aircraft_distance_m * 0.0005399568
            aircraft_elevation_km = aircraft_elevation_m / 1000
            aircraft_distance_km = aircraft_distance_m / 1000

            aircraft_range_km = math.hypot(aircraft_elevation_km, aircraft_distance_km)


            if aircraft_alt < alt_min_deg:
                ### These messages become excessive when there is a good signal
                #logger.info(
                #    'Aircraft below minimum visual altitude: %s - lat %+0.3f/long %+0.3f - %0.1f alt / %0.1f az (%0.1fkm)',
                #    aircraft_id,
                #    aircraft_lat,
                #    aircraft_lon,
                #    aircraft_alt,
                #    aircraft_az,
                #    aircraft_distance_km,
                #)
                continue


            logger.info(
                'Aircraft: %s, lat %+0.3f/long %+0.3f, elevation: %0.1fkm, distance: %0.1fkm, alt: %0.1f, az: %0.1f',
                aircraft_id,
                aircraft_lat,
                aircraft_lon,
                aircraft_elevation_km,
                aircraft_distance_km,
                aircraft_alt,
                aircraft_az,
            )


            aircraft_data = {
                'id'        : aircraft_id,
                'flight'    : aircraft_flight,
                'squawk'    : aircraft_squawk,
                'hex'       : aircraft_hex,
                'latitude'  : aircraft_lat,
                'longitude' : aircraft_lon,
                'elevation' : aircraft_elevation_km,
                'elevation_m'  : aircraft_elevation_m,
                'elevation_ft' : self.m2ft(aircraft_elevation_m),
                'elevation_mi' : self.km2mi(aircraft_elevation_km),
                'distance'  : aircraft_distance_km,
                'distance_m'  : aircraft_distance_m,
                'distance_ft' : self.m2ft(aircraft_distance_m),
                'distance_mi' : self.km2mi(aircraft_distance_km),
                'range'     : aircraft_range_km,
                'range_m'   : aircraft_range_km * 1000,
                'range_ft'  : self.m2ft(aircraft_range_km * 1000),
                'range_mi'  : self.km2mi(aircraft_range_km),
                'alt'       : aircraft_alt,
                'az'        : aircraft_az,
            }


            # aliases
            aircraft_data['altitude'] = aircraft_data['elevation']
            aircraft_data['altitude_m'] = aircraft_data['elevation_m']
            aircraft_data['altitude_ft'] = aircraft_data['elevation_ft']
            aircraft_data['altitude_mi'] = aircraft_data['elevation_mi']


            aircraft_list.append(aircraft_data)


        # sort by most visible aircraft
        sorted_aircraft_list = sorted(aircraft_list, key=lambda x: x['alt'], reverse=True)


        return sorted_aircraft_list


    def m2ft(self, m):
        # meters to feet
        return m * 3.28084


    def km2mi(self, km):
        # kilometers to miles
        return km * 0.6213711922


    def haversine(self, lon1, lat1, lon2, lat2):
        """
        Calculate the great circle distance in meters between two points
        on the earth (specified in decimal degrees)
        """
        # convert decimal degrees to radians
        lon1, lat1, lon2, lat2 = map(math.radians, [lon1, lat1, lon2, lat2])

        # haversine formula
        dlon = lon2 - lon1
        dlat = lat2 - lat1
        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        c = 2 * math.asin(math.sqrt(a))
        return c * self.R_EARTH_m


    def dropoff(self, c_m):
        """Return the Earth's surface drop-off over a ground distance in metres.

        This uses the spherical-Earth sagitta calculation and the class's
        Earth-radius constant. The result estimates how far the surface falls
        below a local tangent as distance increases; adsb_calculate() uses it
        to account approximately for curvature when judging aircraft visibility.
        """
        return self.R_EARTH_m - (self.R_EARTH_m * math.cos(c_m / self.R_EARTH_m))

