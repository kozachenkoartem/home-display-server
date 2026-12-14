"""Отдельный процесс публикации локального погодного состояния."""

import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import threading
import time

from .clock_trust import system_clock_synchronized
from .weather_binding import binding_matches, publication_lease
from .weather_mqtt_outbox import Outbox
from .weather_mqtt_publisher import BoundPublisher, SnapshotPublisher
from .weather_mqtt_snapshot import IDENTIFIER
from .weather_mqtt_transport import MqttTransport


LOCAL_HOST = '127.0.0.1'
STATUS_PATH = '/api/weather'
STATUS_TIMEOUT_SECONDS = 5
PUBLISH_TIMEOUT_SECONDS = 10
POLL_INTERVAL_SECONDS = 30
RETAINED_REFRESH_SECONDS = 300
MAX_STATUS_BYTES = 2 * 1024 * 1024
MAX_CONFIG_BYTES = 16384
MAX_PASSWORD_BYTES = 4096
CONFIG_FIELDS = frozenset(('weather_directory', 'outbox_directory', 'binding_generation', 'location_fingerprint', 'location_id',
                           'publisher_id', 'source', 'topic', 'client_id', 'broker_port', 'status_port',
                           'username', 'password_file'))
BINDING_FIELDS = ('weather_directory', 'outbox_directory', 'binding_generation', 'location_fingerprint', 'location_id',
                  'publisher_id', 'source', 'topic', 'client_id', 'broker_port', 'status_port')
REBIND_IDENTITY_FIELDS = ('weather_directory', 'outbox_directory', 'location_fingerprint', 'location_id', 'publisher_id',
                          'topic', 'client_id', 'broker_port')


def validate_config(data):
    if not isinstance(data, dict) or set(data) != CONFIG_FIELDS:
        raise ValueError('Некорректные поля конфигурации')
    for key in ('weather_directory', 'outbox_directory', 'password_file'):
        value = data[key]
        if not isinstance(value, str) or not Path(value).is_absolute() or value == '/':
            raise ValueError('Некорректный путь конфигурации')
    if Path(data['weather_directory']) == Path(data['outbox_directory']):
        raise ValueError('Каталоги данных должны различаться')
    if not isinstance(data['binding_generation'], str) or not re.fullmatch(r'[0-9a-f]{32}', data['binding_generation']):
        raise ValueError('Некорректная привязка')
    if not isinstance(data['location_fingerprint'], str) or not re.fullmatch(r'[0-9a-f]{64}', data['location_fingerprint']):
        raise ValueError('Некорректная точка')
    for key in ('location_id', 'publisher_id', 'source'):
        if not isinstance(data[key], str) or not IDENTIFIER.fullmatch(data[key]):
            raise ValueError('Некорректная идентичность')
    if not isinstance(data['username'], str) or not data['username'] or len(data['username']) > 128:
        raise ValueError('Некорректная учётная запись')
    if type(data['status_port']) is not int or not 1 <= data['status_port'] <= 65535:
        raise ValueError('Некорректный порт состояния')
    MqttTransport(LOCAL_HOST, data['broker_port'], data['topic'], client_id=data['client_id'])
    return dict(data)


def binding_fingerprint(config):
    data = {field: config[field] for field in BINDING_FIELDS}
    encoded = json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def read_status(port):
    connection = http.client.HTTPConnection(LOCAL_HOST, port, timeout=STATUS_TIMEOUT_SECONDS)
    try:
        connection.request('GET', STATUS_PATH, headers={'Cache-Control': 'no-store'})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError('Сервис погоды недоступен')
        payload = response.read(MAX_STATUS_BYTES + 1)
        if len(payload) > MAX_STATUS_BYTES:
            raise RuntimeError('Ответ сервиса погоды слишком велик')
        result = json.loads(payload)
        if not isinstance(result, dict):
            raise RuntimeError('Некорректный ответ сервиса погоды')
        return result
    finally:
        connection.close()


def read_password(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
            raise RuntimeError('Файл пароля должен быть доступен только владельцу')
        with os.fdopen(descriptor, 'rb', closefd=False) as file:
            password = file.read(MAX_PASSWORD_BYTES + 1)
        if len(password) > MAX_PASSWORD_BYTES:
            raise RuntimeError('Некорректный файл пароля')
        password = password.rstrip(b'\r\n')
        if not password:
            raise RuntimeError('Некорректный файл пароля')
        return password.decode('utf-8')
    finally:
        os.close(descriptor)


def initialize(config):
    with publication_lease(config['weather_directory']):
        status = read_status(config['status_port'])
        if (status.get('binding_valid') is not True
                or status.get('binding_generation') != config['binding_generation']
                or status.get('location_fingerprint') != config['location_fingerprint']
                or not binding_matches(config['weather_directory'], config['binding_generation'], status.get('settings'))):
            raise RuntimeError('Привязка погоды не подтверждена')
        Outbox.initialize(config['outbox_directory'], binding_fingerprint(config))


def rebind(old_config, new_config):
    old_config, new_config = validate_config(old_config), validate_config(new_config)
    if any(old_config[key] != new_config[key] for key in REBIND_IDENTITY_FIELDS):
        raise ValueError('Перепривязка не может менять идентичность издателя и topic')
    with publication_lease(new_config['weather_directory']):
        status = read_status(new_config['status_port'])
        if (status.get('binding_valid') is not True
                or status.get('binding_generation') != new_config['binding_generation']
                or status.get('location_fingerprint') != new_config['location_fingerprint']
                or not binding_matches(new_config['weather_directory'], new_config['binding_generation'], status.get('settings'))):
            raise RuntimeError('Новая привязка погоды не подтверждена')
        with Outbox(old_config['outbox_directory'], binding_fingerprint(old_config)) as outbox:
            outbox.rebind(binding_fingerprint(new_config))


def run(config, stop):
    password = read_password(config['password_file'])
    transport = MqttTransport(LOCAL_HOST, config['broker_port'], config['topic'],
                              client_id=config['client_id'], username=config['username'], password=password)
    with Outbox(config['outbox_directory'], binding_fingerprint(config)) as outbox:
        publisher = SnapshotPublisher(outbox, transport, location_id=config['location_id'],
                                      publisher_id=config['publisher_id'], source=config['source'])
        bound = BoundPublisher(publisher, config['weather_directory'], config['binding_generation'], config['location_fingerprint'],
                               lambda: read_status(config['status_port']))
        next_refresh = 0.0
        while not stop.is_set():
            force = time.monotonic() >= next_refresh
            try:
                bound.publish(clock=lambda: datetime.now(timezone.utc), clock_trusted=system_clock_synchronized,
                              timeout=PUBLISH_TIMEOUT_SECONDS, send_unchanged=force)
                if force:
                    print('Брокер подтвердил публикацию погоды', flush=True)
                    next_refresh = time.monotonic() + RETAINED_REFRESH_SECONDS
            except Exception:
                print('Публикация погоды недоступна; повтор запланирован', file=sys.stderr, flush=True)
            stop.wait(POLL_INTERVAL_SECONDS)


def main():
    parser = argparse.ArgumentParser(description='Публикация погоды через локальный MQTT')
    parser.add_argument('--config', required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--initialize', action='store_true')
    mode.add_argument('--rebind-from')
    args = parser.parse_args()
    try:
        with Path(args.config).open('rb') as file:
            raw = file.read(MAX_CONFIG_BYTES + 1)
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError('Слишком большая конфигурация')
        config = validate_config(json.loads(raw))
        if args.initialize:
            initialize(config)
        elif args.rebind_from:
            with Path(args.rebind_from).open('rb') as file:
                previous = file.read(MAX_CONFIG_BYTES + 1)
            if len(previous) > MAX_CONFIG_BYTES:
                raise ValueError('Слишком большая конфигурация')
            rebind(json.loads(previous), config)
        else:
            stop = threading.Event()
            for kind in (signal.SIGTERM, signal.SIGINT):
                signal.signal(kind, lambda *_: stop.set())
            run(config, stop)
    except Exception:
        print('Не удалось запустить погодный MQTT publisher', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
