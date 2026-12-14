"""Изолированная отправка MQTT-снимка локальному брокеру."""

import threading


MAX_TOPIC_BYTES = 128
MAX_PAYLOAD_BYTES = 1024
MAX_CLIENT_ID_BYTES = 23


class PublishPreconditionChanged(RuntimeError):
    pass


class MqttTransport:
    def __init__(self, host, port, topic, *, client_id, username=None, password=None):
        if host not in ('127.0.0.1', '::1', 'localhost'):
            raise ValueError('Без TLS разрешён только локальный брокер')
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('Некорректный порт')
        if (not isinstance(topic, str) or not topic or any(char in topic for char in ('+', '#', '\0'))
                or len(topic.encode('utf-8')) > MAX_TOPIC_BYTES):
            raise ValueError('Некорректный MQTT topic')
        if (not isinstance(client_id, str) or not client_id or not client_id.isascii()
                or '\0' in client_id or len(client_id.encode('ascii')) > MAX_CLIENT_ID_BYTES):
            raise ValueError('Некорректный MQTT client ID')
        self.host, self.port, self.topic, self.client_id = host, port, topic, client_id
        self.username, self.password = username, password
        self.lock = threading.Lock()

    def publish(self, payload, *, timeout, preflight=None):
        if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_PAYLOAD_BYTES:
            raise ValueError('Некорректный MQTT payload')
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError('Некорректный таймаут')
        import paho.mqtt.client as mqtt

        with self.lock:
            connected = threading.Event()
            accepted = []
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id,
                                 clean_session=True, protocol=mqtt.MQTTv311, reconnect_on_failure=False)
            client.connect_timeout = timeout
            client.max_inflight_messages_set(1)
            client.max_queued_messages_set(1)
            if self.username is not None:
                client.username_pw_set(self.username, self.password)

            def on_connect(client, userdata, flags, reason, properties):
                accepted.append(reason == 0)
                connected.set()

            client.on_connect = on_connect
            try:
                client.connect(self.host, self.port)
                client.loop_start()
                if not connected.wait(timeout) or not accepted[0]:
                    raise TimeoutError('Нет подтверждения подключения к брокеру')
                if preflight is not None and not preflight():
                    raise PublishPreconditionChanged('Условия свежести изменились перед отправкой')
                info = client.publish(self.topic, payload, qos=1, retain=True)
                info.wait_for_publish(timeout=timeout)
                if not info.is_published():
                    raise TimeoutError('Нет подтверждения публикации')
            finally:
                client.disconnect()
                client.loop_stop()
