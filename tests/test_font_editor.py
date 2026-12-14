import hashlib
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from home_display.app import app
from home_display.font_resources import Font, builtin, text_width
from home_display.screens import render

client = TestClient(app)
DATA = {'time': '08:45', 'date': '2026-12-10', 'current': -5,
        'low': -8, 'high': 1, 'weather': 'sun'}
HASHES = [
    'b1b512283a13221e492fa89d0d0e8a1766d0ee6e1cb1ca006f5b64d8e193ea62',
    '56a4178817e9fae8642f1d72231035a616e60348a416ec2f5c332f902c18da1d',
    'cec710d7db667a3872467bea71790c6d7709af209673f288f16a0933220b0e6b',
    '0816b1bc53ae2eb0d6565e70928235fc08f6682a8b09341507b8b4142254b4d3',
    '36b3a1ea72809fbb798708b3d8e3c04285666134a3425e245ddcf5a5a77ae48b',
]


@pytest.mark.parametrize('layout', range(5))
def test_original_home_frame(layout):
    assert hashlib.sha256(render('home', DATA | {'layout': layout}).framebuffer()).hexdigest() == HASHES[layout]


@pytest.mark.parametrize('name', ['clock-round', 'small', 'weather'])
def test_preview_is_binary_and_png(name):
    body = {'font': builtin(name).model_dump(), 'frame': DATA}
    binary = client.post('/api/fonts/preview/bin', json=body)
    png = client.post('/api/fonts/preview/png', json=body)
    assert binary.status_code == png.status_code == 200
    assert len(binary.content) == 560
    assert Image.open(BytesIO(png.content)).size == (140, 32)


def test_builtin_temperature_preview_matches_unmodified_screen():
    body = {'font': builtin('small').model_dump(), 'frame': DATA}
    preview = client.post('/api/fonts/preview/bin', json=body)
    ordinary = client.post('/api/frame/bin', json=DATA)
    assert preview.status_code == ordinary.status_code == 200
    assert preview.content == ordinary.content


def test_preview_rejects_overlapping_clock_glyphs():
    font = builtin('clock-round').model_dump()
    font['glyphs']['8']['advance'] = 0
    response = client.post('/api/fonts/preview/bin', json={'font': font, 'frame': DATA})
    assert response.status_code == 422


def test_preview_rejects_offscreen_pen_even_for_blank_glyphs():
    font = builtin('clock-round').model_dump()
    for key in '08:4':
        font['glyphs'][key] = {'width': 1, 'height': 1, 'advance': 128, 'baseline': 0, 'pixels': ['0']}
    font['glyphs']['5'] = {'width': 1, 'height': 1, 'advance': 1, 'baseline': 0, 'pixels': ['1']}
    assert client.post('/api/fonts/preview/bin', json={'font': font, 'frame': DATA}).status_code == 422


def test_preview_uses_space_available_in_each_home_layout():
    font = builtin('clock-round').model_dump()
    font['spacing'] = 4
    zero = font['glyphs']['0']
    zero.update(width=12, height=20, advance=12, pixels=[row + '00' for row in zero['pixels'][:20]])
    preview = {'font': font, 'frame': DATA | {'layout': 0}}
    ordinary = client.post('/api/frame/bin', json=DATA | {'layout': 0})
    result = client.post('/api/fonts/preview/bin', json=preview)
    assert result.status_code == 200
    assert result.content != ordinary.content
    preview['frame']['layout'] = 1
    assert client.post('/api/fonts/preview/bin', json=preview).status_code == 422


def test_save_conflicts_and_validation(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME_DISPLAY_FONT_DIR', str(tmp_path))
    font = builtin('clock-round').model_dump()
    assert client.put('/api/fonts/user/test', json={'font': font}).status_code == 200
    loaded = client.get('/api/fonts/user/test').json()
    assert loaded['font'] == font
    assert client.put('/api/fonts/user/test', json={'font': font}).status_code == 409
    assert client.put('/api/fonts/user/test', json={'font': font, 'revision': loaded['revision']}).status_code == 200
    invalid = font | {'version': 2}
    assert client.post('/api/fonts/validate', json=invalid).status_code == 422
    assert client.put('/api/fonts/user/bad.name', json={'font': font}).status_code == 400


def test_png_is_monochrome():
    font = builtin('weather').model_dump()
    response = client.post('/api/fonts/png', json=font)
    assert response.status_code == 200
    image = Image.open(BytesIO(response.content))
    assert image.mode == '1'
    assert image.size == (33, 12)


def test_text_metrics_include_last_advance():
    font = builtin('small').model_dump()
    font['glyphs']['5']['advance'] = 20
    assert text_width(Font.model_validate(font), '+5') == 26


def test_named_custom_icon_is_valid():
    font = builtin('weather').model_dump()
    font['glyphs']['reminder'] = font['glyphs']['sun']
    assert client.post('/api/fonts/validate', json=font).status_code == 200


def test_temperature_preview_sample_characters_exist():
    font = builtin('small')
    assert all(char in font.glyphs for char in '−12.5°')


def test_screen_font_selection_is_local_and_resolves_resources(tmp_path, monkeypatch):
    import json

    directory = tmp_path / 'fonts'
    directory.mkdir()
    monkeypatch.setenv('HOME_DISPLAY_FONT_DIR', str(directory))
    assert client.get('/api/screen-fonts').json() is None
    custom = builtin('clock-round').model_dump()
    custom['glyphs']['8']['pixels'][0] = '1' * custom['glyphs']['8']['width']
    (directory / 'custom.json').write_text(json.dumps(custom), encoding='utf-8')
    selection = {'clock': 'user/custom', 'current': 'builtin/temperature-medium',
                 'date': 'builtin/small', 'range': 'builtin/small', 'icons': 'builtin/weather-large'}
    (tmp_path / 'screen-fonts.json').write_text(json.dumps(selection), encoding='utf-8')
    response = client.get('/api/screen-fonts')
    assert response.status_code == 200
    assert response.json()['clock'] == custom
    request = {'fonts': response.json(), 'frame': DATA}
    binary = client.post('/api/fonts/composition/bin', json=request)
    png = client.post('/api/fonts/composition/png', json=request)
    assert binary.status_code == png.status_code == 200
    from home_display.graphics import unpack
    from PIL import ImageChops
    assert ImageChops.difference(Image.open(BytesIO(png.content)).convert('1'), unpack(binary.content)).getbbox() is None


@pytest.mark.parametrize('bad_reference', ['user/../private', 'builtin/../../secret', 'unknown/foo'])
def test_screen_font_selection_rejects_bad_references(tmp_path, monkeypatch, bad_reference):
    import json

    monkeypatch.setenv('HOME_DISPLAY_FONT_DIR', str(tmp_path / 'fonts'))
    selection = {'clock': bad_reference, 'current': 'builtin/temperature-medium',
                 'date': 'builtin/small', 'range': 'builtin/small', 'icons': 'builtin/weather-large'}
    (tmp_path / 'screen-fonts.json').write_text(json.dumps(selection), encoding='utf-8')
    assert client.get('/api/screen-fonts').status_code == 500


def home_fonts():
    return {'clock': builtin('clock-round').model_dump(), 'current': builtin('temperature-medium').model_dump(),
            'date': builtin('small').model_dump(), 'range': builtin('small').model_dump(),
            'icons': builtin('weather-large').model_dump()}


def test_default_composition_matches_existing_home():
    response = client.post('/api/fonts/composition/bin', json={'fonts': home_fonts(), 'frame': DATA | {'layout': 0}})
    ordinary = client.post('/api/frame/bin', json=DATA | {'layout': 0})
    assert response.status_code == 200
    assert response.content == ordinary.content


@pytest.mark.parametrize('current', [-99, 99])
def test_wide_clock_with_independent_temperature(current):
    fonts = home_fonts()
    fonts['clock']['spacing'] = 4
    for key, glyph in fonts['clock']['glyphs'].items():
        width = 4 if key == ':' else 12
        glyph.update(width=width, height=20, advance=width,
                     pixels=[(row + '0' * width)[:width] for row in glyph['pixels'][:20]])
    response = client.post('/api/fonts/composition/bin', json={'fonts': fonts, 'frame': DATA | {'current': current}})
    assert response.status_code == 200
    assert len(response.content) == 560


def test_composition_rejects_missing_date_glyph_and_wrong_role():
    fonts = home_fonts()
    del fonts['date']['glyphs']['Ч']
    result = client.post('/api/fonts/composition/bin', json={'fonts': fonts, 'frame': DATA})
    assert result.status_code == 422
    assert 'Дата' in result.json()['detail']
    fonts = home_fonts()
    fonts['date'] = fonts['clock']
    assert client.post('/api/fonts/composition/bin', json={'fonts': fonts, 'frame': DATA}).status_code == 422


def test_wide_clock_rejects_font_that_cannot_fit_double_digit_temperature():
    fonts = home_fonts()
    fonts['clock']['spacing'] = 4
    for key, glyph in fonts['clock']['glyphs'].items():
        width = 4 if key == ':' else 12
        glyph.update(width=width, height=20, advance=width,
                     pixels=[(row + '0' * width)[:width] for row in glyph['pixels'][:20]])
    for glyph in fonts['current']['glyphs'].values():
        glyph['advance'] = 16
    result = client.post('/api/fonts/composition/bin', json={'fonts': fonts, 'frame': DATA | {'current': 5}})
    assert result.status_code == 422


def test_composition_checks_full_temperature_range():
    fonts = home_fonts()
    fonts['current']['glyphs']['9']['advance'] = 30
    result = client.post('/api/fonts/composition/bin', json={'fonts': fonts, 'frame': DATA | {'current': 5}})
    assert result.status_code == 422
    fonts = home_fonts()
    del fonts['current']['glyphs']['9']
    result = client.post('/api/fonts/composition/bin', json={'fonts': fonts, 'frame': DATA | {'current': 5}})
    assert result.status_code == 422
    assert "'9'" in result.json()['detail']


def test_independent_composition_and_png_consistency():
    fonts = home_fonts()
    original = client.post('/api/fonts/composition/bin', json={'fonts': fonts, 'frame': DATA}).content
    for position, symbol in [('clock', '8'), ('current', '5'), ('date', 'Ч'), ('range', '1'), ('icons', 'sun')]:
        glyph = fonts[position]['glyphs'][symbol]
        glyph['pixels'] = ['1' * glyph['width'] for _ in range(glyph['height'])]
    body = {'fonts': fonts, 'frame': DATA}
    binary = client.post('/api/fonts/composition/bin', json=body)
    png = client.post('/api/fonts/composition/png', json=body)
    assert binary.status_code == png.status_code == 200
    assert binary.content != original
    from home_display.graphics import unpack
    from PIL import ImageChops
    assert ImageChops.difference(Image.open(BytesIO(png.content)).convert('1'), unpack(binary.content)).getbbox() is None


@pytest.mark.parametrize('current', [-99, 55, 99])
@pytest.mark.parametrize('weather', ['sun', 'cloud', 'rain'])
@pytest.mark.parametrize('wide_clock', [False, True])
def test_large_icon_and_temperatures_fit(current, weather, wide_clock):
    from home_display.graphics import unpack

    fonts = home_fonts()
    if wide_clock:
        fonts['clock']['spacing'] = 4
        for key, glyph in fonts['clock']['glyphs'].items():
            width = 4 if key == ':' else 12
            glyph.update(width=width, height=20, advance=width,
                         pixels=[(row + '0' * width)[:width] for row in glyph['pixels'][:20]])
    icon = fonts['icons']['glyphs'][weather]
    assert (icon['width'], icon['height']) == (14, 14)
    icon['pixels'] = ['1' * 14 for _ in range(14)]
    response = client.post('/api/fonts/composition/bin', json={
        'fonts': fonts, 'frame': DATA | {'current': current, 'weather': weather}})
    assert response.status_code == 200
    image = unpack(response.content)
    icon_x = 124 if wide_clock else 68
    assert all(image.getpixel((x, y)) for x in range(icon_x, icon_x + 14) for y in range(3, 17))
    if not wide_clock:
        assert not any(image.getpixel((x, y)) for x in range(82, 86) for y in range(3, 17))


def test_composition_rejects_icon_larger_than_14_pixels():
    fonts = home_fonts()
    icon = fonts['icons']['glyphs']['sun']
    icon['width'] = 15
    icon['advance'] = 15
    icon['pixels'] = [row + '0' for row in icon['pixels']]
    response = client.post('/api/fonts/composition/bin', json={'fonts': fonts, 'frame': DATA})
    assert response.status_code == 422
