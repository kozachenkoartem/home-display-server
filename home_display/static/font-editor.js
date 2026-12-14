'use strict';
const $ = id => document.getElementById(id);
const SIZE = 18, clone = value => structuredClone(value);
let font, key = '0', revision = null, opened = null, saved = '', undo = [], redo = [], clipboard = null;
let gesture = null, ttf = null, previewSequence = 0, previewTimer = null, visiblePreview = null, documentId = 0;
const slotConfig = {
  clock: {name:'часы', role:'clock', path:'builtin/clock-round', filename:'clock-font'},
  current: {name:'текущая температура', role:'temperature', path:'builtin/temperature-medium', filename:'temperature-font'},
  date: {name:'дата', role:'temperature', path:'builtin/small', filename:'date-font'},
  range: {name:'минимум / максимум', role:'temperature', path:'builtin/small', filename:'forecast-font'},
  icons: {name:'погода', role:'icons', path:'builtin/weather-large', filename:'weather-icons'}
};
const slotFonts = {}, slotPaths = Object.fromEntries(Object.entries(slotConfig).map(([slot, config]) => [slot, config.path]));
let activeSlot = 'clock', selectionSequence = 0;
const slotSequences = Object.fromEntries(Object.keys(slotConfig).map(slot => [slot, 0]));
const editor = $('editor'), ctx = editor.getContext('2d');
const iconNames = {sun:'Солнце', partly_cloudy:'Переменная облачность', cloud:'Облачно', rain:'Дождь',
  snow:'Снег', fog:'Туман', storm:'Гроза'};
let iconKeysSignature = null;
const glyph = () => font.glyphs[key];
const state = () => JSON.stringify(font);
function message(text) { $('status').textContent = text; }
function dirty() { return state() !== saved; }
function confirmDiscard() { return !dirty() || confirm('Есть несохранённые изменения. Нажмите «Отмена», чтобы сохранить их, или OK, чтобы отбросить.'); }
window.addEventListener('beforeunload', e => { if (font && dirty()) { e.preventDefault(); e.returnValue = ''; } });
function pushUndo() { undo.push(state()); if (undo.length > 100) undo.shift(); redo = []; }
function ensureGlyph() {
  if (!font.glyphs[key]) font.glyphs[key] = {width: 10, height: 22, advance: 11, baseline: 0, pixels: Array(22).fill('0'.repeat(10))};
}
function applyGlyph(data) { font.glyphs[key] = clone(data); refresh(); }
function pixels(g) { return g.pixels.map(row => [...row].map(Number)); }
function setPixels(g, matrix) { g.pixels = matrix.map(row => row.join('')); }
function paint(canvas, g, scale) {
  canvas.width = g.width * scale; canvas.height = g.height * scale;
  const c = canvas.getContext('2d'); c.fillStyle = '#071712'; c.fillRect(0, 0, canvas.width, canvas.height);
  c.fillStyle = '#7cffc3';
  g.pixels.forEach((row, y) => [...row].forEach((v, x) => { if (v === '1') c.fillRect(x * scale, y * scale, scale, scale); }));
}
function refresh() {
  if (!font || !glyph()) return;
  const g = glyph(); $('key').value = key;
  $('iconPickerWrap').hidden = font.role !== 'icons';
  if (font.role === 'icons') {
    const keys = Object.keys(font.glyphs), signature = JSON.stringify(keys);
    if (signature !== iconKeysSignature) {
      $('iconPicker').replaceChildren();
      for (const name of keys) $('iconPicker').add(new Option(Object.hasOwn(iconNames, name) ? iconNames[name] : name, name));
      iconKeysSignature = signature;
    }
    $('iconPicker').value = key;
  }
  for (const [id, value] of Object.entries({width:g.width,height:g.height,advance:g.advance,glyphBaseline:g.baseline,spacing:font.spacing,baseline:font.baseline})) $(id).value = value;
  paint(editor, g, SIZE); ctx.strokeStyle = '#335b48'; ctx.lineWidth = 1; ctx.beginPath();
  for (let x = 0; x <= g.width; x++) { ctx.moveTo(x * SIZE + .5, 0); ctx.lineTo(x * SIZE + .5, editor.height); }
  for (let y = 0; y <= g.height; y++) { ctx.moveTo(0, y * SIZE + .5); ctx.lineTo(editor.width, y * SIZE + .5); }
  ctx.stroke(); paint($('native'), g, 1); paint($('zoom'), g, 6); drawSample(); schedulePreview();
}
function drawSample() {
  const text = [...$('sample').value];
  let x = 0, extent=0, missing = [], top=0, bottom=1;
  for (const ch of text) { if (!font.glyphs[ch]) missing.push(ch); else extent=Math.max(extent,x+font.glyphs[ch].width); x += (font.glyphs[ch]?.advance ?? font.missing_advance) + font.spacing; }
  for (const ch of text) { const g=font.glyphs[ch]; if(g){top=Math.min(top,font.baseline-g.baseline);bottom=Math.max(bottom,font.baseline-g.baseline+g.height);} }
  const canvas = $('textPreview'), c = canvas.getContext('2d'), scale = 4;
  canvas.width = Math.max(1, Math.min(4096, Math.max(extent,x - (text.length ? font.spacing : 0)) * scale)); canvas.height = (bottom-top) * scale;
  c.fillStyle = '#071712'; c.fillRect(0, 0, canvas.width, canvas.height); c.fillStyle = '#7cffc3'; x = 0;
  for (const ch of text) {
    const g = font.glyphs[ch];
    if (g) g.pixels.forEach((row, y) => [...row].forEach((v, col) => { if (v === '1') c.fillRect((x + col) * scale, (font.baseline - g.baseline + y - top) * scale, scale, scale); }));
    x += (g?.advance ?? font.missing_advance) + font.spacing;
  }
  if (missing.length) message(`Нет символов: ${[...new Set(missing)].join(' ')}`);
}
function validKey(value) { return font.role === 'icons' ? /^[A-Za-z0-9_-]{1,32}$/.test(value) : [...value].length === 1; }
$('select').onclick = () => {
  const next = $('key').value;
  if (!validKey(next)) return message(font.role === 'icons' ? 'Имя пиктограммы: латинские буквы, цифры, дефис или подчёркивание' : 'Введите один символ Unicode');
  key = next;
  if (!font.glyphs[key]) { pushUndo(); ensureGlyph(); }
  refresh();
};
$('iconPicker').addEventListener('change', event => {
  const selected = event.target.value;
  if (!Object.hasOwn(font.glyphs, selected)) return;
  key = selected;
  if (Object.hasOwn(iconNames, selected)) $('weather').value = selected;
  refresh();
});
function point(e) {
  const r = editor.getBoundingClientRect();
  return [Math.floor((e.clientX-r.left)*editor.width/r.width/SIZE), Math.floor((e.clientY-r.top)*editor.height/r.height/SIZE)];
}
function dot(x, y, value) {
  const g = glyph(); if (x < 0 || y < 0 || x >= g.width || y >= g.height) return false;
  const row = g.pixels[y]; if (row[x] === value) return true;
  g.pixels[y] = row.slice(0,x) + value + row.slice(x+1); return true;
}
function stroke(a, b, value) {
  const steps = Math.max(Math.abs(a[0]-b[0]),Math.abs(a[1]-b[1]),1);
  for (let i=0;i<=steps;i++) dot(Math.round(a[0]+(b[0]-a[0])*i/steps),Math.round(a[1]+(b[1]-a[1])*i/steps),value);
}
editor.oncontextmenu = e => e.preventDefault();
editor.onpointerdown = e => {
  if (gesture || ![0,2].includes(e.button)) return;
  e.preventDefault(); const pos = point(e); if (pos[0] < 0 || pos[1] < 0 || pos[0] >= glyph().width || pos[1] >= glyph().height) return;
  pushUndo(); gesture = {id:e.pointerId, value:e.button === 2 ? '0' : '1', last:pos}; editor.setPointerCapture(e.pointerId); dot(...pos, gesture.value); refresh();
};
editor.onpointermove = e => {
  if (!gesture || gesture.id !== e.pointerId) return;
  const p = point(e), inside = p[0]>=0 && p[1]>=0 && p[0]<glyph().width && p[1]<glyph().height;
  if (!inside) {
    if (gesture.last) { const edge=[Math.max(0,Math.min(glyph().width-1,p[0])),Math.max(0,Math.min(glyph().height-1,p[1]))]; stroke(gesture.last,edge,gesture.value); refresh(); }
    gesture.last = null; return;
  }
  if (gesture.last) stroke(gesture.last,p,gesture.value); else dot(...p,gesture.value);
  gesture.last = p; refresh();
};
editor.onpointerup = editor.onpointercancel = editor.onlostpointercapture = e => { if (gesture?.id === e.pointerId) gesture = null; };
$('undo').onclick = () => { if (undo.length) { redo.push(state()); font = JSON.parse(undo.pop()); if(!font.glyphs[key]) key=Object.keys(font.glyphs)[0]; refresh(); } };
$('redo').onclick = () => { if (redo.length) { undo.push(state()); font = JSON.parse(redo.pop()); if(!font.glyphs[key]) key=Object.keys(font.glyphs)[0]; refresh(); } };
document.querySelectorAll('[data-shift]').forEach(button => button.onclick = () => {
  const [dx,dy] = button.dataset.shift.split(',').map(Number), g=glyph(), old=pixels(g); pushUndo();
  setPixels(g, old.map((row,y) => row.map((_,x) => old[y-dy]?.[x-dx] ?? 0))); refresh();
});
$('copy').onclick = () => { clipboard = clone(glyph()); message('Символ скопирован'); };
$('paste').onclick = () => { if (clipboard) { pushUndo(); applyGlyph(clipboard); } };
$('clear').onclick = () => { pushUndo(); glyph().pixels = glyph().pixels.map(row => '0'.repeat(row.length)); refresh(); };
$('invert').onclick = () => { pushUndo(); glyph().pixels = glyph().pixels.map(row => [...row].map(v=>v==='1'?'0':'1').join('')); refresh(); };
$('resize').onclick = () => {
  const values = ['width','height','advance','glyphBaseline','spacing','baseline'].map(id => $(id).valueAsNumber);
  const [w,h,a,b,s,base] = values;
  if (!values.every(Number.isInteger) || w<1||w>64||h<1||h>64||a<0||a>128||b<0||b>h||s<0||s>32||base<0||base>64) return message('Некорректные размеры или метрики');
  const g = glyph(); if ((w<g.width||h<g.height) && !confirm('При уменьшении часть растра может быть обрезана. Продолжить?')) return;
  pushUndo(); const old = pixels(g); g.width=w; g.height=h; g.advance=a; g.baseline=b; font.spacing=s; font.baseline=base;
  setPixels(g, Array.from({length:h},(_,y)=>Array.from({length:w},(_,x)=>old[y]?.[x] ?? 0))); refresh();
};
$('sample').oninput = drawSample;
async function listFonts() {
  const result = await (await fetch('/api/fonts')).json();
  const entries = [...result.builtin.map(name => ({path:`builtin/${name}`, name:`Встроенный: ${name}`})),
    ...result.user.map(name => ({path:`user/${name}`, name:`Пользовательский: ${name}`}))];
  const loaded = await Promise.all(entries.map(async entry => {
    try { const response = await fetch('/api/fonts/' + entry.path); if (!response.ok) return null;
      return {...entry, role:(await response.json()).font.role};
    } catch { return null; }
  }));
  for (const [slot, config] of Object.entries(slotConfig)) {
    const select = $('slot-' + slot); select.replaceChildren();
    for (const entry of loaded) if (entry?.role === config.role) select.add(new Option(entry.name, entry.path));
    select.value = slotPaths[slot];
  }
}
async function openFont(path, slot = activeSlot, sequence = selectionSequence) {
  const before = font ? state() : null;
  const res = await fetch('/api/fonts/' + path); if (!res.ok) throw Error(`Ошибка открытия: ${res.status}`);
  const data = await res.json(); if(sequence !== selectionSequence) return;
  if(before !== (font ? state() : null)) throw Error('Набор изменился во время открытия; повторите операцию');
  if(data.font.role !== slotConfig[slot].role) throw Error('Неподходящий тип набора');
  font = data.font; documentId++; activeSlot = slot; slotPaths[slot] = path; slotFonts[slot] = clone(font);
  revision = data.revision; opened = path.startsWith('user/') ? path.slice(5) : null;
  $('slot-' + slot).value = path; $('editingSlot').textContent = `Редактируется: ${slotConfig[slot].name}`;
  $('fileName').value = opened || slotConfig[slot].filename;
  key = Object.keys(font.glyphs)[0]; undo=[]; redo=[]; saved=state(); refresh();
}
async function editSlot(slot, path) {
  if (!confirmDiscard()) { $('slot-' + slot).value = slotPaths[slot]; return; }
  const sequence = ++selectionSequence;
  const slotSequence = ++slotSequences[slot];
  const button = document.querySelector(`[data-edit-slot="${slot}"]`);
  button.disabled = true;
  try { await openFont(path, slot, sequence); }
  catch(e) { if (sequence === selectionSequence) { $('slot-' + slot).value = slotPaths[slot]; message(e.message); } }
  finally { if (slotSequence === slotSequences[slot]) button.disabled = false; }
}
async function selectSlot(slot, path) {
  if (slot === activeSlot) return editSlot(slot, path);
  const sequence = ++slotSequences[slot];
  const button = document.querySelector(`[data-edit-slot="${slot}"]`);
  button.disabled = true;
  ++previewSequence; clearTimeout(previewTimer); visiblePreview = null; $('previewPng').disabled = true;
  $('previewStatus').textContent = 'Загрузка ресурса…';
  try {
    const response = await fetch('/api/fonts/' + path);
    if (!response.ok) throw Error(`Ошибка открытия: ${response.status}`);
    const data = await response.json();
    if (sequence !== slotSequences[slot]) return;
    if (slot === activeSlot) throw Error('Редактируемая позиция изменилась; повторите выбор');
    if (data.font.role !== slotConfig[slot].role) throw Error('Неподходящий тип набора');
    slotPaths[slot] = path; slotFonts[slot] = data.font; schedulePreview();
  } catch (e) {
    if (sequence === slotSequences[slot]) { $('slot-' + slot).value = slotPaths[slot]; message(e.message); schedulePreview(); }
  } finally { if (sequence === slotSequences[slot]) button.disabled = false; }
}
for (const slot of Object.keys(slotConfig)) {
  $('slot-' + slot).addEventListener('change', event => selectSlot(slot, event.target.value));
  document.querySelector(`[data-edit-slot="${slot}"]`).onclick = () => editSlot(slot, slotPaths[slot]);
}
$('save').onclick = async () => {
  const name = $('fileName').value, current = state(), same = name === opened, target = documentId;
  if (same && !confirm('Заменить сохранённый набор?')) return;
  try {
    const response = await fetch('/api/fonts/user/'+encodeURIComponent(name), {method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({font:JSON.parse(current),revision:same?revision:null})});
    if (!response.ok) throw Error(response.status === 409 ? 'Конфликт сохранения: ресурс уже существует или изменён' : `Ошибка сохранения: ${response.status}`);
    const newRevision = (await response.json()).revision; if(documentId!==target) return message('Набор сохранён; открытый набор изменился');
    revision=newRevision; opened=name; saved=current; slotPaths[activeSlot]='user/'+name; slotFonts[activeSlot]=JSON.parse(current);
    await listFonts(); message('Набор сохранён');
  } catch(e) { message(e.message); }
};
function download(name, blob) { const url=URL.createObjectURL(blob), a=document.createElement('a'); a.href=url; a.download=name; a.click(); setTimeout(()=>URL.revokeObjectURL(url),1000); }
$('exportJson').onclick = () => download('font.json',new Blob([JSON.stringify(font,null,2)],{type:'application/json'}));
$('exportGlyph').onclick = () => download('glyph.json',new Blob([JSON.stringify({version:1,key,glyph:glyph()},null,2)],{type:'application/json'}));
async function exportPng(fontSnapshot, name) {
  try { const response=await fetch('/api/fonts/png',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(fontSnapshot)});
    if(!response.ok) throw Error(`Ошибка экспорта: ${response.status}`); download(name,await response.blob());
  } catch(e) { message(e.message); }
}
$('exportPng').onclick = () => exportPng({...font,glyphs:{[key]:glyph()}},'glyph.png');
$('exportAtlas').onclick = () => exportPng(font,'font.png');
function packed(g) {
  const bits=g.pixels.join(''), result=new Uint8Array(Math.ceil(bits.length/8));
  for(let i=0;i<bits.length;i++) if(bits[i]==='1') result[i>>3] |= 1 << (7-(i&7)); return result;
}
function exportData(one=false) { const compare=(a,b)=>{const x=[...a].map(c=>c.codePointAt(0)),y=[...b].map(c=>c.codePointAt(0));for(let i=0;i<Math.min(x.length,y.length);i++)if(x[i]!==y[i])return x[i]-y[i];return x.length-y.length;}; const keys=(one?[key]:Object.keys(font.glyphs)).sort(compare), arrays=keys.map(k=>packed(font.glyphs[k])), data=Uint8Array.from(arrays.flatMap(a=>Array.from(a))); return {keys,arrays,data}; }
$('exportBin').onclick = () => download('font.bin',new Blob([exportData().data],{type:'application/octet-stream'}));
$('exportGlyphBin').onclick = () => download('glyph.bin',new Blob([exportData(true).data],{type:'application/octet-stream'}));
function exportHeader(one=false) {
  const {keys,arrays,data}=exportData(one), bytes=a=>Array.from(a,n=>'0x'+n.toString(16).padStart(2,'0')).join(', ');
  let result='#pragma once\n#include <stdint.h>\n\nstatic const uint8_t font_bitmap[] = {'+bytes(data)+'};\n';
  result+='typedef struct { const uint8_t *key; uint32_t offset; uint16_t length; uint8_t width, height, advance, baseline; } bitmap_glyph;\n';
  let offset=0; for(let i=0;i<keys.length;i++) { const keyBytes=new TextEncoder().encode(keys[i]); result+=`static const uint8_t font_key_${i}[] = {${bytes(keyBytes)}, 0};\n`; }
  result+='static const bitmap_glyph font_glyphs[] = {\n';
  keys.forEach((k,i)=>{const g=font.glyphs[k];result+=`  {font_key_${i}, ${offset}, ${arrays[i].length}, ${g.width}, ${g.height}, ${g.advance}, ${g.baseline}},\n`;offset+=arrays[i].length;});
  result+=`};\nstatic const uint16_t font_glyph_count = ${keys.length};\nstatic const uint8_t font_spacing = ${font.spacing}, font_baseline = ${font.baseline}, font_missing_advance = ${font.missing_advance};\n`;
  download(one?'glyph.h':'font.h',new Blob([result],{type:'text/plain'}));
}
$('exportHeader').onclick = () => exportHeader(); $('exportGlyphHeader').onclick = () => exportHeader(true);
$('json').onchange = async e => { try { const file=e.target.files[0], start=state(), originalDocument=documentId, originalSlot=activeSlot; if(!file || file.size>1024*1024) throw Error('Файл слишком большой'); const parsed=JSON.parse(await file.text()); if(start!==state() || originalDocument!==documentId || originalSlot!==activeSlot) throw Error('Набор изменился во время чтения файла'); const single=parsed.version===1 && typeof parsed.key==='string' && parsed.glyph;
  if(!single && !confirmDiscard()) return; const candidate=single ? {...clone(font),glyphs:{...clone(font.glyphs),[parsed.key]:parsed.glyph}} : parsed;
  const before=state();
  const response=await fetch('/api/fonts/validate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(candidate)}); if(!response.ok) throw Error('Некорректный формат или размер набора'); const checked=await response.json();
  if(before!==state() || originalDocument!==documentId || originalSlot!==activeSlot) throw Error('Набор изменился во время импорта; повторите операцию');
  if(checked.role!==slotConfig[activeSlot].role) throw Error('Тип набора не подходит для выбранной позиции');
  if(!Object.keys(checked.glyphs).length) throw Error('Пустой набор'); if(single) {pushUndo(); font=checked;key=parsed.key;} else {font=checked;documentId++;key=Object.keys(font.glyphs)[0];opened=null;revision=null;saved='';undo=[];redo=[];} refresh();
  } catch(err) { message(err.message); } finally { e.target.value=''; } };
function applyImage(image) { const g=glyph(), data=image.data, threshold=Number($('threshold').value); pushUndo(); const rows=[]; for(let y=0;y<g.height;y++) { let row=''; for(let x=0;x<g.width;x++){ const i=(y*g.width+x)*4, intensity=(data[i]*.299+data[i+1]*.587+data[i+2]*.114)*data[i+3]/255; row += data[i+3]>0 && intensity>=threshold ? '1':'0'; } rows.push(row); } g.pixels=rows;refresh(); }
$('png').onchange = async e => { try {const file=e.target.files[0], before=state(), originalKey=key, originalDocument=documentId, originalSlot=activeSlot; if(!file || file.size>4*1024*1024) throw Error('Файл слишком большой'); const img=await createImageBitmap(file); if(before!==state() || originalKey!==key || originalDocument!==documentId || originalSlot!==activeSlot){img.close();throw Error('Символ изменился во время импорта');} const c=document.createElement('canvas');c.width=glyph().width;c.height=glyph().height;const d=c.getContext('2d');d.drawImage(img,0,0);applyImage(d.getImageData(0,0,c.width,c.height));img.close();}catch(err){message(err.message);}finally{e.target.value='';} };
$('ttf').onchange = async e => { try {const file=e.target.files[0];if(!file||file.size>8*1024*1024)throw Error('Файл слишком большой');const face=new FontFace('EditorFont',await file.arrayBuffer());await face.load();document.fonts.add(face);ttf=face;message('Шрифт загружен');}catch(err){message(err.message);} };
$('rasterize').onclick = () => { if(!ttf || font.role==='icons') return message('Загрузите TTF и выберите текстовый символ');const c=document.createElement('canvas');c.width=glyph().width;c.height=glyph().height;const d=c.getContext('2d');d.fillStyle='white';d.font=`${Number($('ttfSize').value)}px EditorFont`;d.textBaseline='top';d.fillText(key,Number($('ttfX').value),Number($('ttfY').value));applyImage(d.getImageData(0,0,c.width,c.height)); };
function schedulePreview() {
  clearTimeout(previewTimer);
  ++previewSequence;
  visiblePreview = null;
  $('previewPng').disabled = true;
  $('previewStatus').classList.remove('preview-error');
  $('previewStatus').textContent = 'Обновление кадра…';
  previewTimer = setTimeout(updateHomePreview, 200);
}
async function updateHomePreview() {
  clearTimeout(previewTimer);
  const id=++previewSequence;
  visiblePreview = null;
  $('previewPng').disabled = true;
  for (const field of ['previewTime', 'previewDate', 'current', 'low', 'high']) {
    if (!$(field).checkValidity()) {
      previewError('Проверьте время и температуру для предпросмотра.');
      return;
    }
  }
  const fonts=clone(slotFonts); fonts[activeSlot]=clone(font);
  const snapshot={fonts,frame:{layout:0,time:$('previewTime').value,date:$('previewDate').value,current:Number($('current').value),low:Number($('low').value),high:Number($('high').value),weather:$('weather').value}};
  try {const response=await fetch('/api/fonts/composition/bin',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(snapshot)});if(!response.ok){const e=await response.json();throw Error(typeof e.detail==='string'?e.detail:'Ошибка предпросмотра');}const bytes=new Uint8Array(await response.arrayBuffer());if(id!==previewSequence)return;if(bytes.length!==560)throw Error('Неверный размер кадра');const c=$('homePreview').getContext('2d'), image=c.createImageData(140,32);for(let i=0;i<4480;i++){const on=bytes[i>>3]&(128>>(i&7));image.data.set(on?[124,255,195,255]:[5,25,18,255],i*4);}c.putImageData(image,0,0);visiblePreview=snapshot;$('previewPng').disabled=false;$('previewStatus').classList.remove('preview-error');$('previewStatus').textContent='Кадр актуален';}catch(err){if(id===previewSequence)previewError(`Кадр не обновлён: ${err.message}`);}
}
function previewError(text) {
  const canvas = $('homePreview'), context = canvas.getContext('2d');
  context.fillStyle = '#071712';
  context.fillRect(0, 0, canvas.width, canvas.height);
  $('previewStatus').classList.add('preview-error');
  $('previewStatus').textContent = text;
}
$('previewHome').onclick = updateHomePreview;
for (const field of ['previewTime', 'previewDate', 'current', 'low', 'high', 'weather']) $(field).addEventListener('input', schedulePreview);
$('previewPng').onclick = async () => {if(!visiblePreview)return;try{const r=await fetch('/api/fonts/composition/png',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(visiblePreview)});if(!r.ok)throw Error('Ошибка экспорта кадра');download('home-preview.png',await r.blob());}catch(e){message(e.message);}};
async function init(){try{await listFonts();await Promise.all(Object.entries(slotPaths).map(async ([slot,path])=>{const response=await fetch('/api/fonts/'+path);if(!response.ok)throw Error('Не удалось загрузить ресурсы экрана');slotFonts[slot]=(await response.json()).font;}));await openFont(slotPaths.clock,'clock');}catch(e){message(e.message);}}
init();
