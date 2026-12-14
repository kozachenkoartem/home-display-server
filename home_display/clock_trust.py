"""Проверка синхронизации системного времени для погодной публикации."""

import subprocess


CLOCK_QUERY_TIMEOUT_SECONDS = 2


def system_clock_synchronized():
    try:
        result = subprocess.run(
            ['timedatectl', 'show', '--property=NTPSynchronized', '--value'],
            capture_output=True, text=True, timeout=CLOCK_QUERY_TIMEOUT_SECONDS, check=False,
        )
        return result.returncode == 0 and result.stdout.strip() == 'yes'
    except (OSError, subprocess.SubprocessError):
        return False
