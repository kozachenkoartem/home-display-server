from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageChops

from home_display.app import app
from home_display.graphics import Canvas, unpack
from home_display.screens import SCREENS, render

client = TestClient(app)
DATA = {'screen': 'home', 'layout': 0, 'time': '12:34', 'date': '2026-12-10',
        'current': 5, 'low': -2, 'high': 8, 'pressure': 752, 'weather': 'sun'}


def test_endpoints_and_screen_list():
    assert client.get('/').status_code == 200
    screens = client.get('/api/screens').json()
    assert {s['id'] for s in screens} == set(SCREENS)
    assert len(screens) == 12
    for screen in screens:
        request = DATA | {'screen': screen['id']}
        binary = client.post('/api/frame/bin', json=request)
        png = client.post('/api/frame/png', json=request)
        assert binary.status_code == png.status_code == 200
        assert len(binary.content) == 560
        image = Image.open(BytesIO(png.content)).convert('1')
        assert ImageChops.difference(image, unpack(binary.content)).getbbox() is None
    assert client.post('/api/frame/bin', json=DATA | {'screen': 'bad'}).status_code == 404
    assert client.post('/api/frame/bin', json=DATA | {'current': 100}).status_code == 422


def test_custom_demonstration_data_changes_frame():
    for screen, change in [('hourly', {'line1': '09 -22  12 +30'}),
                           ('calendar', {'line2': '12:00 ВСТРЕЧА'}),
                           ('leak', {'line3': 'ПРОВЕРЬТЕ ВАННУ'}),
                           ('pressure-day', {'history': [730, 780, 730]})]:
        default = client.post('/api/frame/bin', json=DATA | {'screen': screen}).content
        edited = client.post('/api/frame/bin', json=DATA | {'screen': screen} | change).content
        assert default != edited


def test_temperature_range_indicates_out_of_bounds():
    cold = render('home', DATA | {'current': -15, 'low': -5, 'high': 10}).image
    hot = render('home', DATA | {'current': 20, 'low': -5, 'high': 10}).image
    middle = render('home', DATA | {'current': 0, 'low': -5, 'high': 10}).image
    assert cold.getpixel((83, 25)) and not cold.getpixel((116, 25))
    assert hot.getpixel((116, 25)) and not hot.getpixel((83, 25))
    assert not middle.getpixel((83, 25)) and not middle.getpixel((116, 25))


def test_five_distinct_home_layouts_and_clear_margins():
    frames = []
    for layout in range(5):
        response = client.post('/api/frame/bin', json=DATA | {'layout': layout})
        assert response.status_code == 200
        image = unpack(response.content)
        assert image.getbbox()[0] >= 2 and image.getbbox()[2] <= 139
        assert image.getbbox()[1] >= 1 and image.getbbox()[3] <= 31
        frames.append(response.content)
    assert len(set(frames)) == 5


@pytest.mark.parametrize('layout', [0, 1, 2, 3, 4])
@pytest.mark.parametrize('values', [(-99, -99, 99), (99, -99, 99), (-15, -5, 10), (27, -5, 10), (0, 0, 0)])
def test_home_elements_stay_inside(monkeypatch, layout, values):
    original_text = Canvas.text
    original_line = Canvas.line
    original_ellipse = Canvas.ellipse
    original_rectangle = Canvas.rectangle

    def checked_text(self, xy, text, scale=1):
        width, height = self.text_size(text, scale)
        assert xy[0] >= 0 and xy[1] >= 0 and xy[0]+width <= 140 and xy[1]+height <= 32
        return original_text(self, xy, text, scale)

    def checked_line(self, xy, *args, **kwargs):
        points = list(xy)
        assert all(0 <= point[0] < 140 and 0 <= point[1] < 32 for point in points) if isinstance(points[0], tuple) else all(0 <= v < (140 if i % 2 == 0 else 32) for i, v in enumerate(points))
        return original_line(self, xy, *args, **kwargs)

    def checked_shape(original):
        def inner(self, xy, *args, **kwargs):
            assert 0 <= xy[0] <= xy[2] < 140 and 0 <= xy[1] <= xy[3] < 32
            return original(self, xy, *args, **kwargs)
        return inner

    monkeypatch.setattr(Canvas, 'text', checked_text)
    monkeypatch.setattr(Canvas, 'line', checked_line)
    monkeypatch.setattr(Canvas, 'ellipse', checked_shape(original_ellipse))
    monkeypatch.setattr(Canvas, 'rectangle', checked_shape(original_rectangle))
    current, low, high = values
    image = render('home', DATA | {'layout': layout, 'current': current, 'low': low, 'high': high})
    assert image.image.size == (140, 32)
