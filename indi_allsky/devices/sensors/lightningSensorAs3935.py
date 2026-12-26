import time
import statistics
import logging
import threading

from .sensorBase import SensorBase
from ... import constants
from ..exceptions import SensorException
#from ..exceptions import SensorReadException
from ..exceptions import DeviceControlException


logger = logging.getLogger('indi_allsky')


class LightningSensorAs3935_SparkFun(SensorBase):

    watchdog_threshold = 2
    lightning_threshold = 1


    def __init__(self, *args, **kwargs):
        super(LightningSensorAs3935_SparkFun, self).__init__(*args, **kwargs)

        self.afemode_outdoor = self.config.get('TEMP_SENSOR', {}).get('AS3935_OUTDOOR_MODE', True)
        self.mask_disturber = self.config.get('TEMP_SENSOR', {}).get('AS3935_MASK_DISTURBER', False)
        self.noise_level = self.config.get('TEMP_SENSOR', {}).get('AS3935_NOISE_LEVEL', 2)
        self.spike_rejection = self.config.get('TEMP_SENSOR', {}).get('AS3935_SPIKE_REJECTION', 2)


        self.full_data_list = []
        # GPIO callbacks run on a separate thread from periodic sensor updates.
        self.data_lock = threading.Lock()
        self.current_data_dict = {
            'distance_list' : [],
            'energy_list' : [],
            'disturber_count' : 0,
            'noise_count' : 0,
        }

        self.full_disturber_count = 0
        self.full_noise_count = 0


    def update(self):
        # Atomically snapshot the completed interval and start a new one. The
        # callback can continue collecting into the new dictionary while the
        # rolling statistics are calculated from the detached snapshot.
        with self.data_lock:
            current_data = self.current_data_dict
            self.full_data_list.append(current_data)
            self.full_data_list = self.full_data_list[-20:]
            self.current_data_dict = {
                'distance_list' : [],
                'energy_list' : [],
                'disturber_count' : 0,
                'noise_count' : 0,
            }
            full_data_list = list(self.full_data_list)

        logger.info('[%s] AS3935 - strikes: %d, disturbers: %d, noise: %d', self.name, len(current_data['distance_list']), current_data['disturber_count'], current_data['noise_count'])

        distance_list = []
        disturber_count = 0
        noise_count = 0
        for data in full_data_list:
            distance_list += data['distance_list']
            disturber_count += data['disturber_count']
            noise_count += data['noise_count']

        # The AS3935 reports 63 when the storm is out of range, and 0 is not a distance.
        # Both still count as strikes, but are left out of the distance statistics.
        valid_distance_list = [distance for distance in distance_list if 0 < distance < 63]

        if valid_distance_list:
            distance_min = min(valid_distance_list)
            distance_max = max(valid_distance_list)
            distance_avg = statistics.mean(valid_distance_list)
        else:
            distance_min = 0
            distance_max = 0
            distance_avg = 0.0

        if self.config.get('TEMP_DISPLAY') == 'f':
            # If using Fahrenheit, return distances in miles.
            distance_min = self.km2mi(distance_min)
            distance_max = self.km2mi(distance_max)
            distance_avg = self.km2mi(distance_avg)

        return {
            'data' : (
                len(distance_list),
                distance_min,
                distance_max,
                distance_avg,
                disturber_count,
                noise_count,
            ),
        }

    def detection_callback(self, channel):
        interrupt_value = self.as3935.read_interrupt_register()

        if interrupt_value == self.as3935.LIGHTNING:
            distance_km = int(self.as3935.distance_to_storm)
            energy = int(self.as3935.lightning_energy)  # energy is meaningless

            logger.info('AS3935 [%s] - Lightning detected - %dkm @ energy %d', self.name, distance_km, energy)

            with self.data_lock:
                self.current_data_dict['distance_list'].append(distance_km)
                self.current_data_dict['energy_list'].append(energy)
        elif interrupt_value == self.as3935.DISTURBER:
            with self.data_lock:
                self.full_disturber_count += 1
                self.current_data_dict['disturber_count'] += 1
        elif interrupt_value == self.as3935.NOISE:
            with self.data_lock:
                self.full_noise_count += 1
                self.current_data_dict['noise_count'] += 1


    def deinit(self):
        super(LightningSensorAs3935_SparkFun, self).deinit()

        import RPi.GPIO as GPIO

        GPIO.cleanup(self._interrupt_gpio)


class LightningSensorAs3935_SparkFun_I2C(LightningSensorAs3935_SparkFun):

    METADATA = {
        'name' : 'AS3935 (i2c)',
        'description' : 'AS3935 i2c Lightning Sensor',
        'count' : 6,
        'labels' : (
            'Strike Count',
            'Minimum Distance',
            'Maximum Distance',
            'Average Distance',
            'Disturber Count',
            'Noise Count',
        ),
        'types' : (
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
        ),
    }


    def __init__(self, *args, **kwargs):
        super(LightningSensorAs3935_SparkFun_I2C, self).__init__(*args, **kwargs)

        i2c_address_str = kwargs['i2c_address']
        # pin1 not used for i2c
        pin_2_name = kwargs['pin_2_name']


        if not pin_2_name:
            raise SensorException('Pin 2 (Interrupt) not defined')


        import board
        #import busio
        import sparkfun_qwiicas3935
        #import signal
        import RPi.GPIO as GPIO

        pin2 = getattr(board, pin_2_name)  # interrupt

        i2c_address = int(i2c_address_str, 16)  # string in config

        logger.warning('Initializing [%s] AS3935 I2C lightning sensor @ %s', self.name, hex(i2c_address))

        try:
            i2c = board.I2C()
            #i2c = busio.I2C(board.SCL, board.SDA, frequency=100000)
            #i2c = busio.I2C(board.D1, board.D0, frequency=100000)  # Raspberry Pi i2c bus 0 (pins 28/27)
            self.as3935 = sparkfun_qwiicas3935.Sparkfun_QwiicAS3935_I2C(i2c, address=i2c_address)
        except Exception as e:
            logger.error('Device init exception: %s', str(e))
            raise DeviceControlException from e


        time.sleep(1)  # allow things to settle


        if not self.as3935.connected:
            raise SensorException('AS3935 is not connected, check wiring')


        self.as3935.reset()
        time.sleep(3.0)

        while not self.as3935.calibrate():
            logger.error('[%s] AS3935 calibration failed', self.name)
            time.sleep(3.0)
            logger.warning('[%s] AS3935 attempting calibration again', self.name)


        if self.afemode_outdoor:
            self.as3935.indoor_outdoor = self.as3935.OUTDOOR
        else:
            self.as3935.indoor_outdoor = self.as3935.INDOOR

        self.as3935.mask_disturber = self.mask_disturber
        self.as3935.noise_level = self.noise_level
        self.as3935.watchdog_threshold = self.watchdog_threshold
        self.as3935.spike_rejection = self.spike_rejection
        self.as3935.lightning_threshold = self.lightning_threshold


        #GPIO.setmode(GPIO.BOARD)
        GPIO.setmode(GPIO.BCM)

        # rpi.gpio does not use board pins, but we can get the pin number using id
        self._interrupt_gpio = pin2.id
        GPIO.setup(self._interrupt_gpio, GPIO.IN, pull_up_down=GPIO.PUD_UP)

        GPIO.add_event_detect(
            pin2.id,
            GPIO.RISING,
            callback=self.detection_callback,
            bouncetime=50,
        )

        #signal.signal(signal.SIGINT, signal_handler)
        #signal.pause()


class LightningSensorAs3935_SparkFun_SPI(LightningSensorAs3935_SparkFun):

    METADATA = {
        'name' : 'AS3935 (SPI)',
        'description' : 'AS3935 SPI Lightning Sensor',
        'count' : 6,
        'labels' : (
            'Strike Count',
            'Minimum Distance',
            'Maximum Distance',
            'Average Distance',
            'Disturber Count',
            'Noise Count',
        ),
        'types' : (
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
        ),
    }


    def __init__(self, *args, **kwargs):
        super(LightningSensorAs3935_SparkFun_SPI, self).__init__(*args, **kwargs)

        pin_1_name = kwargs['pin_1_name']
        pin_2_name = kwargs['pin_2_name']


        if not pin_2_name:
            raise SensorException('Pin 2 (Interrupt) not defined')


        import board
        #import busio
        import digitalio
        import sparkfun_qwiicas3935
        #import signal
        import RPi.GPIO as GPIO

        pin1 = getattr(board, pin_1_name)
        pin2 = getattr(board, pin_2_name)  # interrupt
        cs = digitalio.DigitalInOut(pin1)
        cs.direction = digitalio.Direction.OUTPUT

        logger.warning('Initializing [%s] AS3935 SPI lightning sensor', self.name)

        try:
            spi = board.SPI()
            #spi = busio.SPI(board.SCLK, board.MOSI, board.MISO)
            self.as3935 = sparkfun_qwiicas3935.Sparkfun_QwiicAS3935_SPI(spi, cs)
        except Exception as e:
            logger.error('Device init exception: %s', str(e))
            raise DeviceControlException from e


        time.sleep(1)  # allow things to settle


        if not self.as3935.connected:
            raise SensorException('AS3935 is not connected, check wiring')


        self.as3935.reset()
        time.sleep(3.0)

        while not self.as3935.calibrate():
            logger.error('[%s] AS3935 calibration failed', self.name)
            time.sleep(3.0)
            logger.warning('[%s] AS3935 attempting calibration again', self.name)


        if self.afemode_outdoor:
            self.as3935.indoor_outdoor = self.as3935.OUTDOOR
        else:
            self.as3935.indoor_outdoor = self.as3935.INDOOR

        self.as3935.mask_disturber = self.mask_disturber
        self.as3935.noise_level = self.noise_level
        self.as3935.watchdog_threshold = self.watchdog_threshold
        self.as3935.spike_rejection = self.spike_rejection
        self.as3935.lightning_threshold = self.lightning_threshold


        #GPIO.setmode(GPIO.BOARD)
        GPIO.setmode(GPIO.BCM)

        # rpi.gpio does not use board pins, but we can get the pin number using id
        self._interrupt_gpio = pin2.id
        GPIO.setup(self._interrupt_gpio, GPIO.IN, pull_up_down=GPIO.PUD_UP)

        GPIO.add_event_detect(
            pin2.id,
            GPIO.RISING,
            callback=self.detection_callback,
            bouncetime=50,
        )

        #signal.signal(signal.SIGINT, signal_handler)
        #signal.pause()
