import json
from pathlib import Path
import shutil
import subprocess

import pytest


NODE = shutil.which('node')
APP = Path(__file__).resolve().parents[1] / 'home_display/static/app.js'
WEATHER = Path(__file__).resolve().parents[1] / 'home_display/static/weather.js'


@pytest.mark.skipif(NODE is None, reason='Node.js нужен для проверки браузерной логики')
@pytest.mark.parametrize('app', [APP, WEATHER])
def test_missing_today_deadline_fails_closed_when_forecast_is_fresh(app):
    script = r'''
const vm=require('node:vm'); const fs=require('node:fs');
const elements=new Map();
const document={getElementById(id){if(!elements.has(id))elements.set(id,{value:'',getContext:()=>({}),
  addEventListener:()=>{},classList:{toggle:()=>{}}});return elements.get(id)},
  addEventListener:()=>{},createElement:()=>({})};
const sandbox={document,fetch:()=>new Promise(()=>{}),AbortController,setTimeout:()=>0,clearTimeout:()=>{},
  setInterval:()=>0,performance:{now:()=>1000},console,Date,Intl,Number,Math};
vm.createContext(sandbox); vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),sandbox);
sandbox.testData={state:'stale',current_state:'stale',forecast_state:'fresh',
  forecast_remaining_seconds:600,today:{min_c:-2,max_c:7}};
console.log(JSON.stringify(vm.runInContext('scheduleFreshness(testData,0)',sandbox)));
'''
    completed = subprocess.run([NODE, '-e', script, str(app)], capture_output=True, text=True, check=True)
    assert json.loads(completed.stdout) is False


@pytest.mark.skipif(NODE is None, reason='Node.js нужен для проверки браузерной логики')
@pytest.mark.parametrize(('state', 'current_state', 'forecast_state', 'current_visible', 'forecast_visible'), [
    ('stale', None, None, False, False),
    ('time_unknown', None, None, False, False),
    ('unavailable', None, None, False, False),
    ('fresh', None, None, True, True),
    ('stale', 'stale', 'fresh', False, True),
    ('stale', 'fresh', 'stale', True, False),
])
def test_unfresh_weather_is_not_rendered_in_live_frames(state, current_state, forecast_state,
                                                        current_visible, forecast_visible):
    script = r'''
const vm = require('node:vm');
const fs = require('node:fs');
const elements = new Map();
const values = {screen:'home', layout:'0', time:'12:00', date:'2030-01-15', current:'5',
  low:'-2', high:'8', pressure:'752', weather:'sun', line1:'', line2:'', line3:'', history:'', weatherMode:'live'};
const document = {getElementById(id) {
  if (!elements.has(id)) elements.set(id, {value: values[id] ?? '', getContext:()=>({}),
    addEventListener:()=>{}, classList:{toggle:()=>{}}});
  return elements.get(id);
}, addEventListener:()=>{}};
const sandbox = {document, fetch:()=>new Promise(()=>{}), AbortController, setTimeout, clearTimeout,
  setInterval, console, Date, Intl, Number, Math};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
const input = JSON.parse(process.argv[2]);
sandbox.testStatus = input;
const result = vm.runInContext('snapshot(testStatus, "live")', sandbox);
const hourly = vm.runInContext('weatherLines("hourly", testStatus)', sandbox);
const daily = vm.runInContext('weatherLines("daily", testStatus)', sandbox);
console.log(JSON.stringify({result, hourly, daily}));
'''
    status = {'state': state, 'settings': {'timezone': 'UTC'},
              'forecast': {'current': {'temperature_c': 11, 'icon': 'sun'}},
              'today': {'min_c': 2, 'max_c': 15},
              'upcoming_hours': [{'valid_at': '2030-01-15T12:00:00Z', 'temperature_c': 11,
                                  'icon': 'sun', 'precipitation_probability': 0}],
              'upcoming_days': [{'date': '2030-01-15', 'min_c': 2, 'max_c': 15, 'icon': 'sun'}]}
    if current_state is not None:
        status['current_state'] = current_state
    if forecast_state is not None:
        status['forecast_state'] = forecast_state
    completed = subprocess.run([NODE, '-e', script, str(APP), json.dumps(status)], capture_output=True, text=True, check=True)
    result = json.loads(completed.stdout)
    assert result['result']['current'] == (11 if current_visible else None)
    assert result['result']['low'] == (2 if forecast_visible else None)
    assert result['result']['high'] == (15 if forecast_visible else None)
    assert result['result']['weather'] == ('sun' if current_visible else None)
    assert (result['hourly'][0] != 'НЕТ ДАННЫХ') is forecast_visible
    assert (result['daily'][0] != 'НЕТ ДАННЫХ') is forecast_visible


@pytest.mark.skipif(NODE is None, reason='Node.js нужен для проверки браузерной логики')
def test_weather_settings_page_distinguishes_current_and_forecast_freshness():
    script = r'''
const vm = require('node:vm');
const fs = require('node:fs');
const elements = new Map();
function element() { return {value:'', children:[], textContent:'',
  addEventListener:()=>{}, replaceChildren(){this.children=[]}, append(...items){this.children.push(...items)}}; }
const document = {getElementById(id) {if(!elements.has(id))elements.set(id,element());return elements.get(id)},
  createElement:()=>element()};
const sandbox = {document, fetch:()=>new Promise(()=>{}), setInterval:()=>0,
  setTimeout:()=>0, clearTimeout:()=>{}, AbortController, performance:{now:()=>1000}, console, Date, Intl};
vm.createContext(sandbox); vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
const data = {settings:{provider:'open-meteo',model:'best_match',timezone:'UTC'}, state:'stale',
  current_state:'stale', forecast_state:'fresh', forecast:{current:{temperature_c:11,icon:'sun'}},
  upcoming_days:[{date:'2030-01-15',min_c:2,max_c:15,icon:'sun',precipitation_probability:0,sunrise:null,sunset:null}]};
sandbox.testData=data;
vm.runInContext('render(testData)', sandbox);
const rows=elements.get('diagnostics').children.map(item=>item.textContent);
const freshCount=elements.get('days').children.length;
data.forecast_state='time_unknown'; vm.runInContext('render(testData)', sandbox);
console.log(JSON.stringify({rows,freshCount,unknownCount:elements.get('days').children.length}));
'''
    completed = subprocess.run([NODE, '-e', script, str(WEATHER)], capture_output=True, text=True, check=True)
    result = json.loads(completed.stdout)
    rows = dict(zip(result['rows'][::2], result['rows'][1::2]))
    assert rows['Текущая температура, °C'] == '—'
    assert rows['Состояние текущих условий'] == 'stale'
    assert rows['Состояние прогноза'] == 'fresh'
    assert result['freshCount'] == 1
    assert result['unknownCount'] == 0


@pytest.mark.skipif(NODE is None, reason='Node.js нужен для проверки браузерной логики')
def test_weather_settings_page_ignores_out_of_order_response():
    script = r'''
const vm = require('node:vm'); const fs = require('node:fs');
const elements = new Map(), requests = [];
function element() {return {value:'',children:[],textContent:'',addEventListener:()=>{},
  replaceChildren(){this.children=[]},append(...items){this.children.push(...items)}};}
const document={getElementById(id){if(!elements.has(id))elements.set(id,element());return elements.get(id)},
  createElement:()=>element()};
const sandbox={document,fetch:()=>new Promise(resolve=>requests.push(resolve)),setInterval:()=>0,
  setTimeout:()=>0,clearTimeout:()=>{},AbortController,performance:{now:()=>1000},console,Date,Intl};
vm.createContext(sandbox); vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),sandbox);
vm.runInContext('update()',sandbox);
const status=state=>({ok:true,json:async()=>({settings:null,state,current_state:state,forecast_state:state})});
(async()=>{
  requests[1](status('stale')); await new Promise(setImmediate);
  requests[0](status('fresh')); await new Promise(setImmediate);
  const rows=elements.get('diagnostics').children.map(item=>item.textContent);
  console.log(JSON.stringify(rows));
})();
'''
    completed = subprocess.run([NODE, '-e', script, str(WEATHER)], capture_output=True, text=True, check=True)
    rows = json.loads(completed.stdout)
    values = dict(zip(rows[::2], rows[1::2]))
    assert values['Состояние текущих условий'] == 'stale'


@pytest.mark.skipif(NODE is None, reason='Node.js нужен для проверки браузерной логики')
def test_weather_settings_page_clears_previous_values_after_request_failure():
    script = r'''
const vm=require('node:vm'); const fs=require('node:fs');
const elements=new Map();
function element(){return {value:'',children:[],textContent:'',addEventListener:()=>{},
  replaceChildren(){this.children=[]},append(...items){this.children.push(...items)}};}
const document={getElementById(id){if(!elements.has(id))elements.set(id,element());return elements.get(id)},
  createElement:()=>element()};
const sandbox={document,fetch:()=>Promise.reject(new Error('offline')),setInterval:()=>0,
  setTimeout:()=>0,clearTimeout:()=>{},AbortController,performance:{now:()=>1000},console,Date,Intl};
vm.createContext(sandbox); vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),sandbox);
sandbox.testData={settings:{timezone:'UTC'},state:'fresh',forecast:{current:{temperature_c:11}},upcoming_days:[]};
vm.runInContext('render(testData)',sandbox);
(async()=>{await vm.runInContext('update()',sandbox);
 const rows=elements.get('diagnostics').children.map(item=>item.textContent);
 console.log(JSON.stringify(rows));})();
'''
    completed = subprocess.run([NODE, '-e', script, str(WEATHER)], capture_output=True, text=True, check=True)
    rows = json.loads(completed.stdout)
    values = dict(zip(rows[::2], rows[1::2]))
    assert values['Текущая температура, °C'] == '—'
    assert values['Состояние текущих условий'] == 'unavailable'


@pytest.mark.skipif(NODE is None, reason='Node.js нужен для проверки браузерной логики')
def test_weather_settings_page_hides_values_at_freshness_deadline():
    script = r'''
const vm=require('node:vm'); const fs=require('node:fs');
const elements=new Map(), timers=[]; let calls=0;
function element(){return {value:'',children:[],textContent:'',addEventListener:()=>{},
  replaceChildren(){this.children=[]},append(...items){this.children.push(...items)}};}
const document={getElementById(id){if(!elements.has(id))elements.set(id,element());return elements.get(id)},
  createElement:()=>element()};
const status={settings:null,state:'fresh',current_state:'fresh',forecast_state:'fresh',today_state:'unavailable',
  current_remaining_seconds:2,forecast_remaining_seconds:10,forecast:{current:{temperature_c:11}},upcoming_days:[]};
const sandbox={document,fetch:()=>++calls===1?Promise.resolve({ok:true,json:async()=>status}):new Promise(()=>{}),
  setInterval:()=>0,setTimeout:(fn,delay)=>{const t={fn,delay,active:true};timers.push(t);return t},
  clearTimeout:t=>{if(t)t.active=false},AbortController,performance:{now:()=>1000},console,Date,Intl};
vm.createContext(sandbox); vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),sandbox);
(async()=>{await new Promise(setImmediate); const t=timers.find(x=>x.active && x.delay===2000);
 if(t)t.fn(); const rows=elements.get('diagnostics').children.map(item=>item.textContent);
 console.log(JSON.stringify({scheduled:!!t,rows}));})();
'''
    completed = subprocess.run([NODE, '-e', script, str(WEATHER)], capture_output=True, text=True, check=True)
    result = json.loads(completed.stdout)
    values = dict(zip(result['rows'][::2], result['rows'][1::2]))
    assert result['scheduled'] is True
    assert values['Текущая температура, °C'] == '—'


@pytest.mark.skipif(NODE is None, reason='Node.js нужен для проверки браузерной логики')
def test_failed_live_frame_render_clears_previous_canvas():
    script = r'''
const vm=require('node:vm'); const fs=require('node:fs'); let clears=0;
const elements=new Map();
const values={screen:'home',layout:'1',time:'12:00',date:'2030-01-15',current:'5',low:'-2',high:'8',
  pressure:'752',weather:'sun',line1:'',line2:'',line3:'',history:'',weatherMode:'live'};
const context={clearRect:()=>{clears++}};
const document={getElementById(id){if(!elements.has(id))elements.set(id,{value:values[id]??'',
  getContext:()=>context,checkValidity:()=>true,addEventListener:()=>{},classList:{toggle:()=>{}}});
  return elements.get(id)},addEventListener:()=>{}};
const sandbox={document,fetch:()=>new Promise(()=>{}),AbortController,setTimeout,clearTimeout,setInterval,
  console,Date,Intl,Number,Math,structuredClone};
vm.createContext(sandbox); vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),sandbox);
vm.runInContext('visibleSnapshot={screen:"home"}; fetchFrame=()=>Promise.reject(new Error("offline"))',sandbox);
(async()=>{await vm.runInContext('update()',sandbox);
  console.log(JSON.stringify({clears,visible:vm.runInContext('visibleSnapshot',sandbox)}));})();
'''
    completed = subprocess.run([NODE, '-e', script, str(APP)], capture_output=True, text=True, check=True)
    result = json.loads(completed.stdout)
    assert result['clears'] > 0
    assert result['visible'] is None


@pytest.mark.skipif(NODE is None, reason='Node.js нужен для проверки браузерной логики')
def test_live_frame_is_invalidated_at_server_freshness_deadline():
    script = r'''
const vm=require('node:vm'); const fs=require('node:fs'); let clears=0, calls=0;
const elements=new Map(), timers=[];
const values={screen:'home',layout:'1',time:'12:00',date:'2030-01-15',current:'5',low:'-2',high:'8',
  pressure:'752',weather:'sun',line1:'',line2:'',line3:'',history:'',weatherMode:'live'};
const context={clearRect:()=>{clears++}};
const document={getElementById(id){if(!elements.has(id))elements.set(id,{value:values[id]??'',
  getContext:()=>context,checkValidity:()=>true,addEventListener:()=>{},classList:{toggle:()=>{}}});
  return elements.get(id)},addEventListener:()=>{}};
const status={state:'fresh',current_state:'fresh',forecast_state:'fresh',today_state:'fresh',
  current_remaining_seconds:2,forecast_remaining_seconds:10,today_remaining_seconds:10,
  settings:{timezone:'UTC'},forecast:{current:{temperature_c:4,icon:'cloud'}},today:{min_c:-2,max_c:7}};
const sandbox={document,fetch:(url)=>{if(url==='/api/weather' && ++calls===1)
    return Promise.resolve({ok:true,json:async()=>status}); return new Promise(()=>{});},
  AbortController,setTimeout:(fn,delay)=>{const t={fn,delay,active:true};timers.push(t);return t},
  clearTimeout:t=>{if(t)t.active=false},setInterval:()=>0,performance:{now:()=>1000},
  console,Date,Intl,Number,Math,structuredClone};
vm.createContext(sandbox); vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),sandbox);
vm.runInContext('visibleSnapshot={screen:"home"}',sandbox);
(async()=>{await vm.runInContext('updateWeather()',sandbox);
  const deadline=timers.find(t=>t.active && t.delay===2000);
  if(deadline)deadline.fn();
  console.log(JSON.stringify({scheduled:!!deadline,clears,visible:vm.runInContext('visibleSnapshot',sandbox)}));})();
'''
    completed = subprocess.run([NODE, '-e', script, str(APP)], capture_output=True, text=True, check=True)
    result = json.loads(completed.stdout)
    assert result['scheduled'] is True
    assert result['clears'] > 0
    assert result['visible'] is None
