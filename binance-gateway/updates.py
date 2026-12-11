"""合并本机订阅者需要读取的快照变更。"""

import threading
from uuid import uuid4


CHANNELS = ('account', 'market', 'orders', 'trades', 'settings')
WAIT_SECONDS = 18


class Updates:
    def __init__(self, stop):
        self.stop = stop
        self.ready = threading.Condition()
        self.session = uuid4().hex
        self.revision = 0
        self.versions = dict.fromkeys(CHANNELS, 0)

    def publish(self, *channels):
        with self.ready:
            self.revision += 1
            for channel in channels:
                self.versions[channel] = self.revision
            self.ready.notify_all()

    def wake(self):
        with self.ready:
            self.ready.notify_all()

    def read(self, cursor, timeout=WAIT_SECONDS):
        session, _, sequence = cursor.partition('.')
        with self.ready:
            after = -1
            if session == self.session and sequence.isascii() and sequence.isdecimal() and len(sequence) <= 16:
                after = int(sequence)
                if after > self.revision:
                    after = -1
            self.ready.wait_for(lambda: self.stop.is_set() or after != self.revision, timeout=timeout)
            return {'cursor': f'{self.session}.{self.revision}',
                    'changed': [name for name, version in self.versions.items() if version > after]}
