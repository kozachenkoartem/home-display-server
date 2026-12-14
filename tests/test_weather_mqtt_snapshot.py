from datetime import datetime, timezone

import pytest

from home_display.weather_mqtt_snapshot import build_snapshot


NOW = datetime.fromtimestamp(1894708860, timezone.utc)


def status():
    return {
        'settings': {'timezone': 'Etc/UTC'},
        'fetched_at': '2030-01-15T12:00:00+00:00',
        'expires_at': '2030-01-15T12:45:00+00:00',
        'fetched_time_trusted': True,
        'forecast': {
            'provider': 'open-meteo', 'timezone': 'Etc/UTC',
            'current': {'valid_at': '2030-01-15T11:55:00+00:00', 'temperature_c': 3.5, 'icon': 'cloud'},
            'daily': [{'date': '2030-01-15', 'min_c': -1.5, 'max_c': 7.0}],
        },
    }


def snapshot(data=None, now=NOW, trusted=True):
    return build_snapshot(status() if data is None else data, location_id='demo-site',
                          publisher_id='demo-server', revision=42, now=now, clock_trusted=trusted)


def test_synthetic_snapshot_and_original_expiry():
    result = snapshot()
    assert result == {
        'version': 1, 'location_id': 'demo-site', 'publisher_id': 'demo-server', 'revision': '42',
        'received_at': 1894708800, 'timezone': 'Etc/UTC',
        'current': {'temperature_c': 4, 'valid_at': 1894708500, 'expires_at': 1894711200, 'icon': 'cloud'},
        'today': {'date': '2030-01-15', 'min_c': -2, 'max_c': 7, 'expires_at': 1894711500},
        'source': 'open-meteo',
    }


@pytest.mark.parametrize(('value', 'expected'), [
    (0.5, 1), (-0.5, -1), (1.5, 2), (-1.5, -2), (2.5, 3), (-2.5, -3),
    (99.5, None), (-99.5, None), (None, None),
])
def test_temperature_rounding(value, expected):
    data = status()
    data['forecast']['current']['temperature_c'] = value
    assert snapshot(data)['current']['temperature_c'] == expected


def test_components_expire_independently_at_their_boundaries():
    data = status()
    at_current_expiry = datetime.fromtimestamp(1894711200, timezone.utc)
    result = snapshot(data, at_current_expiry)
    assert result['current'] is None
    assert result['today']['min_c'] == -2
    at_cache_expiry = datetime.fromtimestamp(1894711500, timezone.utc)
    assert snapshot(data, at_cache_expiry)['today'] is None


def test_fractional_expiry_never_emits_an_already_expired_component():
    data = status()
    data['expires_at'] = '2030-01-15T12:45:00.800000+00:00'
    now = datetime.fromisoformat('2030-01-15T12:45:00.500000+00:00')
    assert snapshot(data, now)['today'] is None


def test_expiry_in_same_wire_second_as_receipt_is_not_a_valid_component():
    data = status()
    data['fetched_at'] = '2030-01-15T12:00:00.100000+00:00'
    data['expires_at'] = '2030-01-15T12:00:00.900000+00:00'
    now = datetime.fromisoformat('2030-01-15T12:00:00.500000+00:00')
    result = snapshot(data, now)
    assert result['current'] is None
    assert result['today'] is None


def test_untrusted_or_future_clock_never_asserts_freshness():
    assert snapshot(trusted=False)['current'] is None
    assert snapshot(trusted=False)['today'] is None
    before_fetch = datetime.fromtimestamp(1894708499, timezone.utc)
    assert snapshot(now=before_fetch)['current'] is None
    assert snapshot(now=before_fetch)['today'] is None


def test_untrusted_time_at_acquisition_cannot_become_fresh_after_sync():
    data = status()
    data['fetched_time_trusted'] = False
    result = snapshot(data, trusted=True)
    assert result['current'] is None
    assert result['today'] is None
    assert result['received_at'] is None


def test_daily_deadline_uses_local_midnight_with_dst():
    data = status()
    data['settings']['timezone'] = data['forecast']['timezone'] = 'Europe/Berlin'
    data['fetched_at'] = '2030-03-31T00:00:00+00:00'
    data['expires_at'] = '2030-04-02T00:00:00+00:00'
    data['forecast']['current']['valid_at'] = data['fetched_at']
    data['forecast']['daily'] = [{'date': '2030-03-31', 'min_c': 1, 'max_c': 8}]
    result = snapshot(data, datetime(2030, 3, 31, 12, tzinfo=timezone.utc))
    assert result['today']['expires_at'] == int(datetime(2030, 3, 31, 22, tzinfo=timezone.utc).timestamp())


def test_mismatched_location_timezone_rejected():
    data = status()
    data['forecast']['timezone'] = 'Europe/Berlin'
    with pytest.raises(ValueError):
        snapshot(data)


def test_configured_source_must_match_forecast():
    with pytest.raises(ValueError):
        build_snapshot(status(), location_id='demo-site', publisher_id='demo-server', revision=42,
                       now=NOW, clock_trusted=True, source='different-provider')


def test_missing_forecast_produces_explicit_clear_snapshot():
    result = build_snapshot({'settings': {'timezone': 'Etc/UTC'}, 'forecast': None},
                            location_id='demo-site', publisher_id='demo-server', revision=43,
                            now=NOW, clock_trusted=True, source='open-meteo')
    assert result == {'version': 1, 'location_id': 'demo-site', 'publisher_id': 'demo-server',
                      'revision': '43', 'received_at': None, 'timezone': 'Etc/UTC',
                      'current': None, 'today': None, 'source': 'open-meteo'}
