from datetime import date

from .graphics import Canvas
from .clock_font import draw_clock
from .font_resources import builtin, draw_glyph, draw_text, text_width

SCREENS = {
    'home': 'Главный экран', 'hourly': 'Погода по часам',
    'daily': 'Погода по дням', 'calendar': 'Календарь сегодня',
    'event': 'Ближайшее событие', 'pressure-day': 'Давление за сутки',
    'pressure-month': 'Давление за месяц', 'fortune': 'Предсказание',
    'reminder': 'Напоминание', 'calendar-reminder': 'Событие календаря',
    'warning': 'Предупреждение', 'leak': 'Протечка',
}
WEEKDAYS = ('ПН', 'ВТ', 'СР', 'ЧТ', 'ПТ', 'СБ', 'ВС')
HOME_ICON_SIZE = 14
HOME_ICON_X = 68
HOME_WIDE_ICON_X = 124
HOME_TEMP_X = 86
HOME_WIDE_TEMP_GAP = 6


def temperature(value):
    return f'{value:+d}'


def weather_icon(c, x, y, kind='sun', font=None):
    if kind is not None:
        selected = font or builtin('weather')
        if font is None and kind not in selected.glyphs:
            selected = builtin('weather-large')
        draw_glyph(c, selected, kind, x, y)


def unknown_temperature(c, x, y):
    c.line((x, y + 6, x + 5, y + 6), width=2)
    c.line((x + 9, y + 6, x + 14, y + 6), width=2)


def home(c, d):
    if d.get('preview_fonts'):
        return composed_home(c, d)
    layout = d['layout']
    face = ('round', 'bold', 'square', 'round', 'bold')[layout]
    clock_x = (3, 3, 3, 5, 5)[layout]
    custom = d.get('preview_font')
    if custom and custom.role == 'clock':
        draw_text(c, custom, d['time'], clock_x, 1)
    else:
        draw_clock(c, clock_x, 1, d['time'], face)
    day = date.fromisoformat(d['date'])
    date_text = (f"{day.day:02}.{day.month:02} {WEEKDAYS[day.weekday()]}" if layout in (2, 4)
                 else f"{WEEKDAYS[day.weekday()]} {day.day:02}.{day.month:02}")
    c.text((clock_x, 24), date_text)
    if layout == 1:
        c.line((58, 4, 58, 27))
    elif layout == 3:
        c.line((61, 6, 61, 25))
        c.rectangle((60, 3, 62, 3), fill=1)
    elif layout == 4:
        c.line((61, 3, 61, 28))
    x = (HOME_TEMP_X, 84, 69, 69, 69)[layout]
    weather_icon(c, 124 if layout in (2, 3, 4) else 68, 3, d['weather'],
                 custom if custom and custom.role == 'icons' else builtin('weather-large') if layout == 0 else None)
    current_label = temperature(d['current']) if d['current'] is not None else None
    if current_label is None:
        unknown_temperature(c, x, 2)
    elif custom and custom.role == 'temperature':
        draw_text(c, custom, current_label, x, 2, 2)
        draw_glyph(c, custom, '°', x + text_width(custom, current_label, 2) + 1, 2)
    else:
        c.text((x, 2), current_label, 2)
        c.text((x + Canvas.text_size(current_label, 2)[0] + 1, 2), '°')
    if d['low'] is None or d['high'] is None:
        return
    lo, hi = sorted((d['low'], d['high']))
    current = d['current']
    low_label = temperature(lo)
    high_label = temperature(hi)
    if custom and custom.role == 'temperature':
        low_width = text_width(custom, low_label)
        high_width = text_width(custom, high_label)
        draw_text(c, custom, low_label, 68, 23)
        draw_text(c, custom, high_label, 138 - high_width, 23)
    else:
        low_width = Canvas.text_size(low_label)[0]
        high_width = Canvas.text_size(high_label)[0]
        c.text((68, 23), low_label)
        c.text((138 - high_width, 23), high_label)
    left = 68 + low_width + 2
    right = 138 - high_width - 3
    line_y = 27
    c.line((left, line_y, right, line_y))
    if layout in (2, 4):
        c.line((left, line_y - 1, left, line_y + 1))
        c.line((right, line_y - 1, right, line_y + 1))
    if current is None:
        return
    if current < lo:
        c.line((left, line_y, left + 2, line_y - 2))
        c.line((left, line_y, left + 2, line_y + 2))
    elif current > hi:
        c.line((right, line_y, right - 2, line_y - 2))
        c.line((right, line_y, right - 2, line_y + 2))
    else:
        marker = (left + right) // 2 if lo == hi else left + round((current - lo) * (right-left) / (hi-lo))
        if layout in (0, 3):
            c.rectangle((marker - 1, line_y - 1, marker + 1, line_y + 1), fill=1)
        else:
            c.line((marker, line_y - 2, marker, line_y + 2))


def composed_home(c, d):
    fonts = d['preview_fonts']
    day = date.fromisoformat(d['date'])
    date_text = f"{WEEKDAYS[day.weekday()]} {day.day:02}.{day.month:02}"
    clock_end = 3 + text_width(fonts.clock, d['time'])
    wide_clock = clock_end > 67
    temp_x = clock_end + HOME_WIDE_TEMP_GAP if wide_clock else HOME_TEMP_X
    icon_x = HOME_WIDE_ICON_X if wide_clock else HOME_ICON_X
    draw_text(c, fonts.clock, d['time'], 3, 1)
    draw_text(c, fonts.date, date_text, 3, 24)
    if d['weather'] is not None:
        draw_glyph(c, fonts.icons, d['weather'], icon_x, 3)
    if d['current'] is None:
        unknown_temperature(c, temp_x, 2)
    else:
        current = temperature(d['current'])
        draw_text(c, fonts.current, current, temp_x, 2)
        draw_glyph(c, fonts.range, '°', temp_x + text_width(fonts.current, current) + 1, 2)
    if d['low'] is None or d['high'] is None:
        return
    lo, hi = sorted((d['low'], d['high']))
    low, high = temperature(lo), temperature(hi)
    low_width, high_width = text_width(fonts.range, low), text_width(fonts.range, high)
    draw_text(c, fonts.range, low, 68, 23)
    draw_text(c, fonts.range, high, 138 - high_width, 23)
    left, right, y = 68 + low_width + 2, 138 - high_width - 3, 27
    c.line((left, y, right, y))
    if d['current'] is None:
        return
    if d['current'] < lo:
        c.line((left, y, left + 2, y - 2))
        c.line((left, y, left + 2, y + 2))
    elif d['current'] > hi:
        c.line((right, y, right - 2, y - 2))
        c.line((right, y, right - 2, y + 2))
    else:
        marker = (left + right) // 2 if lo == hi else left + round((d['current'] - lo) * (right-left) / (hi-lo))
        c.rectangle((marker - 1, y - 1, marker + 1, y + 1), fill=1)


def graph(c, values):
    lo, hi = min(values), max(values)
    points = []
    for i, value in enumerate(values):
        x = 50 + i * 87 // (len(values)-1)
        y = 28 if hi == lo else 29 - round((value-lo) * 20 / (hi-lo))
        points.append((x, y))
    c.line(points)
    c.line((49, 8, 49, 30))
    c.line((49, 30, 138, 30))


def render(screen, data):
    if screen not in SCREENS:
        raise ValueError('Unknown screen')
    c = Canvas()
    custom = [data.get(f'line{i}', '') for i in range(1, 4)]

    def line(number, default):
        return custom[number - 1] or default

    if screen == 'home':
        home(c, data)
    elif screen == 'hourly':
        c.text((0, 0), 'ПО ЧАСАМ')
        c.text((0, 9), line(1, '09 +12  12 +16'))
        c.text((0, 18), line(2, '15 +18  18 +14'))
        c.text((0, 25), line(3, 'ПЕРЕМЕННАЯ ОБЛАЧНОСТЬ'))
    elif screen == 'daily':
        c.text((0, 0), 'ПРОГНОЗ')
        for i, default in enumerate(('ПН  +12 +18', 'ВТ  +10 +16', 'СР   +8 +14')):
            c.text((0, 9 + i * 8), line(i + 1, default))
    elif screen == 'calendar':
        c.text((0, 0), line(1, 'СЕГОДНЯ'))
        c.text((0, 9), line(2, '10:00 ВСТРЕЧА'))
        c.text((0, 18), line(3, '18:30 УЖИН'))
    elif screen == 'event':
        c.text((0, 0), line(1, 'БЛИЖАЙШЕЕ СОБЫТИЕ'))
        c.text((0, 10), line(2, '18:30'))
        c.text((0, 20), line(3, 'СЕМЕЙНЫЙ УЖИН'))
    elif screen.startswith('pressure-'):
        c.text((0, 0), 'ДАВЛЕНИЕ')
        c.text((0, 11), str(data['pressure']))
        c.text((0, 21), 'ММ РТ')
        graph(c, data.get('history') if len(data.get('history', [])) >= 2 else ([746, 748, 747, 750, 752, 749, 751, 753, 752, 754] if screen == 'pressure-day'
              else [740, 744, 750, 746, 749, 754, 752, 748, 755, 752]))
    elif screen == 'fortune':
        c.text((0, 0), line(1, 'ПРЕДСКАЗАНИЕ'))
        c.text((0, 10), line(2, 'СЕГОДНЯ ВАС ЖДЁТ'))
        c.text((0, 20), line(3, 'ЧАШКА ВКУСНОГО ЧАЯ!'))
    else:
        title, line1, line2 = {
            'reminder': ('НАПОМИНАНИЕ', 'ПОРА СДЕЛАТЬ ПЕРЕРЫВ', 'И ВЫПИТЬ ВОДЫ'),
            'calendar-reminder': ('СКОРО СОБЫТИЕ', '18:30 СЕМЕЙНЫЙ УЖИН', 'ЧЕРЕЗ 15 МИНУТ'),
            'warning': ('ВНИМАНИЕ!', 'ПРОВЕРЬТЕ ОКНО', 'ОНО ОСТАЛОСЬ ОТКРЫТО'),
            'leak': ('АВАРИЯ!', 'ОБНАРУЖЕНА ПРОТЕЧКА', 'ПРОВЕРЬТЕ КУХНЮ'),
        }[screen]
        c.rectangle((0, 0, 139, 31))
        c.text((4, 3), line(1, title))
        c.text((4, 12), line(2, line1))
        c.text((4, 21), line(3, line2))
    return c
