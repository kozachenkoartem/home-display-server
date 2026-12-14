from datetime import date as Date
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .screens import (HOME_ICON_SIZE, HOME_ICON_X, HOME_TEMP_X, HOME_WIDE_ICON_X,
                      HOME_WIDE_TEMP_GAP, SCREENS, WEEKDAYS, render, temperature)
from .font_resources import Font, builtin, load_user, save_user, user_dir
from .graphics import Canvas
from .font_resources import draw_text, draw_glyph, text_width
from .weather_provider import WeatherSettings
from .clock_trust import system_clock_synchronized
from .weather_service import WeatherService

STATIC = Path(__file__).parent / 'static'


@asynccontextmanager
async def lifespan(app):
    service = WeatherService(clock_trust=system_clock_synchronized)
    service.start()
    app.state.weather = service
    try:
        yield
    finally:
        service.stop()


app = FastAPI(title='Home Display Server', lifespan=lifespan)
app.mount('/static', StaticFiles(directory=STATIC), name='static')


class FrameRequest(BaseModel):
    screen: str = 'home'
    layout: int = Field(default=0, ge=0, le=4)
    time: str = Field(default='12:34', pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    date: Date = Date(2026, 12, 10)
    current: int | None = Field(default=5, ge=-99, le=99)
    low: int | None = Field(default=-2, ge=-99, le=99)
    high: int | None = Field(default=8, ge=-99, le=99)
    pressure: int = Field(default=752, ge=650, le=850)
    weather: Literal['sun', 'partly_cloudy', 'cloud', 'rain', 'snow', 'fog', 'storm'] | None = 'sun'
    line1: str = Field(default='', max_length=22)
    line2: str = Field(default='', max_length=22)
    line3: str = Field(default='', max_length=22)
    history: list[int] = Field(default_factory=list, max_length=40)


class FontSave(BaseModel):
    font: Font
    revision: str | None = None


class PreviewRequest(BaseModel):
    frame: FrameRequest
    font: Font


class HomeFonts(BaseModel):
    clock: Font
    current: Font
    date: Font
    range: Font
    icons: Font


class CompositionRequest(BaseModel):
    frame: FrameRequest
    fonts: HomeFonts


class ScreenFontSelection(BaseModel):
    clock: str
    current: str
    date: str
    range: str
    icons: str


@app.get('/')
def index():
    return FileResponse(STATIC / 'index.html')


@app.get('/font-editor')
def font_editor():
    return FileResponse(STATIC / 'font-editor.html')


@app.get('/weather')
def weather_settings_page():
    return FileResponse(STATIC / 'weather.html')


def weather_service(request: Request):
    service = getattr(request.app.state, 'weather', None)
    if service is None:
        raise HTTPException(503, 'Сервис погоды не запущен')
    return service


@app.get('/api/weather')
def weather_status(request: Request, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return weather_service(request).status()


@app.put('/api/weather/settings')
def weather_settings(settings: WeatherSettings, request: Request):
    try:
        weather_service(request).configure(settings)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(500, 'Не удалось сохранить настройки погоды') from exc
    return {'ok': True}


@app.post('/api/weather/refresh')
def weather_refresh(request: Request):
    accepted, description = weather_service(request).refresh()
    if not accepted:
        raise HTTPException(429, description)
    return {'message': description}


@app.get('/api/fonts')
def fonts():
    directory = user_dir()
    return {'builtin': ['clock-round', 'clock-bold', 'clock-square', 'small', 'temperature-medium', 'weather', 'weather-large'],
            'user': sorted(p.stem for p in directory.glob('*.json')) if directory.exists() else []}


@app.get('/api/screen-fonts')
def screen_fonts(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    path = user_dir().parent / 'screen-fonts.json'
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise HTTPException(500, 'Не удалось прочитать настройки шрифтов экрана') from exc
    try:
        if len(content) > 16384:
            raise ValueError('Файл настроек слишком большой')
        selection = ScreenFontSelection.model_validate_json(content)
        available = set(fonts()['builtin'])
        selected = {}
        for slot, path in selection.model_dump().items():
            source, separator, name = path.partition('/')
            if not separator:
                raise ValueError('Некорректный источник набора')
            if source == 'builtin' and name in available:
                selected[slot] = builtin(name)
            elif source == 'user':
                selected[slot] = load_user(name)[0]
            else:
                raise ValueError('Неизвестный источник набора')
        return HomeFonts.model_validate(selected)
    except (ValueError, OSError) as exc:
        raise HTTPException(500, 'Не удалось загрузить выбранные шрифты экрана') from exc


@app.post('/api/fonts/validate')
def validate_font(font: Font):
    return font


@app.post('/api/fonts/png')
def font_png(font: Font):
    glyphs = sorted(font.glyphs.items())
    if not glyphs:
        raise HTTPException(422, 'Набор пуст')
    cell_width = max(g.width for _, g in glyphs)
    cell_height = max(g.height for _, g in glyphs)
    canvas = Canvas(cell_width * len(glyphs), cell_height)
    for index, (_, glyph) in enumerate(glyphs):
        for y, row in enumerate(glyph.pixels):
            for x, bit in enumerate(row):
                if bit == '1':
                    canvas.image.putpixel((index * cell_width + x, y), 1)
    return Response(content=canvas.png(), media_type='image/png')


@app.get('/api/fonts/builtin/{name}')
def get_builtin(name: Literal['clock-round', 'clock-bold', 'clock-square', 'small', 'temperature-medium', 'weather', 'weather-large']):
    return {'font': builtin(name), 'revision': None}


@app.get('/api/fonts/user/{name}')
def get_user(name: str):
    try:
        font, revision = load_user(name)
        return {'font': font, 'revision': revision}
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(404, str(exc)) from exc


@app.put('/api/fonts/user/{name}')
def put_user(name: str, request: FontSave):
    try:
        return {'revision': save_user(name, request.font, request.revision)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, 'Ошибка сохранения ресурса') from exc


def check_text(font, value, x, y, bounds, label):
    pen = x
    for index, key in enumerate(value):
        glyph = font.glyphs.get(key)
        if glyph is None:
            raise HTTPException(422, f'{label}: нет символа {key!r}')
        top = y + font.baseline - glyph.baseline
        if (pen < bounds[0] or top < bounds[1] or pen + glyph.width > bounds[2]
                or top + glyph.height > bounds[3]):
            raise HTTPException(422, f'{label}: символы не помещаются')
        if index < len(value) - 1 and glyph.width > glyph.advance + font.spacing:
            raise HTTPException(422, f'{label}: символы перекрываются')
        pen += glyph.advance + (font.spacing if index < len(value) - 1 else 0)
    if pen > bounds[2]:
        raise HTTPException(422, f'{label}: текст не помещается')


@app.post('/api/fonts/composition/{format}')
def font_composition(format: Literal['png', 'bin'], request: CompositionRequest):
    fonts, frame = request.fonts, request.frame
    if frame.layout != 0:
        raise HTTPException(422, 'Композиция доступна для первого варианта экрана')
    for name, font, role in [('часы', fonts.clock, 'clock'), ('температура', fonts.current, 'temperature'),
                             ('дата', fonts.date, 'temperature'), ('прогноз', fonts.range, 'temperature'),
                             ('погода', fonts.icons, 'icons')]:
        if font.role != role:
            raise HTTPException(422, f'{name}: неподходящий тип набора')
    clock_end = 3 + text_width(fonts.clock, frame.time)
    wide_clock = clock_end > 67
    x = clock_end + HOME_WIDE_TEMP_GAP if wide_clock else HOME_TEMP_X
    icon_x = HOME_WIDE_ICON_X if wide_clock else HOME_ICON_X
    check_text(fonts.clock, frame.time, 3, 1, (3, 1, x - HOME_WIDE_TEMP_GAP if wide_clock else 67, 23), 'Часы')
    day = frame.date
    date_text = f'{WEEKDAYS[day.weekday()]} {day.day:02}.{day.month:02}'
    check_text(fonts.date, date_text, 3, 24, (3, 24, 67, 31), 'Дата')
    current_right = HOME_WIDE_ICON_X - 1 if wide_clock else 138
    if frame.current is not None:
        current = temperature(frame.current)
        check_text(fonts.current, current, x, 2, (x, 2, current_right, 21), 'Температура')
        degree_x = x + text_width(fonts.current, current) + 1
        check_text(fonts.range, '°', degree_x, 2, (x, 2, current_right, 21), 'Знак градуса')
        for value in range(-99, 100):
            label = temperature(value)
            check_text(fonts.current, label, x, 2, (x, 2, current_right, 21), 'Температура')
            degree_x = x + text_width(fonts.current, label) + 1
            check_text(fonts.range, '°', degree_x, 2, (x, 2, current_right, 21), 'Знак градуса')
    if frame.low is not None and frame.high is not None:
        lo, hi = sorted((frame.low, frame.high))
        low, high = temperature(lo), temperature(hi)
        low_width, high_width = text_width(fonts.range, low), text_width(fonts.range, high)
        if 68 + low_width + 6 > 138 - high_width - 3:
            raise HTTPException(422, 'Прогноз: подписи не оставляют места для шкалы')
        check_text(fonts.range, low, 68, 23, (68, 23, 138, 31), 'Минимум')
        check_text(fonts.range, high, 138 - high_width, 23, (68, 23, 138, 31), 'Максимум')
    icon = fonts.icons.glyphs.get(frame.weather) if frame.weather else None
    if (icon is not None and (icon.width > HOME_ICON_SIZE or icon.height > HOME_ICON_SIZE
            or not 0 <= fonts.icons.baseline - icon.baseline <= HOME_ICON_SIZE - icon.height)):
        raise HTTPException(422, 'Погода: пиктограмма не помещается')
    data = frame.model_dump(mode='json')
    data['preview_fonts'] = fonts
    image = render('home', data)
    return Response(content=image.png() if format == 'png' else image.framebuffer(),
                    media_type='image/png' if format == 'png' else 'application/octet-stream')


@app.post('/api/fonts/preview/{format}')
def font_preview(format: Literal['png', 'bin'], request: PreviewRequest):
    font, frame = request.font, request.frame
    data = frame.model_dump(mode='json')
    data['screen'] = 'home'
    data['preview_font'] = font
    layout = frame.layout
    if font.role == 'clock':
        value = frame.time
        x = (3, 3, 3, 5, 5)[layout]
        y, bounds = 1, (x, 1, (67, 58, 68, 61, 61)[layout], 23)
        scale = 1
    elif font.role == 'temperature':
        if frame.current is None:
            raise HTTPException(422, 'Для предпросмотра шрифта нужна температура')
        value = f'{frame.current:+d}'
        x, y = (HOME_TEMP_X, 84, 69, 69, 69)[layout], 2
        bounds = (x, 2, 138 if layout == 0 else 124 if layout == 1 else 121, 21)
        scale = 2
    else:
        if frame.weather is None:
            raise HTTPException(422, 'Для предпросмотра выберите погоду')
        value = frame.weather
        x, y = (124 if layout in (2, 3, 4) else 68), 3
        bounds = (x, y, x + HOME_ICON_SIZE, y + HOME_ICON_SIZE) if layout == 0 else (x, y, x + 11, y + 12)
        scale = 1
    keys = [value] if font.role == 'icons' else list(value)
    if font.role == 'temperature':
        keys += list('°' + ''.join(f'{value:+d}' for value in (frame.low, frame.high) if value is not None))
    if any(key not in font.glyphs for key in keys):
        raise HTTPException(422, 'В наборе отсутствуют необходимые символы')
    if font.role != 'icons':
        for key in keys:
            g = font.glyphs[key]
            if g.width > g.advance + font.spacing:
                raise HTTPException(422, 'Символы перекрываются: увеличьте шаг')
    for key in keys:
        g = font.glyphs[key]
        glyph_scale = 1 if font.role == 'icons' or key == '°' else scale
        top = y + (font.baseline - g.baseline) * glyph_scale
        if top < bounds[1] or top + g.height * glyph_scale > bounds[3]:
            raise HTTPException(422, 'Символ не помещается по высоте')
    if font.role == 'icons':
        if font.glyphs[value].width > bounds[2] - x:
            raise HTTPException(422, 'Пиктограмма не помещается по ширине')
    else:
        width = text_width(font, value, scale)
        if font.role == 'temperature':
            width += 1 + font.glyphs['°'].width
        if x + width > bounds[2]:
            raise HTTPException(422, 'Шрифт не помещается по ширине')
    check = Canvas(512, 128)
    if font.role == 'icons':
        draw_glyph(check, font, value, x, y)
    else:
        draw_text(check, font, value, x, y, scale)
        if font.role == 'temperature':
            draw_glyph(check, font, '°', x + text_width(font, value, scale) + 1, y)
    box = check.image.getbbox()
    if box and (box[0] < bounds[0] or box[1] < bounds[1] or box[2] > bounds[2] or box[3] > bounds[3]):
        raise HTTPException(422, 'Шрифт не помещается в отведённую область экрана')
    if font.role == 'temperature' and frame.low is not None and frame.high is not None:
        low, high = sorted((frame.low, frame.high))
        low_label, high_label = f'{low:+d}', f'{high:+d}'
        low_width, high_width = text_width(font, low_label), text_width(font, high_label)
        if low_width + high_width > 58:
            raise HTTPException(422, 'Подписи температур не оставляют места для шкалы')
        for label in (low_label, high_label):
            for key in label:
                g = font.glyphs[key]
                if 23 + font.baseline - g.baseline < 23 or 23 + font.baseline - g.baseline + g.height > 31:
                    raise HTTPException(422, 'Подписи температур не помещаются по высоте')
    image = render('home', data)
    return Response(content=image.png() if format == 'png' else image.framebuffer(),
                    media_type='image/png' if format == 'png' else 'application/octet-stream')


@app.get('/api/screens')
def screens():
    return [{'id': key, 'name': value} for key, value in SCREENS.items()]


@app.post('/api/frame/{format}')
def frame(format: Literal['png', 'bin'], request: FrameRequest):
    if request.screen not in SCREENS:
        raise HTTPException(404, 'Unknown screen')
    data = request.model_dump(mode='json')
    image = render(request.screen, data)
    return Response(content=image.png() if format == 'png' else image.framebuffer(),
                    media_type='image/png' if format == 'png' else 'application/octet-stream')
