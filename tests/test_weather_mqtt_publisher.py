from datetime import datetime, timezone
import json
import threading

import pytest

from home_display.weather_mqtt_publisher import BoundPublisher, SnapshotPublisher
from home_display.weather_mqtt_transport import PublishPreconditionChanged
from home_display.weather_mqtt_outbox import Outbox
from test_weather_mqtt_snapshot import NOW, status
from test_weather import FakeProvider, SETTINGS, NOW as WEATHER_NOW
from home_display.weather_service import WeatherService


def test_retry_sends_latest_committed_snapshot(tmp_path):
    Outbox.initialize(tmp_path, 'a' * 64)
    sent = []

    class Transport:
        fail = True

        def publish(self, payload, *, timeout, preflight=None):
            sent.append(payload)
            if self.fail:
                raise TimeoutError('no acknowledgement')

    with Outbox(tmp_path, 'a' * 64) as outbox:
        transport = Transport()
        publisher = SnapshotPublisher(outbox, transport, location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        with pytest.raises(TimeoutError):
            publisher.publish(status(), now=NOW, clock_trusted=True, timeout=1)
        assert outbox.latest() == sent[-1]
        updated = status()
        updated['forecast']['current']['temperature_c'] = 8
        transport.fail = False
        publisher.publish(updated, now=NOW, clock_trusted=True, timeout=1)
        publisher.publish(updated, now=NOW, clock_trusted=True, timeout=1)
        assert [json.loads(payload)['revision'] for payload in sent] == ['1', '2', '2']
        assert sent[1] == sent[2]


def test_unchanged_snapshot_can_be_skipped_until_refresh(tmp_path):
    Outbox.initialize(tmp_path, 'a' * 64)
    sent = []
    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(payload)
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        publisher.publish(status(), now=NOW, clock_trusted=True, timeout=1, send_unchanged=False)
        publisher.publish(status(), now=NOW, clock_trusted=True, timeout=1, send_unchanged=False)
        assert len(sent) == 1
        publisher.publish(status(), now=NOW, clock_trusted=True, timeout=1, send_unchanged=True)
        assert len(sent) == 2


def test_later_snapshot_cannot_overtake_delayed_send(tmp_path):
    Outbox.initialize(tmp_path, 'a' * 64)
    entered, finish = threading.Event(), threading.Event()
    sent = []

    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(json.loads(payload)['revision'])
            if len(sent) == 1:
                entered.set()
                assert finish.wait(3)

    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        first = threading.Thread(target=lambda: publisher.publish(status(), now=NOW, clock_trusted=True, timeout=1))
        other_publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                            publisher_id='demo-server', source='open-meteo')
        changed = status()
        changed['forecast']['current']['temperature_c'] = 8
        second = threading.Thread(target=lambda: other_publisher.publish(changed, now=NOW, clock_trusted=True, timeout=1))
        first.start()
        assert entered.wait(3)
        second.start()
        try:
            assert json.loads(outbox.latest())['revision'] == '1'
        finally:
            finish.set()
            first.join(3)
            second.join(3)
        assert sent == ['1', '2']


def test_expired_acquisition_does_not_revive_after_clock_rollback_or_restart(tmp_path):
    Outbox.initialize(tmp_path, 'a' * 64)
    sent = []

    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(json.loads(payload))

    def publisher(outbox):
        return SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                 publisher_id='demo-server', source='open-meteo')

    expiry = datetime.fromtimestamp(1894711200, timezone.utc)
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher(outbox).publish(status(), now=expiry, clock_trusted=True, timeout=1)
        assert sent[-1]['current'] is None
        publisher(outbox).publish({'settings': {'timezone': 'Etc/UTC'}, 'forecast': None},
                                  now=expiry, clock_trusted=True, timeout=1)
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher(outbox).publish(status(), now=NOW, clock_trusted=True, timeout=1)
        assert sent[-1]['current'] is None
        assert sent[-1]['today'] is not None


def test_service_expiry_is_respected_when_publisher_missed_it(tmp_path):
    weather_dir = tmp_path / 'weather'
    weather_dir.mkdir()
    clock = [WEATHER_NOW]
    service = WeatherService(weather_dir, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS.model_copy(update={'interval_minutes': 60}))
    service.allowed_mono = service.monotonic()
    service._attempt()
    from datetime import timedelta
    clock[0] = WEATHER_NOW + timedelta(minutes=45)
    assert service.status()['current_state'] == 'stale'
    clock[0] = WEATHER_NOW + timedelta(minutes=10)
    Outbox.initialize(tmp_path, 'a' * 64)
    sent = []
    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(json.loads(payload))
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        publisher.publish(service.status(), now=clock[0], clock_trusted=True, timeout=1)
        assert sent[-1]['current'] is None
        assert sent[-1]['today'] is not None


def test_service_expired_day_is_not_republished_after_clock_rollback(tmp_path):
    from datetime import timedelta

    weather_dir = tmp_path / 'weather'
    weather_dir.mkdir()
    clock = [WEATHER_NOW.replace(hour=23, minute=50)]
    service = WeatherService(weather_dir, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS.model_copy(update={'interval_minutes': 60}))
    service.allowed_mono = service.monotonic()
    service._attempt()
    clock[0] += timedelta(minutes=20)
    assert service.status()['today']['date'] == '2026-12-11'
    clock[0] -= timedelta(minutes=15)
    assert service.status()['today_state'] == 'stale'
    Outbox.initialize(tmp_path, 'a' * 64)
    sent = []
    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(json.loads(payload))
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        publisher.publish(service.status(), now=clock[0], clock_trusted=True, timeout=1)
        assert sent[-1]['today'] is None


def test_unknown_service_component_is_suppressed_without_permanent_expiry(tmp_path):
    Outbox.initialize(tmp_path, 'a' * 64)
    sent = []
    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(json.loads(payload))
    unknown = status()
    unknown.update(current_state='time_unknown', forecast_state='fresh', today_state='fresh')
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        publisher.publish(unknown, now=NOW, clock_trusted=True, timeout=1)
        assert sent[-1]['current'] is None
        assert sent[-1]['today'] is not None
        publisher.publish(status(), now=NOW, clock_trusted=True, timeout=1)
        assert sent[-1]['current'] is not None


def test_temporary_untrusted_clock_does_not_permanently_expire_acquisition(tmp_path):
    Outbox.initialize(tmp_path, 'a' * 64)
    sent = []
    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(json.loads(payload))
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        publisher.publish(status(), now=NOW, clock_trusted=False, timeout=1)
        assert sent[-1]['current'] is None
        publisher.publish(status(), now=NOW, clock_trusted=True, timeout=1)
        assert sent[-1]['current']['temperature_c'] == 4
        assert sent[-1]['today']['min_c'] == -2


def test_bound_publisher_quarantines_changed_location_including_change_back(tmp_path):
    weather_dir = tmp_path / 'weather'
    weather_dir.mkdir()
    service = WeatherService(weather_dir, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    generation = service.status()['binding_generation']
    Outbox.initialize(tmp_path, 'a' * 64)
    sent = []

    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(payload)

    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        bound = BoundPublisher(publisher, weather_dir, generation, service.status()['location_fingerprint'], service.status)
        bound.publish(clock=lambda: NOW, clock_trusted=lambda: True, timeout=1)
        service.configure(SETTINGS.model_copy(update={'longitude': 1}))
        service.configure(SETTINGS)
        with pytest.raises(RuntimeError):
            bound.publish(clock=lambda: NOW, clock_trusted=lambda: True, timeout=1)
        assert len(sent) == 1


def test_bound_publish_serializes_with_configuration_change(tmp_path):
    weather_dir = tmp_path / 'weather'
    weather_dir.mkdir()
    service = WeatherService(weather_dir, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    generation = service.status()['binding_generation']
    Outbox.initialize(tmp_path, 'a' * 64)
    entered, finish, changed = threading.Event(), threading.Event(), threading.Event()

    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            entered.set()
            assert finish.wait(3)

    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        bound = BoundPublisher(publisher, weather_dir, generation, service.status()['location_fingerprint'], service.status)
        sender = threading.Thread(target=lambda: bound.publish(clock=lambda: NOW, clock_trusted=lambda: True, timeout=1))
        def change_location():
            service.configure(SETTINGS.model_copy(update={'longitude': 1}))
            changed.set()
        configurer = threading.Thread(target=change_location)
        sender.start()
        assert entered.wait(3)
        configurer.start()
        try:
            assert not changed.wait(0.1)
        finally:
            finish.set()
            sender.join(3)
            configurer.join(3)
        assert changed.is_set()


def test_stale_service_instance_cannot_bypass_authoritative_binding(tmp_path):
    weather_dir = tmp_path / 'weather'
    weather_dir.mkdir()
    writer = WeatherService(weather_dir, FakeProvider(), lambda: NOW)
    writer.configure(SETTINGS)
    stale = WeatherService(weather_dir, FakeProvider(), lambda: NOW)
    generation = stale.status()['binding_generation']
    Outbox.initialize(tmp_path, 'a' * 64)
    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            pytest.fail('Данные другой точки не должны отправляться')
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        bound = BoundPublisher(publisher, weather_dir, generation, stale.status()['location_fingerprint'], stale.status)
        writer.configure(SETTINGS.model_copy(update={'longitude': 1}))
        with pytest.raises(RuntimeError):
            bound.publish(clock=lambda: NOW, clock_trusted=lambda: True, timeout=1)


def test_publisher_samples_clock_after_waiting_for_other_send(tmp_path):
    Outbox.initialize(tmp_path, 'a' * 64)
    entered, finish = threading.Event(), threading.Event()
    sent = []
    now = [NOW]

    class Transport:
        def publish(self, payload, *, timeout, preflight=None):
            sent.append(json.loads(payload))
            if len(sent) == 1:
                entered.set()
                assert finish.wait(3)

    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        send = lambda: publisher.publish(status(), now=lambda: now[0], clock_trusted=True, timeout=1)
        first, second = threading.Thread(target=send), threading.Thread(target=send)
        first.start()
        assert entered.wait(3)
        second.start()
        now[0] = datetime.fromtimestamp(1894711200, timezone.utc)
        finish.set()
        first.join(3)
        second.join(3)
        assert sent[0]['current'] is not None
        assert sent[1]['current'] is None


def test_publisher_rechecks_clock_after_connection_before_send(tmp_path):
    Outbox.initialize(tmp_path, 'a' * 64)
    now = [NOW]
    sent = []

    class Transport:
        attempts = 0
        def publish(self, payload, *, timeout, preflight=None):
            self.attempts += 1
            if self.attempts == 1:
                now[0] = datetime.fromtimestamp(1894711200, timezone.utc)
            if preflight is not None and not preflight():
                raise PublishPreconditionChanged()
            sent.append(json.loads(payload))

    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, Transport(), location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        publisher.publish(status(), now=lambda: now[0], clock_trusted=lambda: True, timeout=1)
        assert sent[0]['current'] is None
        assert sent[0]['revision'] == '2'
