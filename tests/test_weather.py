from datetime import datetime, timedelta, timezone
import json
import threading
from urllib.error import HTTPError

import pytest

from home_display.weather_provider import WeatherSettings, icon_for_code, normalize_open_meteo
from home_display.weather_service import WeatherService

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
SETTINGS = WeatherSettings(latitude=0, longitude=0, timezone='UTC')


def response_fixture():
    hours = [(NOW.replace(hour=0) + timedelta(hours=i)).strftime('%Y-%m-%dT%H:%M') for i in range(168)]
    dates = [(NOW.date() + timedelta(days=i)).isoformat() for i in range(7)]
    return {'utc_offset_seconds': 0,
            'current_units': {'temperature_2m':'°C', 'apparent_temperature':'°C', 'weather_code':'wmo code',
                              'wind_speed_10m':'m/s', 'pressure_msl':'hPa'},
            'hourly_units': {'temperature_2m':'°C', 'weather_code':'wmo code', 'precipitation_probability':'%'},
            'daily_units': {'temperature_2m_min':'°C', 'temperature_2m_max':'°C', 'weather_code':'wmo code',
                            'precipitation_probability_max':'%', 'sunrise':'iso8601', 'sunset':'iso8601'},
            'current': {'time': NOW.strftime('%Y-%m-%dT%H:%M'), 'temperature_2m': 0,
                        'apparent_temperature': -1, 'weather_code': 2, 'wind_speed_10m': 3, 'pressure_msl': 1010},
            'hourly': {'time': hours, 'temperature_2m': [0]*168, 'weather_code': [2]*168,
                       'precipitation_probability': [0]*168},
            'daily': {'time': dates, 'temperature_2m_min': [-3]*7, 'temperature_2m_max': [4]*7,
                      'weather_code': [2]*7, 'precipitation_probability_max': [0]*7,
                      'sunrise': [day+'T08:00' for day in dates], 'sunset': [day+'T16:00' for day in dates]}}


class FakeProvider:
    def __init__(self):
        self.calls = 0

    def fetch(self, settings):
        self.calls += 1
        return normalize_open_meteo(response_fixture(), settings)


@pytest.mark.parametrize(('code', 'expected'), [(0,'sun'), (1,'partly_cloudy'), (2,'partly_cloudy'),
    (3,'cloud'), (45,'fog'), (48,'fog'), (51,'rain'), (67,'rain'), (82,'rain'),
    (71,'snow'), (86,'snow'), (95,'storm'), (97,'storm'), (99,'storm'), (404,None), (None,None)])
def test_weather_codes(code, expected):
    assert icon_for_code(code) == expected


def test_open_meteo_normalization_and_missing_data():
    raw = response_fixture()
    raw['daily']['sunrise'][0] = None
    result = normalize_open_meteo(raw, SETTINGS)
    assert result['current']['temperature_c'] == 0
    assert result['current']['icon'] == 'partly_cloudy'
    assert result['daily'][0]['sunrise'] is None
    assert len(result['hourly']) == 168 and len(result['daily']) == 7
    raw['hourly']['temperature_2m'].pop()
    with pytest.raises(ValueError):
        normalize_open_meteo(raw, SETTINGS)


def test_dst_transition_does_not_claim_wrong_daily_values():
    settings = SETTINGS.model_copy(update={'timezone':'Europe/Berlin'})
    raw = response_fixture()
    raw['daily']['time'][0] = '2026-03-29'
    raw['daily']['time'][1:] = [(datetime(2026, 3, 30) + timedelta(days=i)).date().isoformat() for i in range(6)]
    raw['utc_offset_seconds'] = 3600
    result = normalize_open_meteo(raw, settings)
    assert result['daily'][0]['min_c'] is None
    assert result['daily'][0]['max_c'] is None


@pytest.mark.parametrize(('offset', 'times', 'expected'), [
    (3600, ['2026-03-29T01:00', '2026-03-29T02:00', '2026-03-29T03:00'], ['01:00', '03:00', '04:00']),
    (7200, ['2026-10-25T02:00', '2026-10-25T03:00', '2026-10-25T04:00'], ['02:00', '02:00', '03:00']),
])
def test_fixed_offset_hourly_timestamps_render_in_local_zone_across_dst(offset, times, expected):
    from zoneinfo import ZoneInfo

    settings = SETTINGS.model_copy(update={'timezone': 'Europe/Berlin'})
    raw = response_fixture()
    raw['utc_offset_seconds'] = offset
    raw['hourly'] = {key: values[:3] for key, values in raw['hourly'].items()}
    raw['hourly']['time'] = times
    result = normalize_open_meteo(raw, settings)
    actual = [datetime.fromisoformat(hour['valid_at']).astimezone(ZoneInfo('Europe/Berlin')).strftime('%H:%M')
              for hour in result['hourly']]
    assert actual == expected


def test_cache_persists_and_old_date_not_treated_as_today(tmp_path):
    clock = [NOW]
    provider = FakeProvider()
    service = WeatherService(tmp_path, provider, lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.next_allowed = NOW
    service.allowed_mono = service.monotonic()
    service._attempt()
    assert service.status()['state'] == 'fresh'
    assert service.status()['today']['min_c'] == -3
    recovered = WeatherService(tmp_path, provider, lambda: clock[0], clock_trust=lambda: True)
    assert recovered.status()['state'] == 'fresh'
    clock[0] += timedelta(days=8)
    assert recovered.status()['state'] == 'stale'
    assert recovered.status()['today'] is None


def test_cache_records_clock_trust_at_fetch_not_at_later_status(tmp_path):
    trusted = [False]
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW, clock_trust=lambda: trusted[0])
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    trusted[0] = True
    assert service.status()['fetched_time_trusted'] is False
    service.allowed_mono = service.monotonic()
    service._attempt()
    assert service.status()['fetched_time_trusted'] is True
    recovered = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    assert recovered.status()['fetched_time_trusted'] is True


def test_untrusted_acquisition_or_current_clock_is_not_fresh(tmp_path):
    trusted = [False]
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW, clock_trust=lambda: trusted[0])
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    trusted[0] = True
    assert service.status()['state'] == 'time_unknown'
    assert service.status()['forecast_state'] == 'time_unknown'
    service.allowed_mono = service.monotonic()
    service._attempt()
    assert service.status()['state'] == 'fresh'
    trusted[0] = False
    assert service.status()['state'] == 'time_unknown'
    assert service.status()['forecast_state'] == 'time_unknown'


def test_expired_current_and_forecast_do_not_revive_after_clock_rollback_and_restart(tmp_path):
    clock = [NOW]
    settings = SETTINGS.model_copy(update={'interval_minutes': 60})
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(settings)
    service.allowed_mono = service.monotonic()
    service._attempt()
    clock[0] = NOW + timedelta(minutes=45)
    assert service.status()['current_state'] == 'stale'
    assert service.status()['forecast_state'] == 'fresh'
    assert service.status()['current_remaining_seconds'] is None
    assert service.status()['forecast_remaining_seconds'] == 135 * 60
    assert service.status()['today_remaining_seconds'] == 135 * 60
    clock[0] = NOW + timedelta(minutes=10)
    restarted = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    assert restarted.status()['current_state'] == 'stale'
    assert restarted.status()['forecast_state'] == 'fresh'
    clock[0] = NOW + timedelta(minutes=180)
    assert restarted.status()['forecast_state'] == 'stale'
    clock[0] = NOW + timedelta(minutes=10)
    again = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    assert again.status()['current_state'] == 'stale'
    assert again.status()['forecast_state'] == 'stale'


def test_previous_local_day_does_not_revive_after_midnight_and_clock_rollback(tmp_path):
    clock = [NOW.replace(hour=23, minute=50)]
    settings = SETTINGS.model_copy(update={'interval_minutes': 60})
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(settings)
    service.allowed_mono = service.monotonic()
    service._attempt()
    assert service.status()['today']['date'] == '2026-12-10'
    clock[0] = NOW.replace(day=11, hour=0, minute=10)
    assert service.status()['today']['date'] == '2026-12-11'
    clock[0] = NOW.replace(hour=23, minute=55)
    restarted = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    result = restarted.status()
    assert result['forecast_state'] == 'fresh'
    assert result['today'] is None
    assert all(day['date'] != '2026-12-10' for day in result['upcoming_days'])


def test_expiry_status_does_not_deadlock_under_publication_lease(tmp_path):
    from home_display.weather_binding import publication_lease
    from home_display.app import app
    from fastapi.testclient import TestClient

    clock = [NOW]
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    clock[0] = NOW + timedelta(minutes=45)
    done, results = threading.Event(), []
    previous = getattr(app.state, 'weather', None)
    app.state.weather = service
    try:
        def request():
            results.append(TestClient(app).get('/api/weather').json()['state'])
            done.set()
        with publication_lease(tmp_path):
            thread = threading.Thread(target=request, daemon=True)
            thread.start()
            assert done.wait(3)
        thread.join(3)
        assert results == ['stale']
    finally:
        app.state.weather = previous


def test_concurrent_expiry_observations_persist_without_conflict(tmp_path):
    clock = [NOW]
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    other = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    clock[0] = NOW + timedelta(minutes=45)
    barrier = threading.Barrier(2)
    states = []
    def observe(instance):
        barrier.wait()
        states.append(instance.status()['state'])
    threads = [threading.Thread(target=observe, args=(instance,)) for instance in (service, other)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)
        assert not thread.is_alive()
    assert states == ['stale', 'stale']


def test_current_timestamp_invalid_for_acquisition_does_not_hide_forecast(tmp_path):
    clock = [NOW]
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    service.cache['forecast']['current']['valid_at'] = (NOW + timedelta(minutes=10)).isoformat()
    clock[0] = NOW + timedelta(minutes=20)
    result = service.status()
    assert result['current_state'] == 'time_unknown'
    assert result['forecast_state'] == 'fresh'


def test_unrepresentable_next_day_does_not_break_weather_status(tmp_path):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW, clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    service.cache['forecast']['daily'][-1]['date'] = '9999-12-31'
    result = service.status()
    assert result['state'] == 'fresh'
    assert result['last_error']
    assert all(day['date'] != '9999-12-31' for day in result['upcoming_days'])


def test_marker_write_failure_fails_closed_and_can_recover(tmp_path, monkeypatch):
    import os

    clock = [NOW]
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    clock[0] = NOW + timedelta(minutes=45)
    original = os.fsync
    def fail_marker(fd):
        if 'weather-expired-' in os.readlink(f'/proc/self/fd/{fd}'):
            raise OSError('synthetic marker failure')
        return original(fd)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'fsync', fail_marker)
        assert service.status()['state'] == 'time_unknown'
    clock[0] = NOW + timedelta(minutes=10)
    assert service.status()['state'] == 'stale'
    restarted = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    assert restarted.status()['state'] == 'stale'


def test_existing_concurrent_marker_is_synced_and_survives_restart(tmp_path, monkeypatch):
    import os

    clock = [NOW]
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    clock[0] = NOW + timedelta(minutes=45)
    original = os.open
    raced = []
    def race(path, flags, mode=0o777, *, dir_fd=None):
        if isinstance(path, str) and path.startswith('weather-expired-') and flags & os.O_EXCL and not raced:
            descriptor = original(path, flags, mode, dir_fd=dir_fd)
            os.close(descriptor)
            raced.append(True)
            raise FileExistsError(path)
        return original(path, flags, mode, dir_fd=dir_fd)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'open', race)
        assert service.status()['state'] == 'stale'
    assert raced
    clock[0] = NOW + timedelta(minutes=10)
    restarted = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    assert restarted.status()['state'] == 'stale'


def test_legacy_cache_without_acquisition_trust_stays_unknown(tmp_path):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW, clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    saved = json.loads(service.path.read_text())
    del saved['cache']['fetched_time_trusted']
    service.path.write_text(json.dumps(saved))
    restarted = WeatherService(tmp_path, FakeProvider(), lambda: NOW, clock_trust=lambda: True)
    assert restarted.status()['current_state'] == 'time_unknown'
    assert restarted.status()['forecast_state'] == 'time_unknown'


def test_clock_before_cached_weather_does_not_claim_freshness(tmp_path):
    clock = [NOW]
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0])
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    clock[0] -= timedelta(days=1)
    assert service.status()['state'] == 'time_unknown'
    assert service.status()['age_seconds'] is None


def test_cache_is_stale_at_expiry_boundary(tmp_path):
    clock = [NOW]
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    clock[0] += timedelta(minutes=45) - timedelta(microseconds=1)
    assert service.status()['state'] == 'fresh'
    clock[0] += timedelta(microseconds=1)
    assert service.status()['state'] == 'stale'


def test_current_is_stale_at_its_age_boundary(tmp_path):
    clock = [NOW]
    service = WeatherService(tmp_path, FakeProvider(), lambda: clock[0], clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    service.cache['forecast']['current']['valid_at'] = (NOW - timedelta(minutes=5)).isoformat()
    clock[0] += timedelta(minutes=40) - timedelta(microseconds=1)
    assert service.status()['state'] == 'fresh'
    clock[0] += timedelta(microseconds=1)
    assert service.status()['state'] == 'stale'


def test_configuration_invalidates_cache_and_rejects_late_result(tmp_path):
    entered, finish = threading.Event(), threading.Event()

    class Delayed(FakeProvider):
        def fetch(self, settings):
            entered.set()
            assert finish.wait(3)
            return super().fetch(settings)

    service = WeatherService(tmp_path, Delayed(), lambda: NOW)
    service.configure(SETTINGS)
    service.next_allowed = NOW
    service.allowed_mono = service.monotonic()
    worker = threading.Thread(target=service._attempt)
    worker.start()
    assert entered.wait(3)
    service.configure(SETTINGS.model_copy(update={'longitude': 1}))
    finish.set()
    worker.join(3)
    assert not worker.is_alive()
    assert service.status()['forecast'] is None
    disk = json.loads(service.path.read_text())
    assert disk['settings']['longitude'] == 1 and disk['cache'] is None


def test_location_generation_changes_even_if_location_is_changed_back(tmp_path):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    original = service.status()['binding_generation']
    service.configure(SETTINGS.model_copy(update={'interval_minutes': 30}))
    assert service.status()['binding_generation'] == original
    service.configure(SETTINGS.model_copy(update={'longitude': 1}))
    changed = service.status()['binding_generation']
    assert changed != original
    service.configure(SETTINGS)
    restored = service.status()['binding_generation']
    assert restored not in (original, changed)
    reloaded = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    assert reloaded.status()['binding_generation'] == restored


def test_location_fingerprint_changes_for_coordinates_but_not_model(tmp_path):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    original = service.status()['location_fingerprint']
    service.configure(SETTINGS.model_copy(update={'model': 'dwd_icon_seamless'}))
    assert service.status()['location_fingerprint'] == original
    service.configure(SETTINGS.model_copy(update={'longitude': 1}))
    assert service.status()['location_fingerprint'] != original


def test_location_change_waits_for_publication_lease(tmp_path):
    from home_display.weather_binding import publication_lease

    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    entered, done = threading.Event(), threading.Event()

    def update():
        entered.set()
        service.configure(SETTINGS.model_copy(update={'longitude': 1}))
        done.set()

    with publication_lease(tmp_path):
        thread = threading.Thread(target=update)
        thread.start()
        assert entered.wait(3)
        assert not done.wait(0.1)
    thread.join(3)
    assert done.is_set()


def test_failed_configuration_write_quarantines_binding_after_restart(tmp_path, monkeypatch):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    def fail(*args, **kwargs):
        raise OSError('simulated write failure')
    monkeypatch.setattr(service, '_write', fail)
    with pytest.raises(OSError):
        service.configure(SETTINGS.model_copy(update={'longitude': 1}))
    assert service.status()['binding_valid'] is False
    reloaded = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    assert reloaded.status()['binding_valid'] is False
    with pytest.raises(RuntimeError):
        reloaded.configure(SETTINGS)


def test_inflight_fetch_does_not_overwrite_quarantined_state(tmp_path, monkeypatch):
    entered, finish = threading.Event(), threading.Event()
    class Delayed(FakeProvider):
        def fetch(self, settings):
            entered.set()
            assert finish.wait(3)
            return super().fetch(settings)
    service = WeatherService(tmp_path, Delayed(), lambda: NOW)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    thread = threading.Thread(target=service._attempt)
    thread.start()
    assert entered.wait(3)
    original_write = service._write
    def fail(*args, **kwargs):
        raise OSError('simulated configuration failure')
    monkeypatch.setattr(service, '_write', fail)
    with pytest.raises(OSError):
        service.configure(SETTINGS.model_copy(update={'longitude': 1}))
    monkeypatch.setattr(service, '_write', original_write)
    old_state = service.path.read_bytes()
    finish.set()
    thread.join(3)
    assert not thread.is_alive()
    assert service.path.read_bytes() == old_state


def test_quarantined_weather_worker_does_not_busy_loop(tmp_path, monkeypatch):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    service.binding_valid = False
    service.scheduled_mono = service.allowed_mono = service.monotonic() - 1
    called = threading.Event()
    monkeypatch.setattr(service, '_attempt', called.set)
    thread = threading.Thread(target=service._worker)
    thread.start()
    try:
        assert not called.wait(0.1)
    finally:
        service.stopping.set()
        service.wake.set()
        thread.join(3)
    assert not thread.is_alive()


def test_stale_service_cannot_overwrite_newer_location(tmp_path):
    writer = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    writer.configure(SETTINGS)
    stale = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    writer.configure(SETTINGS.model_copy(update={'longitude': 1}))
    newer = writer.path.read_bytes()
    stale.allowed_mono = stale.monotonic()
    stale._attempt()
    assert writer.path.read_bytes() == newer


def test_stale_service_cannot_reconfigure_newer_location(tmp_path):
    writer = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    writer.configure(SETTINGS)
    stale = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    writer.configure(SETTINGS.model_copy(update={'longitude': 1}))
    newer = writer.path.read_bytes()
    with pytest.raises(RuntimeError):
        stale.configure(SETTINGS)
    assert writer.path.read_bytes() == newer


def test_legacy_state_cannot_be_bound_until_generation_is_durable(tmp_path):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    state = json.loads(service.path.read_text())
    del state['binding_generation']
    service.path.write_text(json.dumps(state))
    legacy = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    assert legacy.status()['binding_valid'] is False
    legacy.configure(SETTINGS)
    assert legacy.status()['binding_valid'] is True
    reloaded = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    assert reloaded.status()['binding_generation'] == legacy.status()['binding_generation']


def test_legacy_binding_is_migrated_when_worker_starts(tmp_path):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    state = json.loads(service.path.read_text())
    del state['binding_generation']
    service.path.write_text(json.dumps(state))
    restarted = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    restarted.start()
    try:
        assert restarted.status()['binding_valid'] is True
        assert json.loads(restarted.path.read_text())['binding_generation'] == restarted.status()['binding_generation']
    finally:
        restarted.stop()


def test_late_rate_limit_still_protects_new_configuration(tmp_path):
    entered, finish = threading.Event(), threading.Event()
    mono = [100.0]

    class DelayedLimit:
        def fetch(self, settings):
            entered.set()
            assert finish.wait(3)
            raise HTTPError('https://invalid.example/', 429, 'rate limit', {'Retry-After':'600'}, None)

    service = WeatherService(tmp_path, DelayedLimit(), lambda: NOW, lambda: mono[0])
    service.configure(SETTINGS)
    service.allowed_mono = mono[0]
    thread = threading.Thread(target=service._attempt)
    thread.start()
    assert entered.wait(3)
    service.configure(SETTINGS.model_copy(update={'longitude':1}))
    finish.set()
    thread.join(3)
    assert not thread.is_alive()
    assert service.status()['refresh_wait_seconds'] == 600
    assert json.loads(service.path.read_text())['settings']['longitude'] == 1


def test_only_one_process_owns_weather_directory(tmp_path):
    first = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    second = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    first.start()
    try:
        with pytest.raises(RuntimeError):
            second.start()
    finally:
        first.stop()
    second.start()
    second.stop()


def test_new_owner_reloads_state_after_acquiring_lock(tmp_path):
    first = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    second = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    first.start()
    try:
        first.configure(SETTINGS)
    finally:
        first.stop()
    second.start()
    try:
        assert second.status()['settings'] == SETTINGS.model_dump()
    finally:
        second.stop()


def test_cached_timestamps_are_canonicalized_before_use(tmp_path):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW, clock_trust=lambda: True)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    state = json.loads(service.path.read_text())
    state['cache']['forecast']['current']['valid_at'] = int(NOW.timestamp())
    service.path.write_text(json.dumps(state))
    restored = WeatherService(tmp_path, FakeProvider(), lambda: NOW, clock_trust=lambda: True)
    assert restored.status()['state'] == 'fresh'
    assert isinstance(restored.status()['forecast']['current']['valid_at'], str)


def test_corrupt_cache_does_not_break_service(tmp_path):
    (tmp_path / 'weather-state.json').write_text('{bad json')
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    assert service.status()['state'] == 'unavailable'
    assert service.status()['last_error']


def test_invalid_cache_preserves_valid_settings(tmp_path):
    state = {'settings': SETTINGS.model_dump(), 'cache': {'forecast': {'current': {}}},
             'next_allowed': NOW.isoformat()}
    (tmp_path / 'weather-state.json').write_text(json.dumps(state))
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    assert service.status()['settings'] is not None
    assert service.status()['forecast'] is None
    assert service.status()['last_error']


@pytest.mark.parametrize('status_code', [429, 503])
def test_backoff_blocks_manual_refresh_and_survives_restart(tmp_path, status_code):
    wall, mono = [NOW], [100.0]

    class Limited:
        def fetch(self, settings):
            raise HTTPError('https://invalid.example/', status_code, 'rate limit', {'Retry-After':'600'}, None)

    service = WeatherService(tmp_path, Limited(), lambda: wall[0], lambda: mono[0])
    service.configure(SETTINGS)
    service.allowed_mono = mono[0]
    service._attempt()
    assert service.status()['last_error'] == f'HTTP {status_code}'
    assert service.status()['refresh_wait_seconds'] == 600
    wall[0] -= timedelta(hours=5)
    mono[0] += 60
    assert not service.refresh()[0]
    service.configure(SETTINGS.model_copy(update={'longitude': 1}))
    assert not service.refresh()[0]
    restored = WeatherService(tmp_path, Limited(), lambda: NOW, lambda: 100.0)
    assert restored.status()['refresh_wait_seconds'] == 600


def test_cache_from_different_coordinates_is_not_restored(tmp_path):
    service = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    service.configure(SETTINGS)
    service.allowed_mono = service.monotonic()
    service._attempt()
    state = json.loads(service.path.read_text())
    state['settings']['longitude'] = 1
    service.path.write_text(json.dumps(state))
    recovered = WeatherService(tmp_path, FakeProvider(), lambda: NOW)
    assert recovered.status()['forecast'] is None
    assert recovered.status()['last_error']


def test_legacy_layout_displays_snow_icon():
    from home_display.graphics import unpack
    from home_display.screens import render

    data = {'layout':1, 'time':'12:34', 'date':'2026-12-10',
            'current':0, 'low':-2, 'high':2, 'weather':'snow'}
    image = unpack(render('home', data).framebuffer())
    assert image.crop((68, 3, 82, 17)).getbbox() is not None


def test_unavailable_values_render_without_icon_or_fabricated_forecast():
    from fastapi.testclient import TestClient
    from home_display.app import app
    from home_display.font_resources import builtin
    from home_display.graphics import unpack

    fonts = {'clock': builtin('clock-round').model_dump(), 'current': builtin('temperature-medium').model_dump(),
             'date': builtin('small').model_dump(), 'range': builtin('small').model_dump(),
             'icons': builtin('weather-large').model_dump()}
    response = TestClient(app).post('/api/fonts/composition/bin', json={'fonts': fonts,
        'frame': {'time':'12:34', 'date':'2026-12-10', 'current':None, 'low':None, 'high':None, 'weather':None}})
    assert response.status_code == 200
    image = unpack(response.content)
    assert image.crop((3, 1, 67, 22)).getbbox() is not None
    assert image.crop((68, 23, 138, 31)).getbbox() is None


def test_weather_api_isolated_from_real_data(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from home_display.app import app

    monkeypatch.setenv('HOME_DISPLAY_WEATHER_DIR', str(tmp_path))
    with TestClient(app) as client:
        service = app.state.weather
        service.provider = FakeProvider()
        assert client.get('/api/weather').json()['state'] == 'unavailable'
        response = client.put('/api/weather/settings', json=SETTINGS.model_dump())
        assert response.status_code == 200
        assert client.post('/api/weather/refresh').status_code == 429
        with service.lock:
            service.allowed_mono = service.monotonic()
        service._attempt()
        status = client.get('/api/weather').json()
        assert status['forecast']['current']['temperature_c'] == 0
        assert len(status['forecast']['daily']) == 7
        assert status['request_count'] == 1
        assert client.get('/weather').status_code == 200
