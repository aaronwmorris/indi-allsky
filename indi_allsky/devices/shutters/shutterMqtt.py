import logging
import ssl

from .shutterBase import ShutterBase


logger = logging.getLogger('indi_allsky')


class ShutterMqtt(ShutterBase):
    """MQTT shutter/cover driver publishing OPEN/CLOSE payloads."""

    def __init__(self, *args, **kwargs):
        super(ShutterMqtt, self).__init__(*args, **kwargs)

        device_cfg = self.config.get('DEVICE', {})
        self.host = device_cfg.get('MQTT_HOST', 'localhost')
        self.port = int(device_cfg.get('MQTT_PORT', 8883))
        self.username = device_cfg.get('MQTT_USERNAME', '')
        self.password = device_cfg.get('MQTT_PASSWORD', '')
        self.qos = int(device_cfg.get('MQTT_QOS', 0))
        self.tls = bool(device_cfg.get('MQTT_TLS', True))
        self.cert_bypass = bool(device_cfg.get('MQTT_CERT_BYPASS', True))

        self.topic = kwargs.get('mqtt_topic') or 'indi-allsky/shutter/set'
        self.open_payload = kwargs.get('mqtt_open_payload') or 'OPEN'
        self.close_payload = kwargs.get('mqtt_close_payload') or 'CLOSE'

    def _publish(self, payload, target_state):
        import paho.mqtt.publish as publish

        auth = {'username': self.username, 'password': self.password} if self.username else None
        tls_opts = None
        if self.tls:
            tls_opts = {'cert_reqs': ssl.CERT_NONE if self.cert_bypass else ssl.CERT_REQUIRED}

        try:
            publish.single(
                self.topic,
                payload=payload,
                hostname=self.host,
                port=self.port,
                qos=self.qos,
                retain=True,
                auth=auth,
                tls=tls_opts,
            )
            self._state = target_state
        except Exception as e:
            logger.error('MQTT shutter publish failed: %s', str(e))
            self._state = self.STATE_UNKNOWN

    def open(self):
        logger.warning('Opening shutter via MQTT topic %s', self.topic)
        self._start_async_move(lambda: self._publish(self.open_payload, self.STATE_OPEN))

    def close(self):
        logger.warning('Closing shutter via MQTT topic %s', self.topic)
        self._start_async_move(lambda: self._publish(self.close_payload, self.STATE_CLOSED))
