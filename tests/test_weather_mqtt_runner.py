from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading

import pytest

from home_display.weather_mqtt_runner import binding_fingerprint, initialize, read_password, rebind, run, validate_config
from home_display.weather_mqtt_outbox import Outbox
from home_display.weather_service import WeatherService
from test_weather import FakeProvider, SETTINGS


def config():
    return {'weather_directory': '/var/lib/demo/weather', 'outbox_directory': '/var/lib/demo/mqtt',
            'binding_generation': 'a' * 32, 'location_fingerprint': 'b' * 64,
            'location_id': 'demo-site', 'publisher_id': 'demo-server',
            'source': 'open-meteo', 'topic': 'test/weather/state', 'client_id': 'weather-publisher',
            'broker_port': 1883, 'status_port': 8000, 'username': 'demo-user', 'password_file': '/etc/demo/mqtt-pass'}


def test_fingerprint_changes_with_location_generation_or_topic():
    base = validate_config(config())
    changed = config()
    changed['binding_generation'] = 'b' * 32
    assert binding_fingerprint(base) != binding_fingerprint(validate_config(changed))
    changed = config()
    changed['topic'] = 'test/other/state'
    assert binding_fingerprint(base) != binding_fingerprint(validate_config(changed))


@pytest.mark.parametrize(('field', 'value'), [
    ('weather_directory', 'relative'), ('outbox_directory', '/'), ('binding_generation', 'x' * 32),
    ('topic', 'test/#'), ('broker_port', True), ('status_port', 0), ('password_file', 'relative'),
    ('location_id', 'with space'), ('client_id', ''),
])
def test_invalid_configuration_is_rejected(field, value):
    data = config()
    data[field] = value
    with pytest.raises(ValueError):
        validate_config(data)


def test_unknown_configuration_keys_rejected():
    data = config()
    data['password'] = 'not-allowed-in-config'
    with pytest.raises(ValueError):
        validate_config(data)


def test_empty_password_is_rejected_after_newline_removal(tmp_path):
    password = tmp_path / 'password'
    password.write_text('\n')
    password.chmod(0o600)
    with pytest.raises(RuntimeError):
        read_password(password)


def test_rebind_preserves_revision_for_same_identity(tmp_path, monkeypatch):
    weather_dir, outbox_dir = tmp_path / 'weather', tmp_path / 'outbox'
    weather_dir.mkdir()
    outbox_dir.mkdir()
    service = WeatherService(weather_dir, FakeProvider())
    service.configure(SETTINGS)
    old = config()
    old.update(weather_directory=str(weather_dir), outbox_directory=str(outbox_dir),
               binding_generation=service.status()['binding_generation'],
               location_fingerprint=service.status()['location_fingerprint'])
    old = validate_config(old)
    Outbox.initialize(outbox_dir, binding_fingerprint(old))
    with Outbox(outbox_dir, binding_fingerprint(old)) as outbox:
        outbox.prepare({'current': None})
    service.configure(SETTINGS.model_copy(update={'model': 'dwd_icon_seamless'}))
    new = dict(old, binding_generation=service.status()['binding_generation'])
    monkeypatch.setattr('home_display.weather_mqtt_runner.read_status', lambda _: service.status())
    rebind(old, new)
    with Outbox(outbox_dir, binding_fingerprint(new)) as outbox:
        assert json.loads(outbox.prepare({'current': None}))['revision'] == '2'
    with pytest.raises(ValueError):
        rebind(new, dict(new, location_id='another-site'))
    with pytest.raises(ValueError):
        rebind(new, dict(new, location_fingerprint='c' * 64))


@pytest.mark.skipif(not os.environ.get('HOME_DISPLAY_TEST_MQTT_PORT'), reason='Нет отдельного тестового брокера')
def test_runner_initializes_and_publishes_to_isolated_broker(tmp_path, monkeypatch):
    pytest.importorskip('paho.mqtt.client')
    weather_dir, outbox_dir = tmp_path / 'weather', tmp_path / 'outbox'
    weather_dir.mkdir()
    outbox_dir.mkdir()
    service = WeatherService(weather_dir, FakeProvider(), clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    response = service.status()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    response['fetched_at'] = now.isoformat()
    response['expires_at'] = (now + timedelta(minutes=45)).isoformat()
    response['fetched_time_trusted'] = True
    response['forecast']['current']['valid_at'] = now.isoformat()
    response['forecast']['daily'] = [{'date': now.date().isoformat(), 'min_c': -2, 'max_c': 7}]
    response.update(current_state='fresh', forecast_state='fresh', today_state='fresh')

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data = json.dumps(response).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    password = tmp_path / 'password'
    password.write_text('synthetic-password')
    password.chmod(0o600)
    data = config()
    data.update(weather_directory=str(weather_dir), outbox_directory=str(outbox_dir),
                binding_generation=response['binding_generation'], location_fingerprint=response['location_fingerprint'],
                password_file=str(password),
                broker_port=int(os.environ['HOME_DISPLAY_TEST_MQTT_PORT']), status_port=server.server_port)
    data = validate_config(data)
    monkeypatch.setattr('home_display.weather_mqtt_runner.system_clock_synchronized', lambda: True)

    class OneCycle:
        done = False
        def is_set(self):
            return self.done
        def wait(self, _):
            self.done = True

    try:
        initialize(data)
        run(data, OneCycle())
        with Outbox(outbox_dir, binding_fingerprint(data)) as outbox:
            payload = json.loads(outbox.latest())
            assert payload['revision'] == '1'
            assert payload['current']['temperature_c'] == 0
            assert payload['today']['min_c'] == -2
    finally:
        server.shutdown()
        thread.join(3)
        server.server_close()
