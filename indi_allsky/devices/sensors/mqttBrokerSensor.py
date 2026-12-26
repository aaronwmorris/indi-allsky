#import time
#import random
import logging
import threading
import time

from .sensorBase import SensorBase
from ... import constants
#from ..exceptions import SensorReadException


logger = logging.getLogger('indi_allsky')


class MqttBrokerSensor(SensorBase):

    METADATA = {
        'name' : 'MQTT Broker',
        'description' : 'MQTT Broker Sensor',
        'count' : 10,
        'labels' : (
            'Topic 1',
            'Topic 2',
            'Topic 3',
            'Topic 4',
            'Topic 5',
            'Topic 6',
            'Topic 7',
            'Topic 8',
            'Topic 9',
            'Topic 10',
        ),
        'types' : (
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
            constants.SENSOR_MISC,
        ),
    }


    @classmethod
    def get_labels(cls, pin_1_name):
        """Derive per-slot labels from the configured topic list.

        Used by capture.py:update_sensor_slot_labels() so chart and overlay
        titles read the actual topic name instead of the static "Topic N"
        placeholders in METADATA['labels'].

        Pure function over config; safe to call from any process.
        Always returns METADATA['count'] entries, padding with "Topic N"
        for unfilled slots.
        """
        topics = (pin_1_name or '').split(',')
        labels = []
        for t in topics[:cls.METADATA['count']]:
            parts = t.strip().rstrip('/').split('/')
            # ESPHome / Home Assistant convention: <prefix>/sensor/<name>/state
            if len(parts) >= 2 and parts[-1] == 'state':
                slug = parts[-2]
            else:
                slug = parts[-1] if parts else ''
            slug = slug.replace('_', ' ').replace('-', ' ').strip()
            labels.append('{0}'.format(slug) if slug else 'Topic {0}'.format(len(labels) + 1))
        while len(labels) < cls.METADATA['count']:
            labels.append('Topic {0}'.format(len(labels) + 1))
        return tuple(labels)


    def __init__(self, *args, **kwargs):
        super(MqttBrokerSensor, self).__init__(*args, **kwargs)

        topics_str = kwargs['pin_1_name']
        topics = topics_str.split(',')
        self.topic_list = list(topics[:10])

        import ssl
        import paho.mqtt.client as mqtt

        logger.warning('Initializing [%s] MQTT Broker Sensor', self.name)

        self.data = {
            'data' : [0.0] * 10,
            'observed' : [0.0] * 10,
        }


        transport = self.config.get('TEMP_SENSOR', {}).get('MQTT_TRANSPORT', 'tcp')
        protocol_str = self.config.get('TEMP_SENSOR', {}).get('MQTT_PROTOCOL', 'MQTTv5')
        host = self.config.get('TEMP_SENSOR', {}).get('MQTT_HOST', 'localhost')
        port = self.config.get('TEMP_SENSOR', {}).get('MQTT_PORT', 8883)
        username = self.config.get('TEMP_SENSOR', {}).get('MQTT_USERNAME', 'indi-allsky')
        password = self.config.get('TEMP_SENSOR', {}).get('MQTT_PASSWORD', '')
        tls = self.config.get('TEMP_SENSOR', {}).get('MQTT_TLS', True)
        cert_bypass = self.config.get('TEMP_SENSOR', {}).get('MQTT_CERT_BYPASS', True)


        try:
            protocol = getattr(mqtt, protocol_str)
        except AttributeError:
            logger.error('Unknown MQTT Protocol: %s', protocol_str)
            raise


        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            protocol=protocol,
            transport=transport,
        )


        self.client = client
        self.sample_lock = threading.Lock()
        client.on_connect = self.on_connect
        client.on_disconnect = self.on_disconnect
        client.on_message = self.on_message
        client.on_subscribe = self.on_subscribe
        #client.on_unsubscribe = self.on_unsubscribe

        client.user_data_set(self.data)


        if username:
            client.username_pw_set(username=username, password=password)


        if tls:
            mq_tls = {
                'ca_certs'    : '/etc/ssl/certs/ca-certificates.crt',
                'cert_reqs'   : ssl.CERT_REQUIRED,
            }

            if cert_bypass:
                mq_tls['cert_reqs'] = ssl.CERT_NONE

            client.tls_set(**mq_tls)


        try:
            client.connect(host, port=port)
        except ConnectionRefusedError as e:
            # log the error, client will continue to try to connect
            logger.error('ConnectionRefusedError: %s', str(e))


        client.loop_start()


    def update(self):
        with self.sample_lock:
            return {key: tuple(values) for key, values in self.data.items()}


    def deinit(self):
        self.client.disconnect()
        self.client.loop_stop()


    def on_subscribe(self, client, userdata, mid, reason_code_list, properties):
        # only report a single channel
        if reason_code_list[0].is_failure:
            logger.error('Broker rejected your subscription: %s', reason_code_list[0])
        else:
            logger.info('Broker granted the following QoS: %d', reason_code_list[0].value)


    def on_unsubscribe(self, client, userdata, mid, reason_code_list, properties):
        # Be careful, the reason_code_list is only present in MQTTv5.
        # In MQTTv3 it will always be empty
        if len(reason_code_list) == 0 or not reason_code_list[0].is_failure:
            logger.info('unsubscribe succeeded')
        else:
            logger.error('Broker replied with failure: %s', reason_code_list[0])

        client.disconnect()


    def on_message(self, client, userdata, message):
        try:
            val = float(message.payload.decode())
        except ValueError as e:
            logger.error('MQTT data ValueError: %s', str(e))
            return

        try:
            idx = self.topic_list.index(message.topic)
        except ValueError:
            logger.error('MQTT unknown topic: %s', message.topic)
            return

        logger.info('MQTT Sensor received: %0.3f (%s)', val, message.topic)
        with self.sample_lock:
            userdata['data'][idx] = val
            userdata['observed'][idx] = time.monotonic()


    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            logger.error('Failed to connect: %s', reason_code)
        else:
            # we should always subscribe from on_connect callback to be sure
            # our subscription is persisted across reconnections.
            for topic in self.topic_list:
                logger.info('Subscribing to topic %s', topic)
                client.subscribe(topic)


    def on_disconnect(self, client, userdata, flags, reason_code, properties):
        logger.error('MQTT disconnected: %s', reason_code)
