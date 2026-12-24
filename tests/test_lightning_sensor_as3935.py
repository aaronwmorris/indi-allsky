import threading
import unittest

from indi_allsky.devices.sensors.lightningSensorAs3935 import (
    LightningSensorAs3935_SparkFun,
)


class TestLightningSensorAs3935Update(unittest.TestCase):

    def setUp(self):
        # Bypass hardware initialization; update() only needs these attributes.
        self.sensor = LightningSensorAs3935_SparkFun.__new__(
            LightningSensorAs3935_SparkFun
        )
        self.sensor.name = 'AS3935 test'
        self.sensor.config = {'TEMP_DISPLAY': 'c'}
        self.sensor.full_data_list = []
        self.sensor.data_lock = threading.Lock()
        self.sensor.current_data_dict = {
            'distance_list': [],
            'energy_list': [],
            'disturber_count': 0,
            'noise_count': 0,
        }

    def test_calculates_distance_statistics(self):
        self.sensor.current_data_dict['distance_list'] = [8, 12, 20]

        result = self.sensor.update()

        self.assertEqual(result['data'], (3, 8, 20, 40 / 3, 0, 0))

    def test_zero_distance_counts_as_strike_but_not_distance(self):
        self.sensor.current_data_dict['distance_list'] = [0, 8, 12]

        result = self.sensor.update()

        self.assertEqual(result['data'], (3, 8, 12, 10, 0, 0))

    def test_out_of_range_counts_as_strike_but_not_distance(self):
        self.sensor.current_data_dict['distance_list'] = [8, 12, 63]

        result = self.sensor.update()

        self.assertEqual(result['data'], (3, 8, 12, 10, 0, 0))

    def test_no_valid_distance_returns_zero_statistics(self):
        self.sensor.current_data_dict['distance_list'] = [0, 63]

        result = self.sensor.update()

        self.assertEqual(result['data'], (2, 0, 0, 0.0, 0, 0))

    def test_fahrenheit_display_converts_kilometres_to_miles(self):
        self.sensor.config['TEMP_DISPLAY'] = 'f'
        self.sensor.current_data_dict['distance_list'] = [10, 20]

        result = self.sensor.update()

        self.assertEqual(result['data'][0], 2)
        self.assertAlmostEqual(result['data'][1], 10 * 0.6213711922)
        self.assertAlmostEqual(result['data'][2], 20 * 0.6213711922)
        self.assertAlmostEqual(result['data'][3], 15 * 0.6213711922)

    def test_current_interval_is_included_and_then_reset(self):
        self.sensor.current_data_dict['distance_list'] = [15]
        self.sensor.current_data_dict['disturber_count'] = 2
        self.sensor.current_data_dict['noise_count'] = 3

        first_result = self.sensor.update()

        self.assertEqual(first_result['data'], (1, 15, 15, 15, 2, 3))
        self.assertEqual(self.sensor.current_data_dict['distance_list'], [])
        self.assertEqual(self.sensor.current_data_dict['disturber_count'], 0)
        self.assertEqual(self.sensor.current_data_dict['noise_count'], 0)

    def test_retains_only_twenty_collection_intervals(self):
        self.sensor.full_data_list = [
            {
                'distance_list': [distance],
                'energy_list': [],
                'disturber_count': 1,
                'noise_count': 1,
            }
            for distance in range(1, 21)
        ]
        self.sensor.current_data_dict['distance_list'] = [21]

        result = self.sensor.update()

        self.assertEqual(result['data'], (20, 2, 21, 11.5, 19, 19))
        self.assertEqual(len(self.sensor.full_data_list), 20)


    def test_fahrenheit_display_with_no_valid_distances_returns_zero(self):
        self.sensor.config['TEMP_DISPLAY'] = 'f'
        self.sensor.current_data_dict['distance_list'] = [0, 63]

        result = self.sensor.update()

        self.assertEqual(result['data'], (2, 0, 0, 0.0, 0, 0))

    def test_callback_waiting_for_update_is_recorded_in_new_interval(self):
        update_has_lock = threading.Event()
        allow_update_to_finish = threading.Event()
        callback_read_register = threading.Event()
        underlying_lock = threading.Lock()

        class PausingLock:
            def __enter__(lock_self):
                underlying_lock.acquire()
                if not update_has_lock.is_set():
                    update_has_lock.set()
                    if not allow_update_to_finish.wait(timeout=2):
                        underlying_lock.release()
                        raise TimeoutError('Timed out waiting to finish update')
                return lock_self

            def __exit__(lock_self, exc_type, exc_value, traceback):
                underlying_lock.release()

        class FakeAs3935:
            LIGHTNING = 1
            DISTURBER = 2
            NOISE = 3
            distance_to_storm = 25
            lightning_energy = 100

            @staticmethod
            def read_interrupt_register():
                callback_read_register.set()
                return FakeAs3935.LIGHTNING

        self.sensor.data_lock = PausingLock()
        self.sensor.as3935 = FakeAs3935()
        update_result = {}
        update_errors = []
        callback_errors = []

        def run_update():
            try:
                update_result['value'] = self.sensor.update()
            except Exception as error:
                update_errors.append(error)

        def run_callback():
            try:
                self.sensor.detection_callback(None)
            except Exception as error:
                callback_errors.append(error)

        update_thread = threading.Thread(target=run_update)
        callback_thread = threading.Thread(target=run_callback)
        update_thread.start()
        self.assertTrue(update_has_lock.wait(timeout=2))
        callback_thread.start()
        self.assertTrue(callback_read_register.wait(timeout=2))

        # The callback has read the interrupt but must wait for update() to
        # rotate the interval before it can append the new strike.
        allow_update_to_finish.set()
        update_thread.join(timeout=2)
        callback_thread.join(timeout=2)

        self.assertFalse(update_thread.is_alive())
        self.assertFalse(callback_thread.is_alive())
        self.assertEqual(update_errors, [])
        self.assertEqual(callback_errors, [])
        self.assertEqual(update_result['value']['data'], (0, 0, 0, 0.0, 0, 0))
        self.assertEqual(self.sensor.full_data_list[0]['distance_list'], [])
        self.assertEqual(self.sensor.current_data_dict['distance_list'], [25])

    def test_new_interval_is_detached_from_rolling_history(self):
        self.sensor.current_data_dict['distance_list'] = [15]

        self.sensor.update()
        self.sensor.current_data_dict['distance_list'].append(25)

        self.assertEqual(self.sensor.full_data_list[0]['distance_list'], [15])
        self.assertEqual(self.sensor.current_data_dict['distance_list'], [25])


if __name__ == '__main__':
    unittest.main()
