### Imported once by the multiprocessing forkserver, before any worker is started
###
### Without this, every worker imports its own private copy of the application (flask,
### sqlalchemy, opencv, etc), which is more than 100MB per process.  When the modules are
### already imported in the forkserver, the workers are forked with the memory shared.
###
### Only imports belong here.  Do not open database connections or start threads, they
### do not survive a fork.

import gc
import importlib
import logging
import signal

from sqlalchemy.orm import configure_mappers


logger = logging.getLogger('indi_allsky')


# systemd sends SIGTERM to every process of the service.  If the forkserver exits before the
# workers, the main process sees all workers as dead and never asks them to stop.  The
# forkserver exits by itself after the main process.  Workers install their own handlers.
signal.signal(signal.SIGTERM, signal.SIG_IGN)


for module in ('capture', 'image', 'video', 'sensor', 'uploader'):
    try:
        importlib.import_module('indi_allsky.{0:s}'.format(module))
    except Exception as e:  # noqa: B902
        # not fatal, the worker will import the module itself and properly report the error
        logger.error('Unable to preload %s: %s', module, str(e))


# Otherwise this is done by the first query of every worker (6MB per process)
configure_mappers()


# The garbage collector writes to every object it checks, which causes the shared memory to
# be copied to each worker.  Frozen objects are ignored by the garbage collector.
gc.collect()
gc.freeze()
