"""Межпроцессная сериализация смены точки и публикации."""

from contextlib import contextmanager
import fcntl
import json
from pathlib import Path

MAX_WEATHER_STATE_BYTES = 2 * 1024 * 1024


@contextmanager
def publication_lease(directory):
    with (Path(directory) / 'publication.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def binding_matches(directory, generation, settings):
    directory = Path(directory)
    try:
        if (directory / 'binding.pending').exists():
            return False
        with (directory / 'weather-state.json').open('rb') as file:
            data = file.read(MAX_WEATHER_STATE_BYTES + 1)
        if len(data) > MAX_WEATHER_STATE_BYTES:
            return False
        state = json.loads(data)
        return state.get('binding_generation') == generation and state.get('settings') == settings
    except (OSError, ValueError, TypeError, AttributeError):
        return False
