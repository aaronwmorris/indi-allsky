import logging
import os
import subprocess
from pathlib import Path

from .shutterBase import ShutterBase


logger = logging.getLogger('indi_allsky')


class ShutterScript(ShutterBase):
    """External script/command shutter driver passing SHUTTER_ACTION=open|close."""

    def __init__(self, *args, **kwargs):
        super(ShutterScript, self).__init__(*args, **kwargs)
        self.script_path = str(kwargs.get('script_path') or '').strip()
        self.timeout = max(5.0, float(kwargs.get('open_seconds', 30.0)))

    def _run_script(self, action, target_state):
        script_p = Path(self.script_path)
        if not script_p.is_file() or not os.access(str(script_p), os.R_OK | os.X_OK):
            logger.error('Shutter script missing or not executable: %s', script_p)
            self._state = self.STATE_UNKNOWN
            return

        env = dict(os.environ)
        env['SHUTTER_ACTION'] = action
        try:
            subprocess.run([str(script_p), action], env=env, timeout=self.timeout, check=True)
            self._state = target_state
        except Exception as e:
            logger.error('Shutter script failed (%s): %s', action, str(e))
            self._state = self.STATE_UNKNOWN

    def open(self):
        logger.warning('Opening shutter via script: %s', self.script_path)
        self._start_async_move(lambda: self._run_script('open', self.STATE_OPEN))

    def close(self):
        logger.warning('Closing shutter via script: %s', self.script_path)
        self._start_async_move(lambda: self._run_script('close', self.STATE_CLOSED))
