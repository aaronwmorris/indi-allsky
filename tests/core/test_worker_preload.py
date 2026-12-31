import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[2]


# The application modules are replaced by empty ones, only the forkserver behaviour is tested
SCRIPT = textwrap.dedent('''
    import multiprocessing
    import signal
    import sys
    import time
    import types


    class Worker(multiprocessing.Process):
        def __init__(self, q):
            super().__init__()
            self.q = q

        def run(self):
            signal.signal(signal.SIGTERM, lambda signum, frame: None)
            print('ready', flush=True)
            self.q.get(timeout=20)
            print('worker stopped', flush=True)


    if __name__ == '__main__':
        multiprocessing.set_start_method('forkserver')
        multiprocessing.set_forkserver_preload(['preload_under_test'])

        shutdown = []
        signal.signal(signal.SIGTERM, lambda signum, frame: shutdown.append(True))

        q = multiprocessing.Queue()
        worker = Worker(q)
        worker.start()

        while not shutdown:
            time.sleep(0.05)

        time.sleep(0.5)
        print('alive', worker.is_alive(), flush=True)
        q.put('stop')
        worker.join()
''')


PRELOAD = textwrap.dedent('''
    import importlib
    import runpy

    # Skip loading all of indi_allskys modules
    import_module = importlib.import_module
    importlib.import_module = lambda name, *args: (
        None if name.startswith('indi_allsky.') else import_module(name, *args)
    )
    runpy.run_path({0!r})
''')


@pytest.mark.skipif(not hasattr(os, 'killpg'), reason='requires process groups')
def test_workers_survive_sigterm_to_the_process_group(tmp_path):
    preload = REPO.joinpath('indi_allsky', 'worker_preload.py')
    tmp_path.joinpath('preload_under_test.py').write_text(PRELOAD.format(str(preload)))
    script = tmp_path.joinpath('main.py')
    script.write_text(SCRIPT)

    process = subprocess.Popen(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        env=dict(os.environ, PYTHONPATH=str(tmp_path)),
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )

    try:
        assert process.stdout.readline().strip() == 'ready'
        os.killpg(process.pid, signal.SIGTERM)
        stdout, _ = process.communicate(timeout=20)
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    assert stdout.split('\n')[:2] == ['alive True', 'worker stopped']
    assert process.returncode == 0
