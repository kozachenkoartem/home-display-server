import os
import subprocess
import threading
import time

import pytest

from home_display.weather_mqtt_transport import MqttTransport
from home_display.weather_mqtt_outbox import Outbox
from home_display.weather_mqtt_publisher import SnapshotPublisher
from test_weather_mqtt_snapshot import NOW, status


@pytest.mark.parametrize('topic', ['', 'weather/+', 'weather/#', 'x\x00y', 'x' * 129])
def test_invalid_literal_topics_are_rejected(topic):
    with pytest.raises(ValueError):
        MqttTransport('127.0.0.1', 1883, topic, client_id='test-publisher')


@pytest.mark.skipif(not os.environ.get('HOME_DISPLAY_TEST_MQTT_PORT'), reason='Нет отдельного тестового брокера')
def test_publish_is_retained_and_delivered_to_new_subscriber():
    mqtt = pytest.importorskip('paho.mqtt.client')
    port = int(os.environ['HOME_DISPLAY_TEST_MQTT_PORT'])
    topic = 'home-display-test/weather/state'
    payload = b'{"version":1,"revision":"42"}'
    transport = MqttTransport('127.0.0.1', port, topic, client_id='test-publisher')
    transport.publish(payload, timeout=5)

    received = []
    done = threading.Event()
    subscriber = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311)
    def on_connect(client, userdata, flags, reason, properties):
        if reason == 0:
            client.subscribe(topic, qos=1)
    def on_message(client, userdata, message):
        received.append((bytes(message.payload), message.qos, message.retain))
        done.set()
    subscriber.on_connect = on_connect
    subscriber.on_message = on_message
    subscriber.connect('127.0.0.1', port)
    subscriber.loop_start()
    try:
        assert done.wait(5)
        assert received == [(payload, 1, True)]
    finally:
        subscriber.disconnect()
        subscriber.loop_stop()


@pytest.mark.skipif(not os.environ.get('HOME_DISPLAY_TEST_MQTT_PORT'), reason='Нет отдельного тестового брокера')
def test_publisher_sends_durable_synthetic_snapshot_and_retries_it(tmp_path):
    port = int(os.environ['HOME_DISPLAY_TEST_MQTT_PORT'])
    Outbox.initialize(tmp_path, 'a' * 64)
    transport = MqttTransport('127.0.0.1', port, 'home-display-test/full/state', client_id='test-full-publisher')
    with Outbox(tmp_path, 'a' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, transport, location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        payload = publisher.publish(status(), now=NOW, clock_trusted=True, timeout=5)
        assert payload == outbox.latest()
        assert publisher.publish(status(), now=NOW, clock_trusted=True, timeout=5) == payload


@pytest.mark.skipif(not os.environ.get('HOME_DISPLAY_TEST_MQTT_CONTAINER'), reason='Нет отдельного тестового контейнера')
def test_republish_restores_retained_after_broker_restart(tmp_path):
    mqtt = pytest.importorskip('paho.mqtt.client')
    port = int(os.environ['HOME_DISPLAY_TEST_MQTT_PORT'])
    topic = 'home-display-test/restart/state'
    Outbox.initialize(tmp_path, 'b' * 64)
    transport = MqttTransport('127.0.0.1', port, topic, client_id='test-restart-pub')
    with Outbox(tmp_path, 'b' * 64) as outbox:
        publisher = SnapshotPublisher(outbox, transport, location_id='demo-site',
                                      publisher_id='demo-server', source='open-meteo')
        original = publisher.publish(status(), now=NOW, clock_trusted=True, timeout=5)
        subprocess.run(['docker', 'restart', os.environ['HOME_DISPLAY_TEST_MQTT_CONTAINER']],
                       check=True, capture_output=True, timeout=30)
        deadline = time.monotonic() + 10
        while True:
            try:
                assert publisher.publish(status(), now=NOW, clock_trusted=True, timeout=2) == original
                break
            except (OSError, TimeoutError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

        received, done = [], threading.Event()
        subscriber = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311)
        subscriber.on_connect = lambda client, userdata, flags, reason, properties: client.subscribe(topic, qos=1)
        def on_message(client, userdata, message):
            received.append((bytes(message.payload), message.retain))
            done.set()
        subscriber.on_message = on_message
        subscriber.connect('127.0.0.1', port)
        subscriber.loop_start()
        try:
            assert done.wait(5)
            assert received == [(original, True)]
        finally:
            subscriber.disconnect()
            subscriber.loop_stop()
