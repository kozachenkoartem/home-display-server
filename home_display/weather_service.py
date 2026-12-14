"""Фоновое получение прогноза и локальный атомарный кэш."""

from datetime import date, datetime, time as datetime_time, timedelta, timezone
from email.utils import parsedate_to_datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
from urllib.error import HTTPError
from uuid import uuid4
from zoneinfo import ZoneInfo

from .weather_provider import CURRENT_MAX_AGE, Forecast, OpenMeteoProvider, WeatherSettings
from .weather_binding import binding_matches, publication_lease

MANUAL_INTERVAL_SECONDS = 60
MAX_BACKOFF_SECONDS = 1800
MAX_SERVER_RETRY_SECONDS = 365 * 24 * 60 * 60
MAX_STATE_BYTES = 2 * 1024 * 1024
STARTUP_DELAY_SECONDS = 60
FUTURE_TOLERANCE_SECONDS = 300
MAX_FETCH_CLOCK_STEP_SECONDS = 2
EXPIRY_MARKER_VERSION = 1


def data_dir():
    return Path(os.environ.get('HOME_DISPLAY_WEATHER_DIR', Path.home() / '.local/share/home-display-server/weather'))


def _utcnow():
    return datetime.now(timezone.utc)


def _parse_utc(value):
    if not isinstance(value, str):
        raise ValueError('Некорректное время')
    parsed = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
    if parsed.tzinfo is None:
        raise ValueError('Время без часового пояса')
    return parsed.astimezone(timezone.utc)


def _identity(settings):
    values = {key: getattr(settings, key) for key in ('provider', 'latitude', 'longitude', 'timezone', 'model')}
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _location_identity(settings):
    values = {key: getattr(settings, key) for key in ('latitude', 'longitude', 'timezone')}
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class WeatherService:
    def __init__(self, directory=None, provider=None, clock=_utcnow, monotonic=time.monotonic, clock_trust=None):
        self.directory = Path(directory) if directory is not None else data_dir()
        self.path = self.directory / 'weather-state.json'
        self.binding_marker = self.directory / 'binding.pending'
        self.binding_valid = not self.binding_marker.exists()
        self.provider = provider or OpenMeteoProvider()
        self.clock = clock
        self.monotonic = monotonic
        self.clock_trust = clock_trust
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.thread = None
        self.process_lock = None
        self.settings = None
        self.cache = None
        self.generation = 0
        self.binding_generation = uuid4().hex
        self.binding_persisted = False
        self.last_error = None
        self.request_count = 0
        self.failures = 0
        self.running_request = False
        self.expired_markers = set()
        self.expired_observed = set()
        self.next_allowed = self.clock() + timedelta(seconds=STARTUP_DELAY_SECONDS)
        self.next_scheduled = self.next_allowed
        self._load()
        monotonic_now = self.monotonic()
        self.allowed_mono = monotonic_now + max(0, (self.next_allowed - self.clock()).total_seconds())
        self.scheduled_mono = monotonic_now + max(0, (self.next_scheduled - self.clock()).total_seconds())

    def _load(self):
        try:
            data = self.path.read_bytes()
            if len(data) > MAX_STATE_BYTES:
                raise ValueError('Слишком большой файл')
            state = json.loads(data)
            binding_generation = state.get('binding_generation')
            if binding_generation is not None:
                if not isinstance(binding_generation, str) or len(binding_generation) != 32:
                    raise ValueError('Некорректная привязка погоды')
                int(binding_generation, 16)
                self.binding_generation = binding_generation
                self.binding_persisted = True
            settings = WeatherSettings.model_validate(state['settings'])
            self.settings = settings
            saved_allowed = state.get('next_allowed')
            if saved_allowed:
                self.next_allowed = max(self.next_allowed, _parse_utc(saved_allowed))
            cache = state.get('cache')
            if cache is not None:
                try:
                    self._validate_cache(cache, settings)
                except (ValueError, KeyError, TypeError):
                    self.last_error = 'Сохранённый кэш погоды повреждён'
                    cache = None
            self.cache = cache
            if cache:
                self.next_scheduled = max(self.next_allowed, _parse_utc(cache['fetched_at']) + timedelta(minutes=settings.interval_minutes))
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError, OSError):
            self.last_error = 'Не удалось прочитать сохранённые настройки или кэш'

    @staticmethod
    def _validate_cache(cache, settings):
        if not isinstance(cache, dict) or not isinstance(cache.get('forecast'), dict):
            raise ValueError('Некорректный кэш')
        if cache.get('identity') != _identity(settings):
            raise ValueError('Кэш относится к другой точке')
        if type(cache.get('fetched_time_trusted', False)) is not bool:
            raise ValueError('Некорректный признак времени')
        forecast = cache['forecast']
        validated = Forecast.model_validate(forecast)
        if validated.provider != settings.provider or validated.model != settings.model or validated.timezone != settings.timezone:
            raise ValueError('Кэш относится к другой конфигурации')
        if _parse_utc(cache['expires_at']) <= _parse_utc(cache['fetched_at']):
            raise ValueError('Некорректный срок свежести')
        cache['forecast'] = validated.model_dump(mode='json')

    def _write(self, settings, cache, next_allowed, binding_generation=None):
        data = json.dumps({'settings': settings.model_dump(), 'cache': cache,
                           'next_allowed': next_allowed.isoformat(),
                           'binding_generation': binding_generation or self.binding_generation},
                          ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(data) > MAX_STATE_BYTES:
            raise ValueError('Слишком большой кэш')
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as out:
                temp = out.name
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, self.path)
            self._sync_directory()
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)

    def _sync_directory(self):
        descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def start(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = (self.directory / 'worker.lock').open('a+b')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise RuntimeError('Каталог погоды уже занят другим процессом')
        self.process_lock = lock
        with self.lock:
            self.settings = None
            self.cache = None
            self.last_error = None
            self.next_allowed = self.clock() + timedelta(seconds=STARTUP_DELAY_SECONDS)
            self.next_scheduled = self.next_allowed
            self._load()
            monotonic_now = self.monotonic()
            self.allowed_mono = monotonic_now + max(0, (self.next_allowed - self.clock()).total_seconds())
            self.scheduled_mono = monotonic_now + max(0, (self.next_scheduled - self.clock()).total_seconds())
        try:
            if self.settings is not None and not self.binding_persisted and self.binding_valid:
                scheduled, scheduled_mono = self.next_scheduled, self.scheduled_mono
                self.configure(self.settings)
                with self.lock:
                    self.next_scheduled, self.scheduled_mono = scheduled, scheduled_mono
                self.wake.clear()
        except Exception:
            self.process_lock.close()
            self.process_lock = None
            raise
        self.thread = threading.Thread(target=self._worker, name='weather', daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=HTTP_SHUTDOWN_TIMEOUT)
            if self.thread.is_alive():
                return
        if self.process_lock:
            self.process_lock.close()
            self.process_lock = None

    def configure(self, settings):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with publication_lease(self.directory), self.lock:
            if not self.binding_valid or self.binding_marker.exists():
                self.binding_valid = False
                raise RuntimeError('Состояние привязки требует восстановления')
            previous_generation = self.binding_generation if self.binding_persisted else None
            if self.path.exists() and (self.settings is None or not binding_matches(
                    self.directory, previous_generation, self.settings.model_dump())):
                raise RuntimeError('Настройки погоды были изменены другим процессом')
            now = self.clock()
            same_location = self.settings and all(getattr(self.settings, key) == getattr(settings, key)
                for key in ('provider', 'latitude', 'longitude', 'timezone', 'model'))
            cache = self.cache if same_location else None
            binding_generation = self.binding_generation if same_location else uuid4().hex
            try:
                with self.binding_marker.open('xb') as marker:
                    marker.flush()
                    os.fsync(marker.fileno())
                self._sync_directory()
                self._write(settings, cache, self.next_allowed, binding_generation)
                self.settings, self.cache = settings, cache
                self.binding_generation = binding_generation
                self.binding_persisted = True
                self.generation += 1
                self.last_error = None
                self.next_scheduled = max(now, self.next_allowed)
                self.scheduled_mono = max(self.monotonic(), self.allowed_mono)
                self.binding_marker.unlink()
                self._sync_directory()
            except Exception:
                self.binding_valid = False
                raise
        self.wake.set()

    def refresh(self):
        with self.lock:
            if not self.settings:
                return False, 'Сначала задайте настройки погоды'
            if self.running_request:
                return False, 'Обновление уже выполняется'
            remaining = max(0, math.ceil(self.allowed_mono - self.monotonic()))
            if remaining:
                return False, f'Следующий запрос возможен через {remaining} с'
            self.next_scheduled = self.clock()
            self.scheduled_mono = self.monotonic()
        self.wake.set()
        return True, 'Обновление запланировано'

    def _worker(self):
        while not self.stopping.is_set():
            with self.lock:
                delay = (max(0, max(self.scheduled_mono, self.allowed_mono) - self.monotonic())
                         if self.settings and self.binding_valid and not self.binding_marker.exists() else None)
            if self.wake.wait(timeout=delay):
                self.wake.clear()
                continue
            if self.stopping.is_set():
                break
            self._attempt()
        if self.process_lock:
            self.process_lock.close()
            self.process_lock = None

    def _attempt(self):
        with self.lock:
            if (not self.settings or not self.binding_valid or self.binding_marker.exists()
                    or self.running_request or self.monotonic() < self.allowed_mono):
                return
            settings, generation = self.settings, self.generation
            self.running_request = True
            self.request_count += 1
            self.next_allowed = self.clock() + timedelta(seconds=MANUAL_INTERVAL_SECONDS)
            self.allowed_mono = self.monotonic() + MANUAL_INTERVAL_SECONDS
        try:
            before_fetch = self.clock()
            before_mono = self.monotonic()
            time_trusted = self._clock_trusted()
            forecast = self.provider.fetch(settings)
            fetched = self.clock()
            elapsed = self.monotonic() - before_mono
            time_trusted = (time_trusted and self._clock_trusted() and elapsed >= 0
                            and abs((fetched - before_fetch).total_seconds() - elapsed) <= MAX_FETCH_CLOCK_STEP_SECONDS)
            cache = {'identity': _identity(settings), 'forecast': forecast, 'fetched_at': fetched.isoformat(),
                     'expires_at': (fetched + timedelta(minutes=settings.interval_minutes * 3)).isoformat(),
                     'fetched_time_trusted': time_trusted}
            self._validate_cache(cache, settings)
            with publication_lease(self.directory), self.lock:
                if (generation != self.generation or self.stopping.is_set()
                        or not self.binding_valid or self.binding_marker.exists()
                        or not binding_matches(self.directory, self.binding_generation, self.settings.model_dump())):
                    return
                self._write(settings, cache, self.next_allowed)
                self.cache = cache
                self.failures = 0
                self.last_error = None
                self.next_scheduled = max(self.next_allowed, fetched + timedelta(minutes=settings.interval_minutes))
                self.scheduled_mono = max(self.allowed_mono, self.monotonic() + settings.interval_minutes * 60)
        except Exception as exc:
            with publication_lease(self.directory), self.lock:
                if (not self.settings or not self.binding_valid
                        or not binding_matches(self.directory, self.binding_generation, self.settings.model_dump())):
                    return
                changed = generation != self.generation
                retry_header = (exc.headers or {}).get('Retry-After') if isinstance(exc, HTTPError) else None
                if changed and not (isinstance(exc, HTTPError) and (exc.code == 429 or retry_header)):
                    return
                self.failures += 1
                delay = min(MAX_BACKOFF_SECONDS, MANUAL_INTERVAL_SECONDS * (2 ** min(self.failures - 1, 5)))
                if retry_header:
                    try:
                        try:
                            retry_seconds = int(retry_header)
                        except ValueError:
                            retry_seconds = (parsedate_to_datetime(retry_header) - self.clock()).total_seconds()
                        delay = max(delay, min(MAX_SERVER_RETRY_SECONDS, retry_seconds))
                    except (ValueError, TypeError, OverflowError):
                        pass
                self.next_allowed = max(self.next_allowed, self.clock() + timedelta(seconds=delay))
                self.allowed_mono = max(self.allowed_mono, self.monotonic() + delay)
                self.next_scheduled = self.next_allowed
                self.scheduled_mono = self.allowed_mono
                self.last_error = f'HTTP {exc.code}' if isinstance(exc, HTTPError) else 'Не удалось обновить прогноз'
                try:
                    if self.settings and self.binding_valid and not self.binding_marker.exists():
                        self._write(self.settings, self.cache, self.next_allowed)
                except (OSError, ValueError):
                    self.last_error = 'Не удалось сохранить данные погоды'
        finally:
            with self.lock:
                self.running_request = False
            self.wake.set()

    def _clock_trusted(self):
        try:
            return self.clock_trust is not None and self.clock_trust() is True
        except Exception:
            return False

    def _expiry_marker(self, cache, component, expired):
        identity = [EXPIRY_MARKER_VERSION, component, cache['identity'], cache['fetched_at'],
                    cache['expires_at'], cache['forecast']['current']['valid_at']]
        key = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
        name = f'weather-expired-{key}'
        if name in self.expired_markers:
            return True
        expired = expired or name in self.expired_observed
        if expired:
            self.expired_observed.add(name)
        directory = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                marker = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
            except FileNotFoundError:
                if not expired:
                    return False
                parent = os.open(self.directory.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(parent)
                finally:
                    os.close(parent)
                try:
                    marker = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                     0o600, dir_fd=directory)
                except FileExistsError:
                    marker = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                if not stat.S_ISREG(os.fstat(marker).st_mode) or not os.fstat(marker).st_nlink:
                    raise OSError('Некорректный маркер истечения')
                os.fsync(marker)
            finally:
                os.close(marker)
            os.fsync(directory)
            self.expired_markers.add(name)
            return True
        finally:
            os.close(directory)

    def status(self):
        clock_trusted = self._clock_trusted()
        with self.lock:
            now = self.clock()
            settings = self.settings.model_dump() if self.settings else None
            cache = json.loads(json.dumps(self.cache)) if self.cache else None
            binding_generation = self.binding_generation
            binding_valid = self.binding_valid and self.binding_persisted
            location_fingerprint = _location_identity(self.settings) if self.settings else None
            error, count, pending = self.last_error, self.request_count, self.running_request
            wait = max(0, math.ceil(self.allowed_mono - self.monotonic()))
            if settings and cache:
                fetched, expires = _parse_utc(cache['fetched_at']), _parse_utc(cache['expires_at'])
                valid = _parse_utc(cache['forecast']['current']['valid_at'])
                tolerance = timedelta(seconds=FUTURE_TOLERANCE_SECONDS)
                forecast_unknown = (not clock_trusted or cache.get('fetched_time_trusted') is not True
                                    or now.year < 2020 or fetched > now + tolerance)
                current_unknown = (forecast_unknown or valid > now + tolerance or valid > fetched + tolerance)
                forecast_expired = not forecast_unknown and now >= expires
                current_expired = (not current_unknown and
                                   (now >= expires or now >= valid + CURRENT_MAX_AGE))
                def component_state(component, unknown, expired):
                    nonlocal error
                    try:
                        if self._expiry_marker(cache, component, expired):
                            return 'stale'
                    except OSError:
                        error = 'Не удалось сохранить или проверить срок свежести погоды'
                        return 'time_unknown'
                    return 'time_unknown' if unknown else 'fresh'
                current_state = component_state('current', current_unknown, current_expired)
                forecast_state = component_state('forecast', forecast_unknown, forecast_expired)
                zone = ZoneInfo(settings['timezone'])
                today = now.astimezone(zone).date().isoformat()
                days = cache['forecast']['daily']
                day_states, day_ends = {}, {}
                for day in days:
                    day_date = date.fromisoformat(day['date'])
                    try:
                        midnight = datetime.combine(day_date + timedelta(days=1), datetime_time.min, tzinfo=zone)
                    except OverflowError:
                        day_states[day['date']] = 'time_unknown'
                        error = 'Не удалось определить срок суточного прогноза'
                        continue
                    day_end = min(midnight.replace(fold=fold).astimezone(timezone.utc) for fold in (0, 1))
                    day_ends[day['date']] = day_end
                    day_states[day['date']] = component_state('today:' + day['date'],
                                                             forecast_unknown,
                                                             not forecast_unknown and now >= day_end)
        if not settings or not cache:
            local = now.astimezone(ZoneInfo(settings['timezone'])) if settings else None
            return {'settings': settings, 'forecast': None, 'state': 'unavailable', 'last_error': error,
                    'current_state': 'unavailable', 'forecast_state': 'unavailable',
                    'binding_generation': binding_generation,
                    'binding_valid': binding_valid,
                    'location_fingerprint': location_fingerprint,
                    'local_date': local.date().isoformat() if local else None,
                    'local_time': local.strftime('%H:%M') if local else None,
                    'request_count': count, 'refresh_wait_seconds': wait, 'updating': pending}
        today_state = day_states.get(today, 'unavailable')
        if forecast_state != 'fresh':
            today_state = forecast_state
        current_day = next((item for item in days if item['date'] == today and today_state == 'fresh'), None)
        upcoming_days = [item for item in days if item['date'] >= today and day_states[item['date']] == 'fresh']
        future_hours = [item for item in cache['forecast']['hourly']
                        if _parse_utc(item['valid_at']) >= now and
                        day_states.get(_parse_utc(item['valid_at']).astimezone(zone).date().isoformat(), 'fresh') == 'fresh']
        return {'settings': settings, 'forecast': cache['forecast'], 'today': current_day, 'upcoming_days': upcoming_days,
                'binding_generation': binding_generation,
                'binding_valid': binding_valid,
                'location_fingerprint': location_fingerprint,
                'upcoming_hours': future_hours, 'state': current_state,
                'current_state': current_state, 'forecast_state': forecast_state, 'today_state': today_state,
                'current_remaining_seconds': max(0, int((min(expires, valid + CURRENT_MAX_AGE) - now).total_seconds()))
                    if current_state == 'fresh' else None,
                'forecast_remaining_seconds': max(0, int((expires - now).total_seconds()))
                    if forecast_state == 'fresh' else None,
                'today_remaining_seconds': max(0, int((min(expires, day_ends[today]) - now).total_seconds()))
                    if today_state == 'fresh' else None,
                'fetched_at': cache['fetched_at'], 'expires_at': cache['expires_at'],
                'fetched_time_trusted': cache.get('fetched_time_trusted', False),
                'age_seconds': None if current_unknown else max(0, int((now - fetched).total_seconds())),
                'local_date': today, 'local_time': now.astimezone(zone).strftime('%H:%M'),
                'last_error': error, 'request_count': count, 'refresh_wait_seconds': wait, 'updating': pending}


HTTP_SHUTDOWN_TIMEOUT = 15
