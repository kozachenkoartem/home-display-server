import subprocess
from types import SimpleNamespace

import pytest

from home_display.clock_trust import system_clock_synchronized


@pytest.mark.parametrize(('returncode', 'output', 'expected'), [
    (0, 'yes\n', True), (0, 'no\n', False), (0, 'true\n', False), (1, 'yes\n', False),
])
def test_system_clock_requires_successful_affirmative_sync_status(monkeypatch, returncode, output, expected):
    monkeypatch.setattr(subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=returncode, stdout=output))
    assert system_clock_synchronized() is expected


def test_system_clock_query_failure_is_untrusted(monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired('timedatectl', 2)
    monkeypatch.setattr(subprocess, 'run', fail)
    assert system_clock_synchronized() is False
