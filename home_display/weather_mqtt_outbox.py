"""Локальное состояние ревизии для подготовки MQTT-снимков."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading


MAX_PAYLOAD_BYTES = 1024
MAX_REVISION = (1 << 64) - 1
MAX_STATE_BYTES = 8192
KEEP_GUARD = object()


class OutboxError(RuntimeError):
    pass


def _encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


class Outbox:
    def __init__(self, directory, binding):
        self.directory = Path(directory)
        self.path = self.directory / 'outbox.json'
        self.marker = self.directory / 'outbox.pending'
        self.binding = binding
        self.poisoned = False
        self.mutex = threading.Lock()
        self.publication_lock = threading.Lock()
        if not isinstance(binding, str) or not re.fullmatch(r'[0-9a-f]{64}', binding):
            raise OutboxError('Некорректная привязка')
        self.lock = (self.directory / 'outbox.lock').open('a+b')
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.marker.exists():
                raise OutboxError('Неоднозначная запись очереди требует восстановления')
            self.state = self._load()
        except Exception as exc:
            self.lock.close()
            if isinstance(exc, BlockingIOError):
                raise OutboxError('Очередь уже занята') from exc
            raise

    @classmethod
    def initialize(cls, directory, binding):
        directory = Path(directory)
        if not isinstance(binding, str) or not re.fullmatch(r'[0-9a-f]{64}', binding):
            raise OutboxError('Некорректная привязка')
        if not directory.is_dir():
            raise OutboxError('Каталог очереди должен быть подготовлен заранее')
        lock = (directory / 'outbox.lock').open('a+b')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = directory / 'outbox.json'
            if (directory / 'outbox.pending').exists():
                raise OutboxError('Неоднозначная запись очереди требует восстановления')
            state = {'binding': binding, 'revision': 0, 'payload': None, 'guard': None}
            document = {'state': state, 'sha256': hashlib.sha256(_encoded(state)).hexdigest()}
            with path.open('xb') as output:
                output.write(_encoded(document))
                output.flush()
                os.fsync(output.fileno())
            cls._sync_directory(directory)
        except (FileExistsError, BlockingIOError) as exc:
            raise OutboxError('Очередь уже инициализирована или занята') from exc
        finally:
            lock.close()

    @staticmethod
    def _sync_directory(directory):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _load(self):
        try:
            with self.path.open('rb') as file:
                data = file.read(MAX_STATE_BYTES + 1)
            if len(data) > MAX_STATE_BYTES:
                raise ValueError('Слишком большое состояние')
            document = json.loads(data)
            state = document['state']
            if (set(document) != {'state', 'sha256'} or set(state) != {'binding', 'revision', 'payload', 'guard'}
                    or document['sha256'] != hashlib.sha256(_encoded(state)).hexdigest()
                    or state['binding'] != self.binding or type(state['revision']) is not int
                    or not 0 <= state['revision'] <= MAX_REVISION):
                raise ValueError('Некорректное состояние')
            payload = state['payload']
            if ((state['revision'] == 0 and payload is not None)
                    or (payload is not None and (not isinstance(payload, dict)
                        or payload.get('revision') != str(state['revision'])
                        or len(_encoded(payload)) > MAX_PAYLOAD_BYTES))):
                raise ValueError('Некорректный снимок')
            guard = state['guard']
            if guard is not None and (not isinstance(guard, dict)
                    or set(guard) != {'received_at', 'current_blocked', 'today_blocked'}
                    or type(guard['received_at']) is not int or guard['received_at'] < 0
                    or type(guard['current_blocked']) is not bool or type(guard['today_blocked']) is not bool):
                raise ValueError('Некорректный маркер свежести')
            return state
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise OutboxError('Состояние очереди отсутствует или повреждено') from exc

    def prepare(self, content, *, guard=KEEP_GUARD):
        with self.mutex:
            return self._prepare(content, guard)

    def freshness_guard(self):
        with self.mutex:
            if self.poisoned or self.lock.closed:
                raise OutboxError('Очередь недоступна после ошибки')
            guard = self.state['guard']
            return dict(guard) if guard is not None else None

    def latest(self):
        with self.mutex:
            if self.poisoned or self.lock.closed:
                raise OutboxError('Очередь недоступна после ошибки')
            return _encoded(self.state['payload']) if self.state['payload'] is not None else None

    def rebind(self, binding):
        if not isinstance(binding, str) or not re.fullmatch(r'[0-9a-f]{64}', binding):
            raise OutboxError('Некорректная привязка')
        with self.publication_lock, self.mutex:
            if self.poisoned or self.lock.closed:
                raise OutboxError('Очередь недоступна после ошибки')
            if binding == self.binding:
                raise OutboxError('Привязка не изменилась')
            state = {'binding': binding, 'revision': self.state['revision'], 'payload': None, 'guard': None}
            self._store(state)
            self.binding = binding

    def _prepare(self, content, guard):
        if self.poisoned or self.lock.closed:
            raise OutboxError('Очередь недоступна после ошибки')
        if not isinstance(content, dict) or 'revision' in content:
            raise OutboxError('Некорректное содержимое снимка')
        old = self.state['payload']
        guard = self.state['guard'] if guard is KEEP_GUARD else guard
        same = old is not None and _encoded({key: value for key, value in old.items() if key != 'revision'}) == _encoded(content)
        if same and guard == self.state['guard']:
            return _encoded(old)
        revision = self.state['revision'] if same else self.state['revision'] + 1
        if revision > MAX_REVISION:
            raise OutboxError('Исчерпаны ревизии')
        payload = dict(content, revision=str(revision))
        encoded = _encoded(payload)
        if len(encoded) > MAX_PAYLOAD_BYTES:
            raise OutboxError('Снимок слишком велик')
        state = {'binding': self.binding, 'revision': revision, 'payload': json.loads(encoded),
                 'guard': json.loads(_encoded(guard))}
        self._store(state)
        return encoded

    def _store(self, state):
        document = {'state': state, 'sha256': hashlib.sha256(_encoded(state)).hexdigest()}
        temp = None
        try:
            with self.marker.open('xb') as marker:
                marker.flush()
                os.fsync(marker.fileno())
            self._sync_directory(self.directory)
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as output:
                temp = output.name
                output.write(_encoded(document))
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp, self.path)
            self._sync_directory(self.directory)
            self.marker.unlink()
            self._sync_directory(self.directory)
        except Exception:
            self.poisoned = True
            raise
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
        self.state = state

    def __enter__(self):
        return self

    def __exit__(self, *_):
        with self.mutex:
            self.lock.close()
