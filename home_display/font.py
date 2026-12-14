"""Доступ к встроенному маленькому растровому шрифту."""

from .font_resources import builtin


def glyph(character: str) -> tuple[str, ...]:
    glyphs = builtin('small').glyphs
    return tuple(glyphs.get(character.upper(), glyphs['?']).pixels)
