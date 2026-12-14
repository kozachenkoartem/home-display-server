"""Формирование синтетически согласованного снимка погоды для MQTT."""

from datetime import datetime, time, timedelta, timezone
import math
import re
from zoneinfo import ZoneInfo

from .weather_provider import CURRENT_MAX_AGE

FUTURE_TOLERANCE = timedelta(minutes=5)
MAX_UNIX_TIME = 4102444799
MAX_REVISION = (1 << 64) - 1
IDENTIFIER = re.compile(r'[a-z0-9][a-z0-9_-]{0,31}\Z')
ICONS = frozenset(('sun', 'partly_cloudy', 'cloud', 'rain', 'snow', 'fog', 'storm'))


def _time(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError('Время без часового пояса')
    result = result.astimezone(timezone.utc)
    if not 0 <= result.timestamp() <= MAX_UNIX_TIME:
        raise ValueError('Время вне диапазона протокола')
    return result


def _seconds(value):
    result = int(value.timestamp())
    if not 0 <= result <= MAX_UNIX_TIME:
        raise ValueError('Время вне диапазона протокола')
    return result


def _temperature(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Некорректная температура')
    rounded = math.floor(abs(value) + 0.5)
    if rounded > 99:
        return None
    return -rounded if value < 0 else rounded


def proven_expiry(status, now, clock_trusted):
    if (clock_trusted is not True or status.get('fetched_time_trusted') is not True
            or status.get('forecast') is None):
        return False, False
    fetched = _time(status['fetched_at'])
    if fetched > now + FUTURE_TOLERANCE:
        return False, False
    cache_expired = now.timestamp() >= _seconds(_time(status['expires_at']))
    valid = _time(status['forecast']['current']['valid_at'])
    current_expired = (valid <= now + FUTURE_TOLERANCE and valid <= fetched + FUTURE_TOLERANCE
                       and now.timestamp() >= _seconds(valid + CURRENT_MAX_AGE))
    return cache_expired or current_expired, cache_expired


def build_snapshot(status, *, location_id, publisher_id, revision, now, clock_trusted, source=None):
    """Строит снимок без координат; вызывающий код отвечает за доверие времени."""
    if not all(isinstance(item, str) and IDENTIFIER.fullmatch(item) for item in (location_id, publisher_id)):
        raise ValueError('Некорректная идентичность')
    if type(revision) is not int or not 1 <= revision <= MAX_REVISION:
        raise ValueError('Некорректная ревизия')
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('Время без часового пояса')
    now = now.astimezone(timezone.utc)
    forecast, settings = status['forecast'], status['settings']
    if forecast is None:
        if not isinstance(source, str) or not IDENTIFIER.fullmatch(source):
            raise ValueError('Некорректный источник прогноза')
        zone_name = settings['timezone'] if settings else None
        if zone_name is not None:
            if len(zone_name.encode('utf-8')) > 64:
                raise ValueError('Некорректный часовой пояс')
            ZoneInfo(zone_name)
        return {'version': 1, 'location_id': location_id, 'publisher_id': publisher_id,
                'revision': str(revision), 'received_at': None, 'timezone': zone_name,
                'current': None, 'today': None, 'source': source}
    zone_name = settings['timezone']
    if forecast['timezone'] != zone_name or len(zone_name.encode('utf-8')) > 64:
        raise ValueError('Несовместимый часовой пояс прогноза')
    zone = ZoneInfo(zone_name)
    forecast_source = forecast['provider']
    if source is not None and source != forecast_source:
        raise ValueError('Несовместимый источник прогноза')
    source = forecast_source
    if not isinstance(source, str) or not IDENTIFIER.fullmatch(source):
        raise ValueError('Некорректный источник прогноза')
    fetched = _time(status['fetched_at'])
    cache_expiry = _time(status['expires_at'])
    if cache_expiry <= fetched:
        raise ValueError('Некорректный срок кэша')
    result = {'version': 1, 'location_id': location_id, 'publisher_id': publisher_id,
              'revision': str(revision), 'received_at': _seconds(fetched), 'timezone': zone_name,
              'current': None, 'today': None, 'source': source}
    if status.get('fetched_time_trusted') is not True:
        result['received_at'] = None
        return result
    if clock_trusted is not True or fetched > now + FUTURE_TOLERANCE:
        return result

    current = forecast['current']
    valid = _time(current['valid_at'])
    expiry = min(cache_expiry, valid + CURRENT_MAX_AGE)
    temperature = _temperature(current['temperature_c'])
    icon = current['icon']
    if icon is not None and icon not in ICONS:
        raise ValueError('Некорректная пиктограмма')
    if (valid <= now + FUTURE_TOLERANCE and valid <= fetched + FUTURE_TOLERANCE
            and now.timestamp() < _seconds(expiry) and _seconds(expiry) > _seconds(fetched)
            and (temperature is not None or icon is not None)):
        result['current'] = {'temperature_c': temperature, 'valid_at': _seconds(valid),
                             'expires_at': _seconds(expiry), 'icon': icon}

    local_date = now.astimezone(zone).date()
    day = next((item for item in forecast['daily'] if item['date'] == local_date.isoformat()), None)
    if day is not None:
        minimum, maximum = _temperature(day['min_c']), _temperature(day['max_c'])
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError('Некорректный диапазон температуры')
        midnight = datetime.combine(local_date + timedelta(days=1), time.min, tzinfo=zone)
        next_day = min(midnight.replace(fold=fold).astimezone(timezone.utc) for fold in (0, 1))
        expiry = min(cache_expiry, next_day)
        if (now.timestamp() < _seconds(expiry) and _seconds(expiry) > _seconds(fetched)
                and (minimum is not None or maximum is not None)):
            result['today'] = {'date': local_date.isoformat(), 'min_c': minimum, 'max_c': maximum,
                               'expires_at': _seconds(expiry)}
    return result
