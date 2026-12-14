import json
import threading

import pytest

from home_display.weather_mqtt_outbox import Outbox, OutboxError


BINDING = 'a' * 64


def test_outbox_requires_explicit_initialization_and_reuses_identical_payload(tmp_path):
    with pytest.raises(OutboxError):
        Outbox(tmp_path, BINDING)
    Outbox.initialize(tmp_path, BINDING)
    with Outbox(tmp_path, BINDING) as outbox:
        assert outbox.latest() is None
        first = outbox.prepare({'temperature': 4})
        assert json.loads(first) == {'revision': '1', 'temperature': 4}
        assert outbox.prepare({'temperature': 4}) == first
        second = outbox.prepare({'temperature': None})
        assert json.loads(second) == {'revision': '2', 'temperature': None}
    with Outbox(tmp_path, BINDING) as recovered:
        assert recovered.latest() == second
        assert recovered.prepare({'temperature': None}) == second
        assert json.loads(recovered.prepare({'temperature': 5}))['revision'] == '3'


def test_initialization_requires_preprovisioned_directory(tmp_path):
    with pytest.raises(OutboxError):
        Outbox.initialize(tmp_path / 'not-provisioned', BINDING)


def test_outbox_rejects_reinitialization_binding_change_and_corruption(tmp_path):
    Outbox.initialize(tmp_path, BINDING)
    with pytest.raises(OutboxError):
        Outbox.initialize(tmp_path, BINDING)
    with pytest.raises(OutboxError):
        Outbox(tmp_path, 'b' * 64)
    (tmp_path / 'outbox.json').write_text('{}')
    with pytest.raises(OutboxError):
        Outbox(tmp_path, BINDING)


def test_controlled_rebind_preserves_counter_and_quarantines_previous_payload(tmp_path):
    Outbox.initialize(tmp_path, BINDING)
    with Outbox(tmp_path, BINDING) as outbox:
        assert json.loads(outbox.prepare({'temperature': 4}))['revision'] == '1'
        outbox.rebind('b' * 64)
        assert outbox.latest() is None
    with pytest.raises(OutboxError):
        Outbox(tmp_path, BINDING)
    with Outbox(tmp_path, 'b' * 64) as rebound:
        assert rebound.latest() is None
        assert json.loads(rebound.prepare({'temperature': 4}))['revision'] == '2'


def test_outbox_excludes_concurrent_process_owner(tmp_path):
    Outbox.initialize(tmp_path, BINDING)
    with Outbox(tmp_path, BINDING):
        with pytest.raises(OutboxError):
            Outbox(tmp_path, BINDING)


def test_prepared_snapshot_is_immutable_after_caller_mutation(tmp_path):
    Outbox.initialize(tmp_path, BINDING)
    content = {'current': {'temperature': 4}}
    with Outbox(tmp_path, BINDING) as outbox:
        first = outbox.prepare(content)
        content['current']['temperature'] = 9
        assert json.loads(first)['current']['temperature'] == 4
        assert json.loads(outbox.prepare({'current': {'temperature': 4}}))['revision'] == '1'
        assert json.loads(outbox.prepare(content))['revision'] == '2'


def test_concurrent_preparations_receive_distinct_revisions(tmp_path, monkeypatch):
    Outbox.initialize(tmp_path, BINDING)
    with Outbox(tmp_path, BINDING) as outbox:
        paused, resume, second_done = threading.Event(), threading.Event(), threading.Event()
        original = outbox._sync_directory
        sync_count = [0]
        results = []

        def pause_before_completion(directory):
            original(directory)
            sync_count[0] += 1
            if sync_count[0] == 3:
                paused.set()
                assert resume.wait(3)

        monkeypatch.setattr(outbox, '_sync_directory', pause_before_completion)
        first = threading.Thread(target=lambda: results.append(outbox.prepare({'temperature': 4})))
        def next_snapshot():
            results.append(outbox.prepare({'temperature': 5}))
            second_done.set()
        second = threading.Thread(target=next_snapshot)
        first.start()
        assert paused.wait(3)
        second.start()
        try:
            assert not second_done.wait(0.1)
        finally:
            resume.set()
            first.join(3)
            second.join(3)
        assert sorted(json.loads(item)['revision'] for item in results) == ['1', '2']


def test_outbox_fails_closed_after_write_failure(tmp_path, monkeypatch):
    Outbox.initialize(tmp_path, BINDING)
    with Outbox(tmp_path, BINDING) as outbox:
        def fail(_):
            raise OSError('simulated fsync failure')
        monkeypatch.setattr('home_display.weather_mqtt_outbox.os.fsync', fail)
        with pytest.raises(OSError):
            outbox.prepare({'temperature': 4})
        with pytest.raises(OutboxError):
            outbox.prepare({'temperature': 5})


def test_ambiguous_commit_blocks_reopening(tmp_path, monkeypatch):
    Outbox.initialize(tmp_path, BINDING)
    with Outbox(tmp_path, BINDING) as outbox:
        sync_directory = outbox._sync_directory
        calls = []

        def fail_after_replace(directory):
            calls.append(None)
            if len(calls) == 2:
                raise OSError('simulated directory fsync failure')
            sync_directory(directory)

        monkeypatch.setattr(outbox, '_sync_directory', fail_after_replace)
        with pytest.raises(OSError):
            outbox.prepare({'temperature': 4})
    with pytest.raises(OutboxError):
        Outbox(tmp_path, BINDING)
