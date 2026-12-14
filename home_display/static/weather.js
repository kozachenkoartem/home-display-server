'use strict';
const $ = id => document.getElementById(id);
let initialized = false;
let requestSequence = 0, requestController = null;
let freshnessTimer = null;
const display = value => value === null || value === undefined ? '—' : String(value);
function localTime(value, zone) {
  if (!value) return '—';
  return new Date(value).toLocaleTimeString('ru-RU', {timeZone: zone, hour:'2-digit', minute:'2-digit'});
}
function render(data) {
  if (!initialized && data.settings) {
    for (const [id, value] of Object.entries({provider:data.settings.provider, latitude:data.settings.latitude,
      longitude:data.settings.longitude, timezone:data.settings.timezone, model:data.settings.model, interval:data.settings.interval_minutes})) $(id).value=value;
    initialized = true;
  }
  const currentState=data.current_state ?? data.state, forecastState=data.forecast_state ?? data.state;
  const current=currentState === 'fresh' ? data.forecast?.current : null;
  const rows = [['Провайдер',data.settings?.provider], ['Модель',data.settings?.model],
    ['Состояние текущих условий',currentState], ['Состояние прогноза',forecastState],
    ['Последний успех',data.fetched_at], ['Возраст, с',data.age_seconds], ['Последняя ошибка',data.last_error],
    ['Текущая температура, °C',current?.temperature_c], ['Ощущается, °C',current?.feels_like_c],
    ['Код WMO',current?.weather_code], ['Ветер, м/с',current?.wind_m_s],
    ['Давление на уровне моря, гПа',current?.pressure_hpa],
    ['HTTP-попытки с запуска',data.request_count], ['Следующий ручной запрос, с',data.refresh_wait_seconds]];
  $('diagnostics').replaceChildren();
  for (const [name,value] of rows) { const term=document.createElement('dt'), detail=document.createElement('dd');term.textContent=name;detail.textContent=display(value);$('diagnostics').append(term,detail); }
  $('days').replaceChildren();
  for (const day of forecastState === 'fresh' ? data.upcoming_days || [] : []) {
    const row=document.createElement('tr');
    for (const value of [day.date, day.min_c, day.max_c, day.icon, day.precipitation_probability,
      localTime(day.sunrise,data.settings.timezone), localTime(day.sunset,data.settings.timezone)]) {
      const cell=document.createElement('td');cell.textContent=display(value);row.append(cell);
    }
    $('days').append(row);
  }
}
function scheduleFreshness(data, elapsed) {
  if(freshnessTimer)clearTimeout(freshnessTimer);
  freshnessTimer=null;
  const fields=[['current_state','current_remaining_seconds'],['forecast_state','forecast_remaining_seconds'],
    ['today_state','today_remaining_seconds']];
  const remaining=[];
  for(const [state,seconds] of fields) {
    const value=data?.[state] ?? (state === 'today_state' ? (data?.today ? (data?.forecast_state ?? data?.state) : 'unavailable') : data?.state);
    if(value !== 'fresh')continue;
    if(!Number.isFinite(data[seconds]) || data[seconds] < 0)return false;
    remaining.push(data[seconds]*1000);
  }
  if(!remaining.length)return true;
  const delay=Math.min(...remaining)-elapsed;
  if(delay<=0)return false;
  freshnessTimer=setTimeout(()=>{freshnessTimer=null;render({state:'time_unknown'});update();},delay);
  return true;
}
async function update() {
  const id=++requestSequence;
  const started=performance.now();
  if(requestController)requestController.abort();
  const controller=new AbortController();requestController=controller;
  const timeout=setTimeout(()=>controller.abort(),5000);
  try {
    const response=await fetch('/api/weather',{cache:'no-store',signal:controller.signal});
    if(!response.ok)throw Error('Не удалось получить состояние погоды');
    const data=await response.json();if(id===requestSequence){
      render(scheduleFreshness(data,performance.now()-started)?data:{state:'time_unknown'});
    }
  } catch(e) {if(id===requestSequence){if(freshnessTimer)clearTimeout(freshnessTimer);freshnessTimer=null;
    render({state:'unavailable'});$('message').textContent='Не удалось получить состояние погоды';}}
  finally {clearTimeout(timeout);if(id===requestSequence)requestController=null;}
}
$('weatherSettings').addEventListener('submit',async e=>{
  e.preventDefault(); if(!e.target.reportValidity())return;
  const settings={provider:$('provider').value,latitude:$('latitude').valueAsNumber,longitude:$('longitude').valueAsNumber,
    timezone:$('timezone').value,model:$('model').value,interval_minutes:$('interval').valueAsNumber};
  try {const response=await fetch('/api/weather/settings',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(settings)});
    if(!response.ok)throw Error('Проверьте координаты, часовой пояс и интервал');initialized=true;$('message').textContent='Настройки сохранены';await update();
  }catch(error){$('message').textContent=error.message;}
});
$('refresh').onclick=async()=>{try{const response=await fetch('/api/weather/refresh',{method:'POST'}), data=await response.json();
  $('message').textContent=response.ok?data.message:(typeof data.detail==='string'?data.detail:'Ошибка обновления');await update();
}catch(error){$('message').textContent='Не удалось запросить обновление';}};
update(); setInterval(update,10000);
