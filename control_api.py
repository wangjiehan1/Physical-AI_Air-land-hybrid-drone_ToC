"""Mobile web UI and JSON API for the follow state machine.

The web thread never calls the tracker. Long-running PX4 actions are submitted
as asynchronous FollowManager operations and observed through GET /api/v1/state.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import config
from control_state import (
    ControlLeaseError,
    StateValidationError,
)
from api_errors import ApiError


PAGE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>SCOUT Follow Control</title>
<style>
:root{color-scheme:dark;--bg:#090b0f;--card:#141820;--line:#28303d;
--muted:#8b98aa;--text:#f5f7fa;--blue:#2563eb;--cyan:#22d3ee;
--green:#16a34a;--red:#dc2626;--orange:#ea580c}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px system-ui,-apple-system,sans-serif}
.wrap{max-width:680px;margin:0 auto;padding:12px 12px calc(18px + env(safe-area-inset-bottom))}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px;margin-bottom:12px}
.feed{position:relative;padding:0;overflow:hidden;background:#000;touch-action:manipulation}
.feed img{display:block;width:100%;min-height:180px;background:#000}
.target-mark{position:absolute;width:18px;height:18px;border:2px solid var(--cyan);border-radius:50%;
transform:translate(-50%,-50%);pointer-events:none;box-shadow:0 0 0 2px #0008}
.target-mark:before,.target-mark:after{content:"";position:absolute;background:var(--cyan)}
.target-mark:before{width:26px;height:2px;left:-6px;top:6px}
.target-mark:after{width:2px;height:26px;left:6px;top:-6px}
.badge{position:absolute;left:9px;top:9px;padding:5px 8px;border-radius:999px;background:#000b;
font-size:12px}.badge.ok{color:#6ee7b7}.badge.bad{color:#fca5a5}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.telemetry{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.metric{background:#0d1117;border:1px solid #222a35;border-radius:10px;padding:8px;min-width:0}
.metric small{display:block;color:var(--muted);font-size:11px;margin-bottom:3px}
.metric b{font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:block}
.label{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.08em;margin:2px 0 7px}
.seg{display:flex;gap:8px}
button{appearance:none;border:1px solid var(--line);background:#1a202a;color:var(--text);border-radius:10px;
padding:13px 9px;font-size:15px;font-weight:600;min-height:48px;flex:1}
button.on{background:var(--blue);border-color:var(--blue)}
button.hold.on{background:var(--orange);border-color:var(--orange)}
button.following{background:var(--red);border-color:var(--red)}
button:disabled{opacity:.38}
.status{font-size:13px;color:var(--muted);line-height:1.45}.status strong{color:var(--text)}
.progress{height:7px;border-radius:8px;background:#262e3b;overflow:hidden;margin-top:8px}
.progress span{display:block;height:100%;width:0;background:var(--cyan);transition:width .25s}
.slider-row{display:grid;grid-template-columns:1fr auto;gap:12px;align-items:center}
input[type=range]{width:100%;accent-color:var(--blue)}
.height-num{font-variant-numeric:tabular-nums;font-size:18px;min-width:72px;text-align:right}
.notice{font-size:12px;color:var(--muted);margin-top:8px}
.error{display:none;background:#3b1217;border:1px solid #7f1d1d;color:#fecaca;border-radius:10px;padding:9px;margin-top:9px}
.readonly{color:#fbbf24}.hidden{display:none!important}
@media(min-width:560px){.telemetry{grid-template-columns:repeat(6,minmax(0,1fr))}}
</style>
</head>
<body><div class="wrap">

<div class="card feed" id="feed">
  <img id="cam" alt="camera stream">
  <div id="target_mark" class="target-mark"></div>
  <div id="link_badge" class="badge bad">PX4 OFF</div>
  <button id="b_record" type="button" onclick="toggleRecording()" hidden
          style="position:absolute;top:10px;right:10px;z-index:2;min-width:44px;
                 height:44px;border-radius:22px;background:#161616dd;color:#fff;
                 border:1px solid #444;font-weight:700">REC</button>
</div>
<div id="rec_line" style="font-size:12px;color:#889;margin:6px 0;min-height:16px"></div>
<div id="phone_line" style="font-size:12px;color:#889;margin:6px 0;min-height:16px"></div>
<div id="phone_save_row" hidden style="margin:6px 0">
  <a id="phone_save" style="display:block;padding:12px;border:1px solid #333;
     border-radius:8px;color:#9bf;text-decoration:none;font-size:14px"></a>
</div>

<div class="card">
  <div class="telemetry">
    <div class="metric"><small>实际形态</small><b id="actual_shape">-</b></div>
    <div class="metric"><small>飞控模式</small><b id="flight_mode">-</b></div>
    <div class="metric"><small>跟随状态</small><b id="follow_state">-</b></div>
    <div class="metric"><small>目标高度</small><b id="target_height">-</b></div>
    <div class="metric"><small>实际高度</small><b id="actual_height">-</b></div>
    <div class="metric"><small>电量</small><b id="battery">-</b></div>
  </div>
</div>

<div class="card">
  <div class="label">陆空模式</div>
  <div class="seg">
    <button id="domain_ground" onclick="switchDomain('ground')">陆地跟随</button>
    <button id="domain_air" onclick="switchDomain('air')">空中跟随</button>
  </div>
  <div id="operation_box" class="status" style="margin-top:10px">
    <strong id="operation_stage">Ready</strong><br>
    <span id="operation_message"></span>
    <div class="progress"><span id="operation_progress"></span></div>
  </div>
</div>

<div id="ground_panel" class="card hidden">
  <div class="label">Ground Follow</div>
  <div class="status">Rover 使用 local NED <strong>vx/vy</strong> 跟随目标点。</div>
  <button id="ground_follow_btn" style="width:100%;margin-top:12px" onclick="toggleFollow()">开始跟随</button>
</div>

<div id="air_panel" class="card hidden">
  <div class="label">空中跟随方式</div>
  <div class="seg">
    <button id="mode_level" onclick="setAirMode('gimbal_level')">镜头水平</button>
    <button id="mode_fixed" onclick="setAirMode('fixed_altitude')">定高跟随</button>
  </div>

  <div id="height_panel" style="margin-top:16px">
    <div class="label">目标高度</div>
    <div class="slider-row">
      <input id="height_slider" type="range">
      <div id="height_value" class="height-num">-</div>
    </div>
    <div class="notice">定高模式中，滑条改变飞行高度；人物上下构图由云台俯仰完成。</div>
  </div>

  <button id="air_follow_btn" style="width:100%;margin-top:14px" onclick="toggleFollow()">开始跟随</button>
</div>

<div class="card">
  <div class="grid">
    <div class="metric"><small>目标状态</small><b id="tracker_state">-</b></div>
    <div class="metric"><small>FPS</small><b id="fps">-</b></div>
    <div class="metric"><small>画面误差</small><b id="track_error">-</b></div>
    <div class="metric"><small>云台 Pitch</small><b id="gimbal_pitch">-</b></div>
    <div class="metric"><small>速度</small><b id="setpoint_v">-</b></div>
    <div class="metric"><small>Yaw rate</small><b id="setpoint_yaw">-</b></div>
  </div>
  <div class="notice">点击视频可设置人员在画面中的目标位置。</div>
  <div id="error_box" class="error"></div>
  <div id="lease_state" class="notice readonly"></div>
</div>

</div>
<script>
const STREAM_PORT = __STREAM_PORT__;
const HEARTBEAT_MS = __HEARTBEAT_MS__;
const POLL_MS = __POLL_MS__;
let state = null;
let capabilities = null;
let controlToken = sessionStorage.getItem('scout_control_token') || '';
let clientId = sessionStorage.getItem('scout_client_id');
let sliderDragging = false;
let acquiring = false;

if (!clientId) {
  clientId = 'web-' + Math.random().toString(36).slice(2) + '-' + Date.now();
  sessionStorage.setItem('scout_client_id', clientId);
}

// Relayed through this server: pointing straight at the MJPEG port is a
// different origin, which taints the canvas and kills phone-side recording.
document.getElementById('cam').src = '/stream';

function tokenHeaders() {
  return controlToken ? {'X-Control-Token': controlToken} : {};
}

async function request(path, options={}) {
  const opts = Object.assign({}, options);
  opts.headers = Object.assign({'Content-Type':'application/json'}, opts.headers || {});
  if (opts.control !== false) Object.assign(opts.headers, tokenHeaders());
  delete opts.control;
  const response = await fetch(path, opts);
  let body = {};
  try { body = await response.json(); } catch (_) {}
  if (!response.ok) {
    const error = new Error(body.message || ('HTTP ' + response.status));
    error.code = body.error_code || 'HTTP_' + response.status;
    error.status = response.status;
    throw error;
  }
  return body;
}

function showError(message) {
  const box = document.getElementById('error_box');
  if (!message) { box.style.display='none'; box.textContent=''; return; }
  box.textContent = message;
  box.style.display='block';
}

async function acquireControl() {
  if (acquiring || controlToken) return;
  acquiring = true;
  try {
    const result = await request('/api/v1/control/acquire', {
      method:'POST', control:false,
      body:JSON.stringify({client_id:clientId})
    });
    controlToken = result.control_token;
    sessionStorage.setItem('scout_control_token', controlToken);
    showError('');
  } catch (e) {
    document.getElementById('lease_state').textContent =
      '只读：控制权被其他页面占用或暂时不可用';
  } finally {
    acquiring = false;
  }
}

async function heartbeat() {
  if (!controlToken) { await acquireControl(); return; }
  try {
    await request('/api/v1/control/heartbeat', {
      method:'POST', body:'{}'
    });
  } catch (e) {
    controlToken = '';
    sessionStorage.removeItem('scout_control_token');
    document.getElementById('lease_state').textContent = '控制心跳中断，系统已进入 HOLD';
  }
}

async function loadCapabilities() {
  capabilities = await request('/api/v1/capabilities', {control:false});
  const slider = document.getElementById('height_slider');
  slider.min = capabilities.height.min_m;
  slider.max = capabilities.height.max_m;
  slider.step = capabilities.height.step_m;
}


var PHONE_MIMES = ['video/mp4;codecs=avc1', 'video/webm;codecs=vp9',
                   'video/webm;codecs=vp8', 'video/webm'];
var PHONE_FPS = 20, PHONE_CHUNK_MS = 1000, PHONE_MAX_S = 900;
var PHONE_STALL_POLLS = 10;
var phone = {rec: null, chunks: [], mime: null, startedAt: 0, bytes: 0,
             timer: 0, note: '', noteErr: false, canvas: null, url: null};
var recSt = null, recFails = 0;

function fmtB(n){
  if (n < 1048576) return (n/1024).toFixed(0) + ' KB';
  if (n < 1073741824) return (n/1048576).toFixed(1) + ' MB';
  return (n/1073741824).toFixed(2) + ' GB';
}
function fmtT(sec){
  var m = Math.floor(sec/60), r = Math.floor(sec%60);
  return m + ':' + (r<10?'0':'') + r;
}
function phoneMime(){
  if (!window.MediaRecorder) return null;
  if (!document.createElement('canvas').captureStream) return null;
  for (var i=0;i<PHONE_MIMES.length;i++)
    if (MediaRecorder.isTypeSupported(PHONE_MIMES[i])) return PHONE_MIMES[i];
  return '';
}
function phoneNote(t, e){ phone.note = t; phone.noteErr = !!e; }

function startPhoneRecording(){
  if (phone.rec) return;
  if (phone.mime === null) { phoneNote('phone recording unavailable here', true); return; }
  var cam = document.getElementById('cam');
  if (!cam.naturalWidth) { phoneNote('phone: no video yet', true); return; }
  var c = phone.canvas || (phone.canvas = document.createElement('canvas'));
  c.width = cam.naturalWidth; c.height = cam.naturalHeight;
  var ctx = c.getContext('2d'), mr;
  try {
    var st = c.captureStream(PHONE_FPS);
    mr = phone.mime ? new MediaRecorder(st, {mimeType: phone.mime})
                    : new MediaRecorder(st);
  } catch (e) { phoneNote('phone recording failed (' + e.name + ')', true); return; }

  document.getElementById('phone_save_row').hidden = true;
  phone.chunks = []; phone.bytes = 0; phone.startedAt = Date.now();
  mr.ondataavailable = function(e){
    if (e.data && e.data.size) { phone.chunks.push(e.data); phone.bytes += e.data.size; }
  };
  mr.onstop = savePhoneRecording;
  phone.timer = setInterval(function(){
    try { ctx.drawImage(cam, 0, 0, c.width, c.height); }
    catch (e) { phoneNote('phone: cannot read the video (' + e.name + ')', true);
                stopPhoneRecording(); return; }
    if ((Date.now() - phone.startedAt)/1000 > PHONE_MAX_S) {
      phoneNote('phone: hit the cap', false); stopPhoneRecording();
    }
  }, Math.round(1000/PHONE_FPS));
  phone.rec = mr;
  mr.start(PHONE_CHUNK_MS);
  phoneNote('', false);
}
function stopPhoneRecording(){
  if (phone.timer) { clearInterval(phone.timer); phone.timer = 0; }
  var mr = phone.rec; phone.rec = null;
  if (!mr) return;
  try { mr.stop(); } catch (e) { savePhoneRecording(); }
}
function savePhoneRecording(){
  var chunks = phone.chunks; phone.chunks = [];
  if (!chunks.length) { phoneNote('phone: nothing was captured', true); return; }
  var type = chunks[0].type || phone.mime || 'video/webm';
  var blob = new Blob(chunks, {type: type});
  var d = new Date(), p2 = function(n){ return (n<10?'0':'') + n; };
  var name = 'drone_' + d.getFullYear() + p2(d.getMonth()+1) + p2(d.getDate()) + '_' +
             p2(d.getHours()) + p2(d.getMinutes()) + p2(d.getSeconds()) +
             (type.indexOf('mp4') >= 0 ? '.mp4' : '.webm');
  var link = document.getElementById('phone_save');
  if (phone.url) URL.revokeObjectURL(phone.url);
  phone.url = URL.createObjectURL(blob);
  link.href = phone.url;
  link.setAttribute('download', name);
  link.textContent = 'Save video \u00b7 ' + name + ' \u00b7 ' + fmtB(blob.size);
  link.onclick = function(){ setTimeout(reloadStream, 1500); };
  document.getElementById('phone_save_row').hidden = false;
  var ready = 'ready to save \u00b7 ' + fmtB(blob.size);
  phoneNote(phone.note ? phone.note + ' \u00b7 ' + ready : 'phone: ' + ready,
            phone.noteErr);
}
function paintPhone(){
  var line = document.getElementById('phone_line');
  if (phone.rec) {
    line.style.color = '#889';
    line.textContent = 'phone ' + fmtT((Date.now()-phone.startedAt)/1000) +
                       ' \u00b7 ' + fmtB(phone.bytes);
  } else {
    line.style.color = phone.noteErr ? '#f77' : '#889';
    line.textContent = phone.note;
  }
}
function paintRecording(){
  var b = document.getElementById('b_record'), line = document.getElementById('rec_line');
  b.hidden = !recSt;
  if (!recSt) { line.textContent = ''; paintPhone(); return; }
  b.style.background = recSt.is_recording ? '#3b1414dd' : '#161616dd';
  b.style.borderColor = recSt.is_recording ? '#dc2626' : '#444';
  b.textContent = recSt.is_recording ? fmtT(recSt.elapsed_s) : 'REC';
  line.style.color = recSt.last_error ? '#f77' : '#889';
  if (recSt.last_error) line.textContent = recSt.last_error;
  else if (recSt.is_recording)
    line.textContent = recSt.rec_id + ' \u00b7 ' + fmtB(recSt.bytes_written) +
                       ' \u00b7 ' + fmtB(recSt.free_bytes) + ' free';
  else line.textContent = fmtB(recSt.free_bytes) + ' free on drone';
  paintPhone();
}
function pollRecording(){
  fetch('/api/v1/record/state')
    .then(function(r){ return r.json(); })
    .then(function(d){ recFails = 0; recSt = d.rec; paintRecording(); })
    .catch(function(){
      recFails++;
      if (recFails >= PHONE_STALL_POLLS && phone.rec) {
        phoneNote('drone stopped answering -- saving the phone recording', true);
        stopPhoneRecording();
      }
      paintRecording();
    });
}
function toggleRecording(){
  if (!recSt) return;
  var want = !recSt.is_recording;
  if (want) startPhoneRecording(); else stopPhoneRecording();
  fetch('/api/v1/record', {method: 'POST', body: JSON.stringify({recording: want})})
    .then(function(r){ return r.json(); })
    .then(function(d){ recSt = d.rec; paintRecording(); })
    .catch(function(){});
}
var probeCanvas = null, lastSig = '', stillFor = 0, watchStream = true;
function reloadStream(){
  document.getElementById('cam').src = '/stream?t=' + Date.now();
  stillFor = 0; lastSig = '';
}
function checkStream(){
  if (!watchStream) return;
  var cam = document.getElementById('cam');
  if (!cam.naturalWidth) return;
  try {
    if (!probeCanvas) {
      probeCanvas = document.createElement('canvas');
      probeCanvas.width = 16; probeCanvas.height = 16;
    }
    var c = probeCanvas.getContext('2d');
    c.drawImage(cam, 0, 0, 16, 16);
    var d = c.getImageData(0, 0, 16, 16).data, sig = '';
    for (var i = 0; i < d.length; i += 16) sig += d[i].toString(16);
    if (sig !== lastSig) { lastSig = sig; stillFor = 0; return; }
    if (++stillFor >= 3) reloadStream();
  } catch (e) { watchStream = false; }
}
phone.mime = phoneMime();
if (phone.mime === null)
  phoneNote('phone recording unavailable in this browser -- drone copy only', true);

async function pollState() {
  try {
    state = await request('/api/v1/state', {control:false});
    paint(state);
  } catch (e) {
    showError('状态获取失败：' + e.message);
  }
}

function formatHeight(value) {
  return (typeof value === 'number' && isFinite(value)) ? value.toFixed(1) + ' m' : '-';
}

function paint(s) {
  const c=s.control, v=s.vehicle, t=s.tracking, op=s.operation, p=s.permissions;
  document.getElementById('actual_shape').textContent = v.actual_shape;
  document.getElementById('flight_mode').textContent = v.flight_mode;
  document.getElementById('follow_state').textContent = c.follow_state;
  document.getElementById('target_height').textContent = formatHeight(c.height_m);
  document.getElementById('actual_height').textContent = formatHeight(v.height_m);
  document.getElementById('battery').textContent = v.battery_percent >= 0 ? v.battery_percent + '%' : '-';

  const badge=document.getElementById('link_badge');
  badge.textContent = v.connected ? 'PX4 OK' : 'PX4 OFF';
  badge.classList.toggle('ok', v.connected); badge.classList.toggle('bad', !v.connected);

  document.getElementById('domain_ground').classList.toggle('on', c.desired_domain==='ground');
  document.getElementById('domain_air').classList.toggle('on', c.desired_domain==='air');
  document.getElementById('ground_panel').classList.toggle('hidden', c.desired_domain!=='ground');
  document.getElementById('air_panel').classList.toggle('hidden', c.desired_domain!=='air');

  document.getElementById('mode_level').classList.toggle('on', c.air_mode==='gimbal_level');
  document.getElementById('mode_fixed').classList.toggle('on', c.air_mode==='fixed_altitude');

  const slider=document.getElementById('height_slider');
  if (!sliderDragging) slider.value=c.height_m;
  document.getElementById('height_value').textContent = (+slider.value).toFixed(1)+' m';
  slider.disabled = c.air_mode!=='fixed_altitude' || !p.can_change_height || !controlToken;
  document.getElementById('height_panel').style.opacity = c.air_mode==='fixed_altitude' ? '1' : '.42';

  const following = c.follow_state==='following' || c.follow_state==='starting';
  ['ground_follow_btn','air_follow_btn'].forEach(id=>{
    const b=document.getElementById(id);
    b.textContent = following ? 'HOLD' : '开始跟随';
    b.classList.toggle('following', following);
    b.disabled = !controlToken || (following ? !p.can_hold : !p.can_start_follow);
  });

  document.getElementById('domain_ground').disabled = !controlToken || !p.can_switch_domain;
  document.getElementById('domain_air').disabled = !controlToken || !p.can_switch_domain;
  const opBusy = op.type!=='none' && !['completed','failed','cancelled'].includes(op.stage);
  document.getElementById('mode_level').disabled = !controlToken || opBusy;
  document.getElementById('mode_fixed').disabled = !controlToken || opBusy;

  document.getElementById('operation_stage').textContent = op.stage || 'ready';
  document.getElementById('operation_message').textContent = op.message || '';
  document.getElementById('operation_progress').style.width = ((op.progress||0)*100)+'%';

  document.getElementById('tracker_state').textContent = t.state + (t.present?' / target':'');
  document.getElementById('fps').textContent = (+t.fps).toFixed(1);
  document.getElementById('track_error').textContent =
    (+t.error.x).toFixed(2)+','+(+t.error.y).toFixed(2);
  document.getElementById('gimbal_pitch').textContent = (+s.gimbal.pitch_deg).toFixed(1)+'°';
  document.getElementById('setpoint_v').textContent =
    (+s.setpoint.vx).toFixed(2)+','+(+s.setpoint.vy).toFixed(2)+','+(+s.setpoint.vz).toFixed(2);
  document.getElementById('setpoint_yaw').textContent = (+s.setpoint.yaw_rate).toFixed(2);

  const mark=document.getElementById('target_mark');
  mark.style.left=(c.target_point.x*100)+'%';
  mark.style.top=(c.target_point.y*100)+'%';

  document.getElementById('lease_state').textContent = controlToken
    ? '控制已连接 · watchdog '+c.link_watchdog_ms+' ms'
    : '只读模式 · 正在申请控制权';

  if (op.error_code) showError(op.error_code+'：'+op.message);
  else if (p.blocked_reason && !following) showError('暂不能跟随：'+p.blocked_reason);
  else showError('');
}

async function safeAction(fn) {
  try { await fn(); await pollState(); }
  catch (e) { showError((e.code?e.code+'：':'')+e.message); }
}

async function switchDomain(domain) {
  if (!state || state.control.desired_domain===domain) return;
  await safeAction(async()=>{
    if (state.control.follow_state!=='hold') {
      await request('/api/v1/follow/hold',{method:'POST',body:'{}'});
    }
    await request('/api/v1/domain',{
      method:'POST',body:JSON.stringify({domain})
    });
  });
}

async function setAirMode(mode) {
  if (!state || state.control.air_mode===mode) return;
  await safeAction(async()=>{
    await request('/api/v1/follow/config',{
      method:'PATCH',body:JSON.stringify({air_mode:mode})
    });
  });
}

async function toggleFollow() {
  if (!state) return;
  const active = state.control.follow_state==='following' || state.control.follow_state==='starting';
  await safeAction(async()=>{
    await request(active?'/api/v1/follow/hold':'/api/v1/follow/start',{
      method:'POST',body:'{}'
    });
  });
}

const slider=document.getElementById('height_slider');
slider.addEventListener('pointerdown',()=>sliderDragging=true);
slider.addEventListener('pointerup',()=>sliderDragging=false);
slider.addEventListener('pointercancel',()=>sliderDragging=false);
slider.addEventListener('input',()=>{
  document.getElementById('height_value').textContent=(+slider.value).toFixed(1)+' m';
});
slider.addEventListener('change',()=>safeAction(async()=>{
  await request('/api/v1/follow/config',{
    method:'PATCH',body:JSON.stringify({height_m:parseFloat(slider.value)})
  });
}));

document.getElementById('feed').addEventListener('click', event=>{
  if (!controlToken) return;
  const img=document.getElementById('cam');
  const rect=img.getBoundingClientRect();
  const x=Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width));
  const y=Math.max(0,Math.min(1,(event.clientY-rect.top)/rect.height));
  safeAction(async()=>{
    await request('/api/v1/follow/config',{
      method:'PATCH',body:JSON.stringify({target_point:{x,y}})
    });
  });
});

(async function init(){
  try { await loadCapabilities(); } catch(e) { showError(e.message); }
  await acquireControl();
  await pollState();
  setInterval(pollRecording, 500);
  setInterval(checkStream, 2000);
  pollRecording();
  setInterval(pollState, POLL_MS);
  setInterval(heartbeat, HEARTBEAT_MS);
})();
</script>
</body></html>'''


class _Handler(BaseHTTPRequestHandler):
    # Both None when main.py runs without recording; every recording route
    # then 503s and the page hides its REC button rather than lying.
    rec_state = None
    recorder = None

    manager = None
    shared_state = None

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        del fmt, args

    @property
    def path_only(self):
        return urlsplit(self.path).path

    def _send(self, code, body, content_type):
        if isinstance(body, str):
            body = body.encode("utf-8")
        if code >= 400:
            self.close_connection = True
        self.send_response(int(code))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, value):
        self._send(
            code,
            json.dumps(value, ensure_ascii=False, separators=(",", ":")),
            "application/json; charset=utf-8",
        )

    def _error(self, status, code, message, field=None):
        body = {
            "accepted": False,
            "error_code": code,
            "message": message,
        }
        if field:
            body["field"] = field
        self._json(status, body)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise StateValidationError("Content-Length", "invalid header")

        if length < 0 or length > config.CONTROL_MAX_BODY_BYTES:
            raise StateValidationError("body", "request body is too large")

        raw = self.rfile.read(length) if length else b"{}"
        try:
            value = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise StateValidationError("body", "malformed JSON")

        if not isinstance(value, dict):
            raise StateValidationError("body", "must be a JSON object")
        return value

    def _token(self):
        return self.headers.get("X-Control-Token", "")

    def _require_token(self):
        self.shared_state.require_control_token(self._token())

    def _handle_exception(self, exc):
        if isinstance(exc, ApiError):
            self._error(exc.status, exc.code, exc.message)
        elif isinstance(exc, StateValidationError):
            status = 413 if exc.field == "body" and "large" in exc.message else 422
            self._error(status, "INVALID_FIELD", exc.message, exc.field)
        elif isinstance(exc, ControlLeaseError):
            self._error(409, "CONTROL_LEASE_REQUIRED", str(exc))
        else:
            print("[ControlAPI] request failed: {}".format(exc))
            self._error(500, "INTERNAL_ERROR", str(exc))

    def _rec_dict(self):
        """Recorder truth, or None when recording was never wired up.

        The page needs those two cases to look different: "not recording" gets
        a button, "no recorder on this board" gets none.
        """
        if self.rec_state is None:
            return {"rec": None}
        return {"rec": self.rec_state.to_dict()}

    def _relay_stream(self):
        """Pump the MJPEG port through this one so page and video share an origin.

        JpegStreamer sends no Access-Control-Allow-Origin, so a page here
        drawing an <img> from that port taints the canvas and phone-side
        recording becomes impossible. Relaying is the whole fix.
        """
        try:
            upstream = urllib.request.urlopen(
                "http://127.0.0.1:%d/stream" % int(config.STREAM_PORT),
                timeout=5.0)
        except Exception as exc:
            self._send(502, "stream unavailable (%s)" % type(exc).__name__,
                       "text/plain")
            return

        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", upstream.headers.get(
            "Content-Type", "multipart/x-mixed-replace; boundary=frame"))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            while True:
                chunk = upstream.read(16384)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except Exception:
            pass          # a phone closing its tab lands here every time
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    def _download(self, name):
        if self.recorder is None:
            self._error(503, "NO_RECORDER", "recording unavailable")
            return
        # Everything here arrives unauthenticated: the name is pattern-matched
        # and then re-resolved inside the recordings directory.
        path = self.recorder.resolve(urllib.parse.unquote(name))
        if path is None:
            self._error(404, "NOT_FOUND", "no such recording")
            return
        try:
            size = os.path.getsize(path)
            self.send_response(200)
            self.send_header("Content-Type", "video/x-motion-jpeg")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % os.path.basename(path))
            self.end_headers()
            with open(path, "rb") as fh:
                while True:
                    chunk = fh.read(65536)   # never read 100MB into RAM
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except Exception:
            self.close_connection = True

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, PATCH, POST, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            if self.path_only == "/":
                page = PAGE.replace(
                    "__STREAM_PORT__",
                    str(config.STREAM_PORT),
                ).replace(
                    "__HEARTBEAT_MS__",
                    str(int(config.CONTROL_HEARTBEAT_PERIOD_S * 1000)),
                ).replace(
                    "__POLL_MS__",
                    str(int(config.CONTROL_STATE_POLL_PERIOD_S * 1000)),
                )
                self._send(200, page, "text/html; charset=utf-8")
            elif self.path_only == "/api/v1/capabilities":
                self._json(200, self.shared_state.capabilities())
            elif self.path_only == "/api/v1/state":
                self._json(200, self.shared_state.to_dict())
            elif self.path_only == "/stream":
                self._relay_stream()
            elif self.path_only == "/api/v1/record/state":
                self._json(200, self._rec_dict())
            elif self.path_only == "/api/v1/record/files":
                if self.recorder is None:
                    self._error(503, "NO_RECORDER", "recording unavailable")
                else:
                    self._json(200, {"files": self.recorder.list_recordings()})
            elif (self.path_only.startswith("/api/v1/record/files/")
                  and self.path_only.endswith("/download")):
                self._download(self.path_only[21:-9])
            else:
                self._error(404, "NOT_FOUND", "route not found")
        except Exception as exc:
            self._handle_exception(exc)

    def do_PATCH(self):
        try:
            if self.path_only != "/api/v1/follow/config":
                self._error(404, "NOT_FOUND", "route not found")
                return
            self._require_token()
            applied = self.manager.patch_config(self._read_json())
            self._json(
                200,
                {
                    "accepted": True,
                    "applied": applied,
                    "state": self.shared_state.to_dict(),
                },
            )
        except Exception as exc:
            self._handle_exception(exc)

    def do_POST(self):
        try:
            path = self.path_only

            if path == "/api/v1/record":
                if self.rec_state is None:
                    self._error(503, "NO_RECORDER", "recording unavailable")
                    return
                body = self._read_json()
                self.rec_state.apply({"recording": body.get("recording")})
                self._json(200, self._rec_dict())
                return

            if path == "/api/v1/control/acquire":
                body = self._read_json()
                result = self.shared_state.acquire_control(body.get("client_id"))
                self._json(200, result)
                return

            if path == "/api/v1/control/heartbeat":
                self._json(200, self.shared_state.heartbeat(self._token()))
                return

            self._require_token()
            body = self._read_json()

            if path == "/api/v1/domain":
                result = self.manager.request_domain(body.get("domain"))
                self._json(202, result)
            elif path == "/api/v1/follow/start":
                result = self.manager.request_start_follow()
                self._json(202, result)
            elif path == "/api/v1/follow/hold":
                result = self.manager.request_hold("operator_hold")
                self._json(200, result)
            else:
                self._error(404, "NOT_FOUND", "route not found")
        except Exception as exc:
            self._handle_exception(exc)

    def do_DELETE(self):
        try:
            if self.path_only != "/api/v1/control":
                self._error(404, "NOT_FOUND", "route not found")
                return
            self.manager.request_hold("control_released")
            self.shared_state.release_control(self._token())
            self._json(200, {"accepted": True})
        except Exception as exc:
            self._handle_exception(exc)


def start_control_server(manager, shared_state, port=config.CONTROL_PORT,
                         rec_state=None, recorder=None):
    if not config.CONTROL_API_ENABLED:
        print("[ControlAPI] disabled")
        return None

    handler = type(
        "ControlHandler",
        (_Handler,),
        {"manager": manager, "shared_state": shared_state,
         "rec_state": rec_state, "recorder": recorder},
    )

    try:
        server = ThreadingHTTPServer(("0.0.0.0", int(port)), handler)
    except Exception as exc:
        print(
            "WARNING: control server failed to bind :{} ({}: {}) -- "
            "tracking continues without the web page.".format(
                port,
                type(exc).__name__,
                exc,
            )
        )
        return None

    thread = threading.Thread(
        target=server.serve_forever,
        name="control-http",
        daemon=True,
    )
    thread.start()
    print("[ControlAPI] http://0.0.0.0:{}/".format(server.server_port))
    return server
