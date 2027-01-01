import threading


class ShutterBase(object):
    """Base class for mechanical shutter/cover actuator drivers."""

    STATE_UNKNOWN = 'unknown'
    STATE_OPEN = 'open'
    STATE_CLOSED = 'closed'
    STATE_MOVING = 'moving'

    def __init__(self, *args, **kwargs):
        self.config = args[0]
        self._state = self.STATE_UNKNOWN
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._worker_thread = None

    @property
    def state(self):
        return self._state

    def _start_async_move(self, target_fn):
        """Cancel any active move and run target_fn on a non-blocking daemon thread."""
        self.stop()
        self._stop_event.clear()
        self._state = self.STATE_MOVING
        t = threading.Thread(target=target_fn, daemon=True)
        self._worker_thread = t
        t.start()

    def open(self):
        raise NotImplementedError()

    def close(self):
        raise NotImplementedError()

    def stop(self):
        self._stop_event.set()
        if self._worker_thread and self._worker_thread.is_alive() and self._worker_thread is not threading.current_thread():
            self._worker_thread.join(timeout=2.0)

    def deinit(self):
        self.stop()
