"""Независимая модель погоды и адаптер Open-Meteo."""

from abc import ABC, abstractmethod
from datetime import date, datetime, time, timedelta, timezone
import json
import math
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, model_validator
from typing import Literal

FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'
MAX_RESPONSE_BYTES = 1024 * 1024
HTTP_TIMEOUT_SECONDS = 12
CURRENT_MAX_AGE = timedelta(minutes=45)


class WeatherSettings(BaseModel):
    provider: Literal['open-meteo'] = 'open-meteo'
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    timezone: str = Field(min_length=1, max_length=100)
    model: Literal['best_match', 'dwd_icon_seamless', 'ecmwf_ifs'] = 'best_match'
    interval_minutes: int = Field(default=15, ge=5, le=1440)

    @model_validator(mode='after')
    def valid_timezone(self):
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError('Неизвестный часовой пояс') from exc
        return self


class CurrentWeather(BaseModel):
    valid_at: datetime
    temperature_c: float | None = Field(ge=-99, le=99, allow_inf_nan=False)
    feels_like_c: float | None = Field(ge=-150, le=150, allow_inf_nan=False)
    weather_code: int | None = Field(ge=0, le=999)
    icon: Literal['sun', 'partly_cloudy', 'cloud', 'rain', 'snow', 'fog', 'storm'] | None
    wind_m_s: float | None = Field(ge=0, le=200, allow_inf_nan=False)
    pressure_hpa: float | None = Field(ge=0, le=1200, allow_inf_nan=False)

    @model_validator(mode='after')
    def aware_time(self):
        if self.valid_at.tzinfo is None or self.valid_at.utcoffset() is None:
            raise ValueError('Время без часового пояса')
        return self


class HourWeather(BaseModel):
    valid_at: datetime
    temperature_c: float | None = Field(ge=-99, le=99, allow_inf_nan=False)
    weather_code: int | None = Field(ge=0, le=999)
    icon: Literal['sun', 'partly_cloudy', 'cloud', 'rain', 'snow', 'fog', 'storm'] | None
    precipitation_probability: float | None = Field(ge=0, le=100, allow_inf_nan=False)

    @model_validator(mode='after')
    def valid_values(self):
        if self.valid_at.tzinfo is None or self.valid_at.utcoffset() is None:
            raise ValueError('Время без часового пояса')
        return self


class DayWeather(BaseModel):
    date: date
    min_c: float | None = Field(ge=-99, le=99, allow_inf_nan=False)
    max_c: float | None = Field(ge=-99, le=99, allow_inf_nan=False)
    weather_code: int | None = Field(ge=0, le=999)
    icon: Literal['sun', 'partly_cloudy', 'cloud', 'rain', 'snow', 'fog', 'storm'] | None
    precipitation_probability: float | None = Field(ge=0, le=100, allow_inf_nan=False)
    sunrise: datetime | None
    sunset: datetime | None

    @model_validator(mode='after')
    def valid_values(self):
        if self.min_c is not None and self.max_c is not None and self.min_c > self.max_c:
            raise ValueError('Некорректный диапазон температуры')
        for value in (self.sunrise, self.sunset):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError('Время без часового пояса')
        return self


class Forecast(BaseModel):
    provider: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=80)
    timezone: str
    model_generated_at: datetime | None = None
    current: CurrentWeather
    hourly: list[HourWeather] = Field(min_length=1, max_length=400)
    daily: list[DayWeather] = Field(min_length=1, max_length=7)

    @model_validator(mode='after')
    def ordered_values(self):
        if self.model_generated_at is not None and (self.model_generated_at.tzinfo is None or self.model_generated_at.utcoffset() is None):
            raise ValueError('Время модели без часового пояса')
        if any(a.valid_at >= b.valid_at for a, b in zip(self.hourly, self.hourly[1:])):
            raise ValueError('Некорректный порядок почасового прогноза')
        if any(a.date >= b.date for a, b in zip(self.daily, self.daily[1:])):
            raise ValueError('Некорректный порядок дневного прогноза')
        return self


class WeatherProvider(ABC):
    @abstractmethod
    def fetch(self, settings: WeatherSettings) -> dict:
        """Возвращает нормализованный прогноз или вызывает исключение."""


def icon_for_code(code):
    if code == 0:
        return 'sun'
    if code in (1, 2):
        return 'partly_cloudy'
    if code == 3:
        return 'cloud'
    if code in (45, 48):
        return 'fog'
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return 'rain'
    if code in (71, 73, 75, 77, 85, 86):
        return 'snow'
    if code in (95, 96, 97, 99):
        return 'storm'
    return None


def _number(value, minimum=None, maximum=None):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Некорректное числовое значение')
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise ValueError('Значение вне допустимого диапазона')
    return value


def _code(value):
    result = _number(value, 0, 999)
    if result is not None and int(result) != result:
        raise ValueError('Некорректный погодный код')
    return int(result) if result is not None else None


def _array(section, name, size):
    result = section.get(name)
    if not isinstance(result, list) or len(result) != size:
        raise ValueError('Неполный ряд прогноза')
    return result


def _valid_time(value, fixed_offset):
    if not isinstance(value, str):
        raise ValueError('Некорректное время прогноза')
    parsed = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=fixed_offset)
    return parsed.astimezone(timezone.utc).isoformat()


def _time_or_none(value, fixed_offset):
    return None if value is None else _valid_time(value, fixed_offset)


class OpenMeteoProvider(WeatherProvider):
    def fetch(self, settings):
        params = {
            'latitude': settings.latitude, 'longitude': settings.longitude, 'timezone': settings.timezone,
            'models': settings.model, 'forecast_days': 7, 'wind_speed_unit': 'ms',
            'current': 'temperature_2m,apparent_temperature,weather_code,wind_speed_10m,pressure_msl',
            'hourly': 'temperature_2m,weather_code,precipitation_probability',
            'daily': 'temperature_2m_min,temperature_2m_max,weather_code,precipitation_probability_max,sunrise,sunset',
        }
        with urlopen(FORECAST_URL + '?' + urlencode(params), timeout=HTTP_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError('Слишком большой ответ погоды')
        data = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Недопустимое число')))
        return normalize_open_meteo(data, settings)


def normalize_open_meteo(data, settings):
    expected_units = {
        'current_units': {'temperature_2m': '°C', 'apparent_temperature': '°C', 'weather_code': 'wmo code',
                          'wind_speed_10m': 'm/s', 'pressure_msl': 'hPa'},
        'hourly_units': {'temperature_2m': '°C', 'weather_code': 'wmo code', 'precipitation_probability': '%'},
        'daily_units': {'temperature_2m_min': '°C', 'temperature_2m_max': '°C', 'weather_code': 'wmo code',
                        'precipitation_probability_max': '%', 'sunrise': 'iso8601', 'sunset': 'iso8601'},
    }
    if any(data.get(section, {}).get(name) != expected for section, units in expected_units.items()
           for name, expected in units.items()):
        raise ValueError('Некорректные единицы прогноза')
    offset = _number(data['utc_offset_seconds'], -86400, 86400)
    if offset is None or int(offset) != offset:
        raise ValueError('Некорректный часовой пояс ответа')
    fixed_offset = timezone(timedelta(seconds=offset))
    zone = ZoneInfo(settings.timezone)
    current = data['current']
    code = _code(current.get('weather_code'))
    now = {
        'valid_at': _valid_time(current['time'], fixed_offset),
        'temperature_c': _number(current.get('temperature_2m'), -99, 99),
        'feels_like_c': _number(current.get('apparent_temperature'), -150, 150),
        'weather_code': code, 'icon': icon_for_code(code),
        'wind_m_s': _number(current.get('wind_speed_10m'), 0, 200),
        'pressure_hpa': _number(current.get('pressure_msl'), 0, 1200),
    }
    hourly = data['hourly']
    hours = _array(hourly, 'time', len(hourly['time']))
    if not hours or len(hours) > 400:
        raise ValueError('Некорректный почасовой прогноз')
    temperatures = _array(hourly, 'temperature_2m', len(hours))
    codes = _array(hourly, 'weather_code', len(hours))
    probabilities = _array(hourly, 'precipitation_probability', len(hours))
    normalized_hours = []
    for i, value in enumerate(hours):
        item_code = _code(codes[i])
        normalized_hours.append({'valid_at': _valid_time(value, fixed_offset),
                                 'temperature_c': _number(temperatures[i], -99, 99),
                                 'weather_code': item_code, 'icon': icon_for_code(item_code),
                                 'precipitation_probability': _number(probabilities[i], 0, 100)})
    daily = data['daily']
    days = _array(daily, 'time', len(daily['time']))
    if not days or len(days) > 7:
        raise ValueError('Некорректный суточный прогноз')
    names = ('temperature_2m_min', 'temperature_2m_max', 'weather_code',
             'precipitation_probability_max', 'sunrise', 'sunset')
    arrays = {name: _array(daily, name, len(days)) for name in names}
    normalized_days = []
    for i, value in enumerate(days):
        day = date.fromisoformat(value)
        start = datetime.combine(day, time.min, tzinfo=zone)
        end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
        offset_valid = start.utcoffset() == fixed_offset.utcoffset(None) == end.utcoffset()
        item_code = _code(arrays['weather_code'][i]) if offset_valid else None
        normalized_days.append({
            'date': day.isoformat(),
            'min_c': _number(arrays['temperature_2m_min'][i], -99, 99) if offset_valid else None,
            'max_c': _number(arrays['temperature_2m_max'][i], -99, 99) if offset_valid else None,
            'weather_code': item_code, 'icon': icon_for_code(item_code),
            'precipitation_probability': _number(arrays['precipitation_probability_max'][i], 0, 100) if offset_valid else None,
            'sunrise': _time_or_none(arrays['sunrise'][i], fixed_offset) if offset_valid else None,
            'sunset': _time_or_none(arrays['sunset'][i], fixed_offset) if offset_valid else None,
        })
    return Forecast.model_validate({'provider': 'open-meteo', 'model': settings.model, 'timezone': settings.timezone,
                                    'current': now, 'hourly': normalized_hours, 'daily': normalized_days}).model_dump(mode='json')
