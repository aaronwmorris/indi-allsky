import logging

from .shutterBase import ShutterBase


logger = logging.getLogger('indi_allsky')


class ShutterSimulator(ShutterBase):
    """Software simulator shutter driver."""

    def __init__(self, *args, **kwargs):
        super(ShutterSimulator, self).__init__(*args, **kwargs)
        logger.debug('Initializing shutter simulator')

    def open(self):
        logger.info('Shutter simulator: open')
        self._state = self.STATE_OPEN

    def close(self):
        logger.info('Shutter simulator: close')
        self._state = self.STATE_CLOSED
