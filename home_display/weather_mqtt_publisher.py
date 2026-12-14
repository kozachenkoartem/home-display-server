"""Последовательная подготовка и отправка погодных снимков."""

import json

from .weather_mqtt_snapshot import build_snapshot, proven_expiry
from .weather_binding import binding_matches, publication_lease
from .weather_mqtt_transport import PublishPreconditionChanged


MAX_PREPARATION_ATTEMPTS = 3


class SnapshotPublisher:
    def __init__(self, outbox, transport, *, location_id, publisher_id, source):
        self.outbox = outbox
        self.transport = transport
        self.location_id = location_id
        self.publisher_id = publisher_id
        self.source = source
        self.lock = outbox.publication_lock
        self.last_sent = None

    def _assess(self, status, now, clock_trusted):
        snapshot = build_snapshot(status, location_id=self.location_id, publisher_id=self.publisher_id,
                                  source=self.source, revision=1, now=now, clock_trusted=clock_trusted)
        guard = self.outbox.freshness_guard()
        received = snapshot['received_at']
        if received is not None:
            if guard is not None and received < guard['received_at']:
                raise ValueError('Время получения прогноза переместилось назад')
            if guard is None or received > guard['received_at']:
                guard = {'received_at': received, 'current_blocked': False, 'today_blocked': False}
            expired_current, expired_today = proven_expiry(status, now, clock_trusted)
            if status.get('current_state') == 'stale':
                expired_current = True
            if status.get('forecast_state') == 'stale':
                expired_current = expired_today = True
            if status.get('today_state') == 'stale':
                expired_today = True
            previous = self.outbox.latest()
            if previous is not None and clock_trusted is True:
                previous = json.loads(previous)
                today = previous.get('today')
                if (previous.get('received_at') == received and today is not None
                        and now.timestamp() >= today['expires_at']):
                    expired_today = True
            guard['current_blocked'] |= expired_current
            guard['today_blocked'] |= expired_today
            for component in ('current', 'today'):
                if guard[f'{component}_blocked']:
                    snapshot[component] = None
            if status.get('forecast_state') in ('time_unknown', 'unavailable'):
                snapshot['current'] = snapshot['today'] = None
            if status.get('current_state') in ('time_unknown', 'unavailable'):
                snapshot['current'] = None
            if status.get('today_state') in ('time_unknown', 'unavailable'):
                snapshot['today'] = None
        del snapshot['revision']
        return snapshot, guard

    def publish(self, status, *, now, clock_trusted, timeout, send_unchanged=True):
        with self.lock:
            def assess():
                trusted = clock_trusted() if callable(clock_trusted) else clock_trusted
                current = now() if callable(now) else now
                return self._assess(status, current, trusted)

            for _ in range(MAX_PREPARATION_ATTEMPTS):
                snapshot, guard = assess()
                payload = self.outbox.prepare(snapshot, guard=guard)
                if not send_unchanged and payload == self.last_sent:
                    return payload
                try:
                    self.transport.publish(payload, timeout=timeout,
                                           preflight=lambda: assess() == (snapshot, guard))
                except PublishPreconditionChanged:
                    continue
                self.last_sent = payload
                return payload
            raise PublishPreconditionChanged('Свежесть неоднократно изменилась перед отправкой')

class BoundPublisher:
    def __init__(self, publisher, weather_directory, binding_generation, location_fingerprint, read_status):
        self.publisher = publisher
        self.weather_directory = weather_directory
        self.binding_generation = binding_generation
        self.location_fingerprint = location_fingerprint
        self.read_status = read_status

    def publish(self, *, clock, clock_trusted, timeout, send_unchanged=True):
        if not callable(clock) or not callable(clock_trusted):
            raise ValueError('Необходимо предоставить источник времени')
        with publication_lease(self.weather_directory):
            status = self.read_status()
            if (status.get('binding_valid') is not True
                    or status.get('binding_generation') != self.binding_generation
                    or status.get('location_fingerprint') != self.location_fingerprint
                    or not binding_matches(self.weather_directory, self.binding_generation, status.get('settings'))):
                raise RuntimeError('Привязка погоды изменилась или находится в карантине')
            return self.publisher.publish(status, now=clock, clock_trusted=clock_trusted, timeout=timeout,
                                          send_unchanged=send_unchanged)
