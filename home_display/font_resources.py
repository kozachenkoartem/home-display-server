"""Проверка и отображение однобитных шрифтовых ресурсов."""

import json
import hashlib
import os
import re
import tempfile
import fcntl
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, model_validator
from typing import Literal

RESOURCE_DIR = Path(__file__).parent / 'resources' / 'fonts'


class Glyph(BaseModel):
    width: int = Field(ge=1, le=64)
    height: int = Field(ge=1, le=64)
    advance: int = Field(ge=0, le=128)
    baseline: int = Field(ge=0, le=64)
    pixels: list[str] = Field(max_length=64)

    @model_validator(mode='after')
    def valid_pixels(self):
        if self.baseline > self.height or len(self.pixels) != self.height or any(
            len(row) != self.width or set(row) - {'0', '1'} for row in self.pixels
        ):
            raise ValueError('Некорректный растр символа')
        return self


class Font(BaseModel):
    version: Literal[1] = 1
    name: str = Field(min_length=1, max_length=80)
    role: Literal['clock', 'temperature', 'icons']
    spacing: int = Field(ge=0, le=32)
    baseline: int = Field(ge=0, le=64)
    missing_advance: int = Field(ge=0, le=128)
    glyphs: dict[str, Glyph] = Field(max_length=256)

    @model_validator(mode='after')
    def valid_keys(self):
        if sum(g.width * g.height for g in self.glyphs.values()) > 262144:
            raise ValueError('Слишком большой набор')
        for key in self.glyphs:
            if self.role == 'icons':
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', key):
                    raise ValueError('Недопустимый ключ пиктограммы')
            elif len(key) != 1 or 0xD800 <= ord(key) <= 0xDFFF:
                raise ValueError('Ключ должен быть символом Unicode')
        return self


@lru_cache(maxsize=8)
def builtin(name):
    return Font.model_validate_json((RESOURCE_DIR / f'{name}.json').read_text(encoding='utf-8'))


def draw_glyph(canvas, font, key, x, y, scale=1):
    glyph = font.glyphs.get(key)
    if glyph is None:
        return font.missing_advance * scale
    y += (font.baseline - glyph.baseline) * scale
    for row, bits in enumerate(glyph.pixels):
        for col, bit in enumerate(bits):
            if bit == '1':
                canvas.rectangle((x + col * scale, y + row * scale,
                                  x + (col + 1) * scale - 1, y + (row + 1) * scale - 1), fill=1)
    return glyph.advance * scale


def draw_text(canvas, font, value, x, y, scale=1):
    start = x
    for index, key in enumerate(value):
        if index:
            x += font.spacing * scale
        x += draw_glyph(canvas, font, key, x, y, scale)
    return x - start


def text_width(font, value, scale=1):
    position = 0
    extent = 0
    for index, key in enumerate(value):
        if index:
            position += font.spacing
        glyph = font.glyphs.get(key)
        if glyph:
            extent = max(extent, position + glyph.width)
            position += glyph.advance
        else:
            position += font.missing_advance
    return max(extent, position) * scale


def user_dir():
    return Path(os.environ.get('HOME_DISPLAY_FONT_DIR', Path.home() / '.local/share/home-display-server/fonts'))


def resource_path(name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', name):
        raise ValueError('Недопустимое имя файла')
    return user_dir() / (name + '.json')


def encode_font(font):
    return (json.dumps(font.model_dump(), ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def load_user(name):
    data = resource_path(name).read_bytes()
    if len(data) > 1024 * 1024:
        raise ValueError('Файл слишком большой')
    return Font.model_validate_json(data), hashlib.sha256(data).hexdigest()


def save_user(name, font, revision):
    target = resource_path(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    with (target.parent / '.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = target.read_bytes() if target.exists() else None
        current = hashlib.sha256(old).hexdigest() if old is not None else None
        if current != revision:
            raise FileExistsError('Ресурс изменился или уже существует')
        data = encode_font(font)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
                temp = out.name
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, target)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
        return hashlib.sha256(data).hexdigest()
