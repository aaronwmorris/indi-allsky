import math
import time
import logging

from .sensorBase import SensorBase
from ... import constants
from ..exceptions import SensorReadException
from ..exceptions import DeviceControlException


logger = logging.getLogger('indi_allsky')


class LightSensorTsl2561(SensorBase):

    def __init__(self, *args, **kwargs):
        super(LightSensorTsl2561, self).__init__(*args, **kwargs)
        self._clipped = False


    def update(self):
        astro_darkness = self.astro_av[constants.ASTRO_SUN_ALT] <= -18.0
        if self.astro_darkness != astro_darkness:
            self.astro_darkness = astro_darkness
            self.update_sensor_settings()


        #gain = self.tsl2561.gain
        #integration = self.tsl2561.integration_time
        #logger.info('[%s] TSL2561 settings - Gain: %d, Integration: %d', gain, integration)


        if self.disable_day:
            data = {
                'sample_disabled': True,
                'data' : (0.0, 0.0, 0.0, 0.0, 0.0),
            }

            return data


        try:
            raw_lux = self.tsl2561.lux  # can be None on clipping or low counts
        except (RuntimeError, OSError) as e:
            raise SensorReadException(str(e)) from e
        except TypeError:
            raw_lux = None

        try:
            broadband = int(self.tsl2561.broadband) if self.tsl2561.broadband is not None else float('nan')
            infrared = int(self.tsl2561.infrared) if self.tsl2561.infrared is not None else float('nan')
        except (RuntimeError, OSError) as e:
            raise SensorReadException(str(e)) from e
        except Exception:
            broadband = float('nan')
            infrared = float('nan')

        if raw_lux is None:
            if not self._clipped:
                logger.warning('[%s] TSL2561 sensor clipped or out of range (lux is None)', self.name)
                self._clipped = True
            lux = float('nan')
        else:
            if self._clipped:
                logger.info('[%s] TSL2561 sensor returned to valid range (lux: %0.4f)', self.name, float(raw_lux))
                self._clipped = False
            lux = float(raw_lux)


        if math.isnan(lux):
            logger.debug('[%s] TSL2561 - lux: out of range, broadband: %s, ir: %s', self.name, broadband, infrared)
        else:
            logger.info('[%s] TSL2561 - lux: %0.4f, broadband: %s, ir: %s', self.name, lux, broadband, infrared)


        if self.astro_darkness and not math.isnan(lux) and lux > 0:
            try:
                sqm_mag, raw_mag = self.lux2mag(lux)
            except ValueError as e:
                logger.error('SQM calculation error - ValueError: %s', str(e))
                sqm_mag = 0.0
                raw_mag = 0.0
        else:
            # disabled outside astronomical darkness or when lux is invalid
            sqm_mag = float('nan') if math.isnan(lux) else 0.0
            raw_mag = float('nan') if math.isnan(lux) else 0.0


        data = {
            'sqm_mag' : sqm_mag,
            'data' : (
                lux,
                broadband,
                infrared,
                sqm_mag,
                raw_mag,
            ),
        }

        return data


    def update_sensor_settings(self):
        if self.astro_darkness:
            logger.info('[%s] Switching TSL2561 to night mode - Gain: %d, Integration: %d', self.name, self.gain_night, self.integration_night)
            self.tsl2561.gain = self.gain_night
            self.tsl2561.integration_time = self.integration_night
        else:
            logger.info('[%s] Switching TSL2561 to day mode - Gain: %d, Integration: %d', self.name, self.gain_day, self.integration_day)
            self.tsl2561.gain = self.gain_day
            self.tsl2561.integration_time = self.integration_day

        time.sleep(1.0)


class LightSensorTsl2561_I2C(LightSensorTsl2561):

    METADATA = {
        'name' : 'TSL2561 (i2c)',
        'description' : 'TSL2561 i2c Light Sensor',
        'count' : 5,
        'labels' : (
            'Lux',
            'Broadband',
            'Infrared',
            'SQM',
            'Raw Magnitude',
        ),
        'types' : (
            constants.SENSOR_LIGHT_LUX,
            constants.SENSOR_LIGHT_MISC,
            constants.SENSOR_LIGHT_MISC,
            constants.SENSOR_LIGHT_MISC,
            constants.SENSOR_LIGHT_MISC,
        ),
    }


    def __init__(self, *args, **kwargs):
        super(LightSensorTsl2561_I2C, self).__init__(*args, **kwargs)

        i2c_address_str = kwargs['i2c_address']

        import board
        #import busio
        import adafruit_tsl2561

        i2c_address = int(i2c_address_str, 16)  # string in config

        logger.warning('Initializing [%s] TSL2561 I2C light sensor device @ %s', self.name, hex(i2c_address))

        try:
            i2c = board.I2C()
            #i2c = busio.I2C(board.SCL, board.SDA, frequency=100000)
            #i2c = busio.I2C(board.D1, board.D0, frequency=100000)  # Raspberry Pi i2c bus 0 (pins 28/27)
            self.tsl2561 = adafruit_tsl2561.TSL2561(i2c, address=i2c_address)
        except Exception as e:
            logger.error('Device init exception: %s', str(e))
            raise DeviceControlException from e


        self.gain_night = int(self.config.get('TEMP_SENSOR', {}).get('TSL2561_GAIN_NIGHT', 1))
        self.gain_day = int(self.config.get('TEMP_SENSOR', {}).get('TSL2561_GAIN_DAY', 0))
        self.integration_night = int(self.config.get('TEMP_SENSOR', {}).get('TSL2561_INT_NIGHT', 1))
        self.integration_day = int(self.config.get('TEMP_SENSOR', {}).get('TSL2561_INT_DAY', 1))
        self.disable_day = bool(self.config.get('TEMP_SENSOR', {}).get('TSL2561_DISABLE_DAY', False))

        if self.disable_day:
            logger.warning('TSL2561 daytime operation disabled')


        # Enable the light sensor
        self.tsl2561.enabled = True

        ### Set gain 0=1x, 1=16x
        #self.tsl2561.gain = 0

        ### Set integration time (0=13.7ms, 1=101ms, 2=402ms, or 3=manual)
        #self.tsl2561.integration_time = 1

        time.sleep(1)

