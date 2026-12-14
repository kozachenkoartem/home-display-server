'use strict';
const $ = id => document.getElementById(id);
const WIDTH = 140, HEIGHT = 32;
const canvas = $('canvas'), ctx = canvas.getContext('2d');
const grid = $('gridCanvas'), gridCtx = grid.getContext('2d');
let screens = [], sequence = 0, visibleSnapshot = null, visibleFonts = null, weatherStatus = null, forecastPage = 0;
let visibleWeather = null, visibleMode = 'live', weatherSequence = 0, weatherController = null;
let freshnessTimer = null;

const rounded = value => value === null || value === undefined ? null : Math.sign(value) * Math.floor(Math.abs(value) + 0.5);
const signed = value => {const result=rounded(value);return result === null ? '--' : `${result >= 0 ? '+' : ''}${result}`;};
const iconLabel = {sun:'ЯСНО',partly_cloudy:'ОБЛ',cloud:'ОБЛ',rain:'ДОЖДЬ',snow:'СНЕГ',fog:'ТУМАН',storm:'ГРОЗА'};

function weatherLines(screen, status = weatherStatus, page = forecastPage) {
  if ((status?.forecast_state ?? status?.state) !== 'fresh' || !status?.forecast) return ['НЕТ ДАННЫХ',' ', ' '];
  if (screen === 'hourly') {
    const zone=status.settings.timezone;
    const values=status.upcoming_hours.slice(0,3).map(hour => {
      const time = new Intl.DateTimeFormat('ru-RU',{timeZone:zone,hour:'2-digit',hourCycle:'h23'}).format(new Date(hour.valid_at));
      const probability=hour.precipitation_probability === null ? '--' : `${Math.round(hour.precipitation_probability)}%`;
      return `${time}:00 ${signed(hour.temperature_c)} ${iconLabel[hour.icon] || '?'} ${probability}`;
    });
    return Array.from({length:3},(_,i)=>values[i] || (i===0?'НЕТ ДАННЫХ':' '));
  }
  const days=status.upcoming_days.slice(page*3,page*3+3);
  if (!days.length) return ['НЕТ ДАННЫХ',' ', ' '];
  return Array.from({length:3},(_,i)=>{
    const day=days[i];if(!day)return ' ';
    const name=new Intl.DateTimeFormat('ru-RU',{timeZone:'UTC',weekday:'short'}).format(new Date(day.date+'T12:00:00Z')).replace('.','').toUpperCase();
    return `${name} ${signed(day.min_c)} ${signed(day.max_c)} ${iconLabel[day.icon] || '?'}`;
  });
}

function snapshot(status = weatherStatus, mode = $('weatherMode').value) {
  const data = {screen: $('screen').value, layout: Number($('layout').value), time: $('time').value,
    date: $('date').value, current: Number($('current').value), low: Number($('low').value),
    high: Number($('high').value), pressure: Number($('pressure').value), weather: $('weather').value || null,
    line1: $('line1').value, line2: $('line2').value, line3: $('line3').value,
    history: $('history').value.trim() ? $('history').value.split(',').map(v => Number(v.trim())) : []};
  if (mode === 'live') {
    const current=(status?.current_state ?? status?.state) === 'fresh' ? status?.forecast?.current : null;
    const today=(status?.forecast_state ?? status?.state) === 'fresh' ? status?.today : null;
    data.current=rounded(current?.temperature_c);data.low=rounded(today?.min_c);data.high=rounded(today?.max_c);
    data.weather=current?.icon || null;
    const now=new Date(), local=new Date(now.getTime()-now.getTimezoneOffset()*60000);
    data.date=status?.local_date || local.toISOString().slice(0,10);
    data.time=status?.local_time || local.toISOString().slice(11,16);
    if (data.screen === 'hourly' || data.screen === 'daily') {
      const lines=weatherLines(data.screen,status); [data.line1,data.line2,data.line3]=lines;
    }
  }
  return data;
}
function drawGrid() {
  const scale = Number($('scale').value);
  canvas.style.width = `${WIDTH * scale}px`; canvas.style.height = `${HEIGHT * scale}px`;
  grid.width = WIDTH * scale; grid.height = HEIGHT * scale;
  if (!$('grid').checked || scale === 1) return;
  gridCtx.strokeStyle = 'rgba(0,0,0,.42)'; gridCtx.lineWidth = 1;
  gridCtx.beginPath();
  for (let x = scale; x < grid.width; x += scale) { gridCtx.moveTo(x + .5, 0); gridCtx.lineTo(x + .5, grid.height); }
  for (let y = scale; y < grid.height; y += scale) { gridCtx.moveTo(0, y + .5); gridCtx.lineTo(grid.width, y + .5); }
  gridCtx.stroke();
}
async function loadScreenFonts() {
  const response = await fetch('/api/screen-fonts', {cache: 'no-store'});
  if (!response.ok) throw new Error('Не удалось загрузить шрифты главного экрана');
  return response.json();
}
function fetchFrame(format, data, fonts) {
  const composition = data.screen === 'home' && data.layout === 0 && fonts !== null;
  return fetch(composition ? `/api/fonts/composition/${format}` : `/api/frame/${format}`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(composition ? {frame: data, fonts} : data)
  });
}
function invalidateFrame() {
  ctx.clearRect(0, 0, WIDTH, HEIGHT);
  visibleSnapshot = null; visibleFonts = null; visibleWeather = null;
  $('bytes').textContent = ''; $('hex').textContent = '';
  $('weatherState').textContent = 'Кадр недоступен';
}
async function update() {
  const id = ++sequence;
  const mode=$('weatherMode').value, status=weatherStatus ? structuredClone(weatherStatus) : null;
  if (mode === 'live' && (!status || (status.current_state ?? status.state) !== 'fresh' ||
      (status.forecast_state ?? status.state) !== 'fresh')) invalidateFrame();
  if (!$('data').checkValidity()) return;
  const data = snapshot(status,mode);
  if (data.history.length && (data.history.length < 2 || data.history.length > 40 ||
      $('history').value.split(',').some(v => !/^-?\d+$/.test(v.trim())))) {
    $('error').textContent = 'История: от 2 до 40 целых чисел через запятую'; return;
  }
  try {
    const fonts = data.screen === 'home' && data.layout === 0 ? await loadScreenFonts() : null;
    if (id !== sequence) return;
    const response = await fetchFrame('bin', data, fonts);
    if (!response.ok) throw new Error(`Ошибка сервера: ${response.status}`);
    const bytes = new Uint8Array(await response.arrayBuffer());
    if (id !== sequence) return;
    if (bytes.length !== 560) throw new Error('Неверный размер кадра');
    const image = ctx.createImageData(WIDTH, HEIGHT);
    for (let i = 0; i < WIDTH * HEIGHT; i++) {
      const on = (bytes[i >> 3] >> (7 - (i & 7))) & 1;
      image.data.set(on ? [124, 255, 195, 255] : [5, 25, 18, 255], i * 4);
    }
    ctx.putImageData(image, 0, 0);
    $('bytes').textContent = `${bytes.length} байт`;
    $('hex').textContent = Array.from(bytes, (b, i) => b.toString(16).padStart(2, '0') + ((i + 1) % 16 ? ' ' : '\n')).join('');
    visibleSnapshot = data;
    visibleFonts = fonts;
    visibleWeather = status;
    visibleMode = mode;
    describeWeather(status, data, fonts);
    $('error').textContent = '';
  } catch (error) { if (id === sequence) { invalidateFrame(); $('error').textContent = error.message; } }
}
function rotate(direction) {
  const index = screens.findIndex(item => item.id === $('screen').value);
  $('screen').value = screens[(index + direction + screens.length) % screens.length].id;
  forecastPage=0;update();updateForecastButtons();
}
function home() { $('screen').value = 'home'; forecastPage=0; update(); updateForecastButtons(); }
$('left').onclick = () => rotate(-1); $('right').onclick = () => rotate(1); $('press').onclick = home;
document.addEventListener('keydown', event => {
  if (['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName)) return;
  if (event.key === 'ArrowLeft') { event.preventDefault(); rotate(-1); }
  if (event.key === 'ArrowRight') { event.preventDefault(); rotate(1); }
  if ((event.key === 'Enter' || event.key === ' ') && event.target.tagName !== 'BUTTON') { event.preventDefault(); home(); }
});
$('data').addEventListener('input', update);
$('screen').addEventListener('change', () => {forecastPage=0;updateForecastButtons();update();}); $('layout').addEventListener('change', update);
$('weatherMode').addEventListener('change', () => {forecastPage=0;$('demoFields').disabled=$('weatherMode').value==='live';updateForecastButtons();update();});
$('forecastPrev').onclick=()=>{forecastPage=Math.max(0,forecastPage-1);updateForecastButtons();update();};
$('forecastNext').onclick=()=>{forecastPage=Math.min(2,forecastPage+1);updateForecastButtons();update();};
function updateForecastButtons(){const enabled=$('weatherMode').value==='live' && $('screen').value==='daily';$('forecastPrev').hidden=!enabled;$('forecastNext').hidden=!enabled;$('forecastPage').textContent=enabled?`${forecastPage+1} / 3`:'';$('forecastPrev').disabled=forecastPage===0;$('forecastNext').disabled=forecastPage===2;}
function scheduleFreshness(status, elapsed) {
  if(freshnessTimer)clearTimeout(freshnessTimer);
  freshnessTimer=null;
  const fields=[['current_state','current_remaining_seconds'],['forecast_state','forecast_remaining_seconds'],
    ['today_state','today_remaining_seconds']];
  const remaining=[];
  for(const [state,seconds] of fields) {
    const value=status?.[state] ?? (state === 'today_state' ? (status?.today ? (status?.forecast_state ?? status?.state) : 'unavailable') : status?.state);
    if(value !== 'fresh')continue;
    if(!Number.isFinite(status[seconds]) || status[seconds] < 0)return false;
    remaining.push(status[seconds]*1000);
  }
  if(!remaining.length)return true;
  const delay=Math.min(...remaining)-elapsed;
  if(delay<=0)return false;
  freshnessTimer=setTimeout(()=>{freshnessTimer=null;if($('weatherMode').value==='live'){
    ++sequence;invalidateFrame();updateWeather();}},delay);
  return true;
}
async function updateWeather(){
  const id=++weatherSequence;
  const started=performance.now();
  if(weatherController) weatherController.abort();
  const controller=new AbortController();weatherController=controller;
  const timeout=setTimeout(()=>controller.abort(),5000);
  try {const response=await fetch('/api/weather',{cache:'no-store',signal:controller.signal});if(!response.ok)throw Error('Сервис погоды недоступен');
    const data=await response.json();if(id!==weatherSequence)return;
    weatherStatus=scheduleFreshness(data,performance.now()-started)?data:null;
  }catch(error){if(id!==weatherSequence)return;weatherStatus=null;
    if(freshnessTimer)clearTimeout(freshnessTimer);freshnessTimer=null;
    if($('weatherMode').value==='live'){++sequence;invalidateFrame();}}
  finally {clearTimeout(timeout);if(id===weatherSequence)weatherController=null;}
  if($('weatherMode').value==='live')update();
}
function describeWeather(status, frame, fonts){
  if($('weatherMode').value!=='live'){$('weatherState').textContent='Демонстрационные данные';return;}
  const labels={fresh:'Прогноз актуален',stale:'Прогноз устарел',time_unknown:'Свежесть погоды неизвестна: проверьте время',unavailable:'Погода пока недоступна'};
  let text=`${labels[status?.state] || 'Сервис погоды недоступен'} · Open-Meteo`;
  if(status?.forecast?.current && !status.forecast.current.icon)text+=' · погодное состояние неизвестно';
  else if(frame.screen==='home' && frame.weather && fonts && !fonts.icons.glyphs[frame.weather])text+=' · нет пиктограммы для текущей погоды';
  if(status?.last_error)text+=' · '+status.last_error;
  $('weatherState').textContent=text;
}
$('scale').addEventListener('change', drawGrid); $('grid').addEventListener('change', drawGrid);
$('glow').addEventListener('change', () => $('display').classList.toggle('glow', $('glow').checked));
$('data').addEventListener('submit', event => event.preventDefault());
$('download').addEventListener('click', async () => {
  if (!visibleSnapshot) return;
  try {
    const response = await fetchFrame('png', visibleSnapshot, visibleFonts);
    if (!response.ok) throw new Error(`Ошибка сервера: ${response.status}`);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a'); link.href = url; link.download = 'home-display.png'; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { $('error').textContent = error.message; }
});
$('galleryButton').addEventListener('click', async () => {
  if (!visibleSnapshot) return;
  const data = {...visibleSnapshot};
  const galleryWeather = visibleWeather, galleryMode = visibleMode;
  const entries = [{id: 'home', name: 'Главный экран 1', layout: 0},
    {id: 'home', name: 'Главный экран 2', layout: 1}, {id: 'home', name: 'Главный экран 3', layout: 2},
    {id: 'home', name: 'Главный экран 4', layout: 3}, {id: 'home', name: 'Главный экран 5', layout: 4},
    ...screens.filter(item => item.id !== 'home')];
  $('galleryButton').disabled = true;
  try {
    let fonts = visibleFonts, fontError = null;
    if (data.screen !== 'home' || data.layout !== 0) {
      try { fonts = await loadScreenFonts(); }
      catch (error) { fontError = error; }
    }
    const images = await Promise.allSettled(entries.map(async entry => {
      const request = {...data, screen: entry.id, layout: entry.layout ?? data.layout};
      if (galleryMode === 'live' && (entry.id === 'hourly' || entry.id === 'daily')) {
        [request.line1,request.line2,request.line3]=weatherLines(entry.id,galleryWeather,0);
      }
      if (request.screen === 'home' && request.layout === 0 && fontError) throw fontError;
      const response = await fetchFrame('png', request, fonts);
      if (!response.ok) throw new Error(`Ошибка сервера: ${response.status}`);
      return URL.createObjectURL(await response.blob());
    }));
    for (const image of $('gallery').querySelectorAll('img')) URL.revokeObjectURL(image.src);
    $('gallery').replaceChildren();
    entries.forEach((entry, i) => {
      const figure = document.createElement('figure'), caption = document.createElement('figcaption');
      caption.textContent = entry.name; figure.append(caption);
      if (images[i].status === 'fulfilled') {
        const image = document.createElement('img'); image.src = images[i].value; image.alt = entry.name;
        figure.append(image);
      } else {
        const error = document.createElement('p'); error.className = 'preview-error';
        error.textContent = 'Не удалось построить кадр'; figure.append(error);
      }
      $('gallery').append(figure);
    });
  } catch (error) { $('error').textContent = error.message; }
  finally { $('galleryButton').disabled = false; }
});
async function init() {
  const now = new Date(), local = new Date(now.getTime() - now.getTimezoneOffset() * 60000);
  $('date').value = local.toISOString().slice(0, 10); $('time').value = local.toISOString().slice(11, 16);
  try {
    const response = await fetch('/api/screens');
    if (!response.ok) throw new Error(`Ошибка сервера: ${response.status}`);
    screens = await response.json();
    for (const screen of screens) $('screen').add(new Option(screen.name, screen.id));
    $('demoFields').disabled=$('weatherMode').value==='live';drawGrid(); updateForecastButtons(); await update(); updateWeather(); setInterval(updateWeather,30000);
  } catch (error) { $('error').textContent = error.message; }
}
init();
