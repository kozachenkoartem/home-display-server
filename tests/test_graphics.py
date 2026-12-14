from io import BytesIO

import pytest
from PIL import Image, ImageChops

from home_display.font import glyph
from home_display.graphics import Canvas, unpack


def test_packing_across_rows_and_roundtrip():
    c = Canvas()
    c.image.putpixel((0, 0), 1)
    c.image.putpixel((139, 0), 1)
    c.image.putpixel((0, 1), 1)
    c.image.putpixel((139, 31), 1)
    data = c.framebuffer()
    assert len(data) == 560
    assert data[0] == 0x80
    assert data[17] == 0x18
    assert data[-1] == 1
    assert [bool(p) for p in c.image.getdata()] == [bool(p) for p in unpack(data).getdata()]
    assert Image.open(BytesIO(c.png())).size == (140, 32)


@pytest.mark.parametrize('size', [(1, 1), (3, 5), (8, 2), (9, 3)])
def test_non_byte_aligned_sizes(size):
    c = Canvas(*size)
    c.image.putpixel((size[0]-1, size[1]-1), 1)
    data = c.framebuffer()
    assert len(data) == (size[0] * size[1] + 7) // 8
    assert [bool(p) for p in unpack(data, *size).getdata()] == [bool(p) for p in c.image.getdata()]
    with pytest.raises(ValueError):
        unpack(data + b'\x00', *size)


def test_primitives_and_clipping():
    c = Canvas(12, 12)
    c.line((-5, 0, 4, 0))
    c.rectangle((1, 2, 4, 5))
    c.ellipse((6, 2, 10, 6))
    sprite = Image.new('1', (4, 4), 1)
    c.paste(sprite, (10, 10))
    assert c.image.getpixel((0, 0))
    assert c.image.getpixel((1, 2))
    assert c.image.getpixel((8, 2))
    assert c.image.getpixel((11, 11))
    assert not c.image.getpixel((5, 10))


def test_cyrillic_text_and_scale():
    c = Canvas()
    c.text((2, 3), 'ПРИВЕТ', 2)
    assert c.image.getbbox() is not None
    assert c.text_size('ПРИВЕТ', 2) == (70, 14)
    assert glyph('Я') != glyph('?')
    assert glyph('я') == glyph('Я')
