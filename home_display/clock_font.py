"""Рисование часов из встроенного растрового ресурса."""

from .font_resources import builtin, draw_text


def draw_clock(canvas, x, y, value, face='round'):
    return draw_text(canvas, builtin('clock-' + face), value, x, y) - 1
