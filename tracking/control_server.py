"""Phone control page + JSON API for follow mode (MaixCAM2 / MaixPy).

Page on :8080; the stream stays on :8000 because JpegStreamer owns that port
and has no route API. Commands land in a FollowState the tracking loop
snapshots once per frame -- the web thread never calls into the tracker.

Imports nothing from maix, so test_control_state.py runs it on a laptop.
"""

import json
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONTROL_PORT = 8080
STREAM_PORT = 8000

# A command is four short fields; anything larger is not one of ours.
MAX_BODY_BYTES = 1024

# Four missed 500ms polls. Long enough to ride out a hiccup, short enough that
# a dropped phone stops the drone before it travels far.
LINK_TIMEOUT_S = 2.0

# Relay copy size. One JPEG at q85 is ~36KB, so this moves roughly a frame per
# read without holding a large buffer per connected phone.
RELAY_CHUNK_BYTES = 32 * 1024

# Download copy size. Never read a whole recording -- a 5 minute flight is
# ~400MB and the board has nothing like that much RAM.
DOWNLOAD_CHUNK_BYTES = 64 * 1024

# Long enough to survive the streamer being briefly busy; short enough that a
# dead upstream fails the phone's <img> instead of hanging it forever.
RELAY_CONNECT_TIMEOUT_S = 5.0

DOWNLOAD_PREFIX = "/api/record/files/"
DOWNLOAD_SUFFIX = "/download"


def parse_range(header, size: int):
    """Parse a single `bytes=` Range header. Returns (start, end) or None.

    `end` is inclusive, HTTP-style. None means "serve the whole file with a
    200" -- absent, malformed, or multi-range headers all take that path, which
    is always a valid response. Only a genuinely unsatisfiable range gets to be
    an error, and that is the caller's decision.

    Android Chrome needs this to resume a download it dropped; without it a
    flaky link restarts a 400MB pull from zero.
    """
    if not header or size <= 0:
        return None

    header = header.strip()
    if not header.lower().startswith("bytes="):
        return None

    spec = header[6:].strip()
    if "," in spec:            # multi-range: legal to ignore, so we do
        return None
    if "-" not in spec:
        return None

    first, _, last = spec.partition("-")
    first, last = first.strip(), last.strip()

    try:
        if not first:
            # "bytes=-500" -- the final 500 bytes.
            if not last:
                return None
            start, end = max(0, size - int(last)), size - 1
        else:
            start = int(first)
            end = int(last) if last else size - 1
    except ValueError:
        return None

    if start < 0 or start >= size:
        return None
    return start, min(end, size - 1)


class FollowState:
    """Commands from the phone, plus telemetry going back.

    Locked because mode and height_m are coupled: "pitch" means "hold
    height_m", so new-mode-with-old-height is an incoherent command. Never hold
    the lock across socket I/O -- that puts a network stall in the flight loop.
    """

    MODES = ("level", "pitch")
    DOMAINS = ("ground", "air")
    HEIGHT_MIN_M = 0.5
    HEIGHT_MAX_M = 5.0

    def __init__(self) -> None:
        self._lock = threading.Lock()

        # Inert defaults: it must be told to fly and told to chase.
        self.mode = "level"
        self.domain = "ground"
        self.follow_enabled = False
        self.height_m = 1.5

        self.fps = 0.0
        self.tracker_state = "INIT"
        self.error_x = 0.0
        self.error_y = 0.0
        self.target_present = False

        self._last_contact_s = time.monotonic()

    def apply(self, cmd: dict) -> list:
        """Apply a partial command dict. Returns the names of rejected fields.

        Everything here arrived from an unauthenticated phone. Rejects are
        returned rather than dropped, so curl tells you a value did not take.
        """
        rejected = []
        with self._lock:
            if "mode" in cmd:
                if cmd["mode"] in self.MODES:
                    self.mode = cmd["mode"]
                else:
                    rejected.append("mode")

            if "domain" in cmd:
                if cmd["domain"] in self.DOMAINS:
                    self.domain = cmd["domain"]
                else:
                    rejected.append("domain")

            if "follow_enabled" in cmd:
                value = cmd["follow_enabled"]
                # Strictly bool, never coerced: bool("false") is True, so
                # coercion would turn following ON from a request meant to
                # stop it. This is the safety field.
                if isinstance(value, bool):
                    self.follow_enabled = value
                else:
                    rejected.append("follow_enabled")

            if "height_m" in cmd:
                value = cmd["height_m"]
                # bool is a subclass of int, so True would sail through as
                # 1.0m without the explicit exclusion.
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    self.height_m = min(self.HEIGHT_MAX_M,
                                        max(self.HEIGHT_MIN_M, float(value)))
                else:
                    rejected.append("height_m")

        return rejected

    def snapshot(self) -> dict:
        """The four command fields, coherent with each other. One per frame."""
        with self._lock:
            return {
                "mode": self.mode,
                "domain": self.domain,
                "height_m": self.height_m,
                "follow_enabled": self.follow_enabled,
            }

    def publish(self, fps: float, tracker_state: str, error_x: float,
                error_y: float, target_present: bool) -> None:
        """Tracking loop -> phone. Called once per frame."""
        with self._lock:
            self.fps = fps
            self.tracker_state = tracker_state
            self.error_x = error_x
            self.error_y = error_y
            self.target_present = target_present

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "mode": self.mode,
                "domain": self.domain,
                "follow_enabled": self.follow_enabled,
                "height_m": round(self.height_m, 2),
                "fps": round(self.fps, 1),
                "tracker_state": self.tracker_state,
                "error_x": round(self.error_x, 3),
                "error_y": round(self.error_y, 3),
                "target_present": self.target_present,
            }

    def mark_contact(self, now_s: float = None) -> None:
        """Record a deliberate command. Only POST /api/state calls this.

        GETs must not: a bookmark check, a prefetch, a stray 404 or a second
        person's open tab would all keep a dead operator's follow alive.
        """
        with self._lock:
            self._last_contact_s = time.monotonic() if now_s is None else now_s

    def enforce_link_watchdog(self, now_s: float = None) -> bool:
        """Drop follow if the phone has gone quiet. True on the frame it trips.

        A stop command that never arrives stops nothing. Not the real backstop
        -- the RC transmitter is.
        """
        now = time.monotonic() if now_s is None else now_s
        with self._lock:
            if not self.follow_enabled:
                return False
            if now - self._last_contact_s <= LINK_TIMEOUT_S:
                return False
            self.follow_enabled = False
            return True

    def hud_line(self) -> str:
        s = self.snapshot()
        return "%s %s h=%.1fm %s" % (
            s["mode"], s["domain"], s["height_m"],
            "FOLLOW" if s["follow_enabled"] else "HOLD",
        )


PAGE = """<!doctype html>
<html><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Drone follow</title>
<style>
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:#111;color:#eee;
     font:15px system-ui,-apple-system,sans-serif}
.wrap{max-width:560px;margin:0 auto;padding:12px}
.feed{position:relative}
img{width:100%%;border-radius:8px;background:#000;display:block}
.tel{display:flex;gap:14px;font-size:13px;color:#889;margin:8px 0 14px}
.tel b{color:#eee;font-weight:600;font-variant-numeric:tabular-nums}
.pad{display:flex;gap:16px}
.lab{font-size:12px;text-transform:uppercase;letter-spacing:.08em;
     color:#889;margin-bottom:6px}
.ctrl{flex:1}
.row{margin-bottom:16px}
.seg{display:flex;gap:8px}
button{flex:1;padding:14px 8px;font-size:15px;border:1px solid #333;
       background:#1c1c1c;color:#eee;border-radius:8px}
button.on{background:#2563eb;border-color:#2563eb;color:#fff}
button.stop.on{background:#dc2626;border-color:#dc2626}
button:disabled{color:#667;background:#181818;border-color:#282828}
.state-select{margin-bottom:16px}
.selected-mode{pointer-events:none}
.single-mode button{flex:0 0 calc((100%% - 8px) / 2)}
.record{position:absolute;top:10px;right:10px;z-index:1;display:flex;
        align-items:center;justify-content:center;gap:6px;min-width:42px;
        height:42px;padding:0 11px;border-radius:21px;background:#161616dd}
.record-dot{width:13px;height:13px;border:2px solid #fff;border-radius:50%%}
.record.on{border-color:#dc2626;background:#3b1414dd;color:#fff}
.record.on .record-dot{border-color:#ef4444;background:#ef4444}
.record-label{display:none;font-size:12px;font-weight:700;
              font-variant-numeric:tabular-nums}
.record.on .record-label{display:inline}
.recline{font-size:12px;color:#889;margin:6px 0 10px;min-height:16px}
.recline.err{color:#f77}
.files{margin-top:8px;display:flex;flex-direction:column;gap:6px}
.files a{display:block;padding:12px;border:1px solid #333;border-radius:8px;
         color:#9bf;text-decoration:none;font-size:14px}
.files .empty{color:#889;font-size:13px}

/* Rotation, not writing-mode: that needs a recent browser. -90deg puts min at
   the bottom; 90deg inverts it silently and drags backwards. */
.hcol{width:64px;text-align:center;flex:none}
.hval{font-variant-numeric:tabular-nums;margin-bottom:6px}
.hwrap{position:relative;width:64px;height:210px}
.hwrap input{position:absolute;left:50%%;top:50%%;margin:0;
             width:210px;height:64px;
             transform:translate(-50%%,-50%%) rotate(-90deg)}
</style></head><body><div class="wrap">

<div class="feed">
  <img id="cam" alt="stream">
  <button id="b_record" class="record" type="button" onclick="toggleRecording()"
          aria-label="Start recording" hidden>
    <span class="record-dot" aria-hidden="true"></span><span class="record-label">REC</span>
  </button>
</div>
<div class="recline" id="rec_line"></div>
<div class="recline" id="phone_line"></div>
<div class="files" id="phone_save_row" hidden><a id="phone_save"></a></div>
<div class="tel">
  <span><b id="t_state">-</b></span>
  <span><b id="t_fps">-</b> fps</span>
  <span>err <b id="t_err">-</b></span>
</div>

<div class="seg state-select">
  <button id="d_ground" type="button" onclick="chooseDomain('ground')">Ground</button>
  <button id="d_air" type="button" onclick="chooseDomain('air')">Air</button>
</div>

<div class="pad" id="ground_panel" hidden>
  <div class="hcol" aria-hidden="true"></div>
  <div class="ctrl">
    <div class="row">
      <div class="lab">Ground follow mode</div>
      <div class="seg single-mode">
        <button class="selected-mode on" type="button" aria-pressed="true">Ground<br>follow</button>
      </div>
    </div>
    <div class="row">
      <button id="b_follow_ground" class="stop" type="button" onclick="toggleFollow()">Start following</button>
    </div>
  </div>
</div>

<div class="pad" id="air_panel" hidden>
  <div class="hcol">
    <div class="hval" id="h_val">-</div>
    <div class="hwrap">
      <input type="range" id="h" min="%(hmin)s" max="%(hmax)s" step="0.1">
    </div>
    <div class="lab" style="margin-top:6px">Altitude</div>
  </div>

  <div class="ctrl">
    <div class="row">
      <div class="lab">Air follow mode</div>
      <div class="seg">
        <button id="m_level" type="button" onclick="setMode('level')">Gimbal<br>level</button>
        <button id="m_pitch" type="button" onclick="setMode('pitch')">Fixed<br>altitude</button>
      </div>
    </div>
    <div class="row">
      <button id="b_follow_air" class="stop" type="button" onclick="toggleFollow()">Start following</button>
    </div>
  </div>
</div>

<div class="row" id="files_row" hidden>
  <button id="b_files" type="button" onclick="toggleFiles()">Recordings on drone</button>
  <div id="files" class="files" hidden></div>
</div>

</div><script>
// A phone has no console you can open in the field, so an uncaught error shows
// up as nothing at all -- the page just stops answering taps. Put it on the
// page instead. Deliberately the first thing in the script.
function showFatal(what){
  var el = document.getElementById('phone_line');
  if (!el) return;
  el.classList.add('err');
  el.textContent = what;
}
window.onerror = function(msg, src, line){
  showFatal('JS error: ' + msg + '  (line ' + line + ')');
  return false;
};
window.addEventListener('unhandledrejection', function(e){
  showFatal('unhandled: ' + ((e.reason && e.reason.message) || e.reason));
});

// Same-origin /stream, relayed from :8000 by this server. Pointing straight at
// :8000 would be a different origin, which taints the canvas and makes
// phone-side recording impossible -- the stream sends no CORS header.
document.getElementById('cam').src = '/stream';

// A multipart <img> whose connection dies keeps showing its last frame -- no
// error, no event, just a still picture that looks exactly like live video.
// Saving a file kills it on iOS; a Wi-Fi hiccup kills it in flight, and that
// one matters, because the operator would be flying off a photograph.
// So: sample a 16x16 thumbnail, and if it stops changing, reconnect.
var STREAM_CHECK_MS = 2000;
var STREAM_STALL_CHECKS = 3;   // ~6s of a truly identical picture
var probeCanvas = null, lastSig = '', stillFor = 0, watchStream = true;

function streamSignature(cam){
  if (!probeCanvas) {
    probeCanvas = document.createElement('canvas');
    probeCanvas.width = 16; probeCanvas.height = 16;
  }
  var c = probeCanvas.getContext('2d');
  c.drawImage(cam, 0, 0, 16, 16);
  var d = c.getImageData(0, 0, 16, 16).data, sig = '';
  // Every 16th byte is plenty to tell a live scene from a frozen one, and
  // keeps this cheap enough to run forever.
  for (var i = 0; i < d.length; i += 16) sig += d[i].toString(16);
  return sig;
}
function reloadStream(){
  // A different URL is what forces a new connection; reusing the old one lets
  // the browser hand back the same dead response.
  document.getElementById('cam').src = '/stream?t=' + Date.now();
  stillFor = 0; lastSig = '';
}
function checkStream(){
  if (!watchStream) return;
  var cam = document.getElementById('cam');
  if (!cam.naturalWidth) return;
  var sig;
  try { sig = streamSignature(cam); }
  catch (e) { watchStream = false; return; }   // tainted: nothing readable here
  if (sig !== lastSig) { lastSig = sig; stillFor = 0; return; }
  if (++stillFor >= STREAM_STALL_CHECKS) reloadStream();
}
setInterval(checkStream, STREAM_CHECK_MS);

var st = {}, dragging = false, domainChosen = false, filesOpen = false;
var h = document.getElementById('h');
var hval = document.getElementById('h_val');

// The poll must not fight the slider: snapping it back mid-drag feels broken.
h.addEventListener('pointerdown', function(){ dragging = true; });
h.addEventListener('pointerup',   function(){ dragging = false; });
h.addEventListener('pointercancel', function(){ dragging = false; });
h.addEventListener('input',  function(){ hval.textContent = (+h.value).toFixed(1) + ' m'; });
h.addEventListener('change', function(){ send({height_m: parseFloat(h.value)}); });

function paint(s){
  st = s;
  document.getElementById('t_state').textContent = s.tracker_state;
  document.getElementById('t_fps').textContent = s.fps.toFixed(1);
  document.getElementById('t_err').textContent =
    s.error_x.toFixed(2) + ',' + s.error_y.toFixed(2);

  var following = s.follow_enabled;
  ['b_follow_ground', 'b_follow_air'].forEach(function(id){
    var b = document.getElementById(id);
    b.textContent = following ? 'Stop following' : 'Start following';
    b.classList.toggle('on', following);
  });

  document.getElementById('m_level').classList.toggle('on', s.mode == 'level');
  document.getElementById('m_pitch').classList.toggle('on', s.mode == 'pitch');
  document.getElementById('d_ground').classList.toggle('on',
      domainChosen && s.domain == 'ground');
  document.getElementById('d_air').classList.toggle('on',
      domainChosen && s.domain == 'air');
  document.getElementById('ground_panel').hidden = !domainChosen || s.domain != 'ground';
  document.getElementById('air_panel').hidden = !domainChosen || s.domain != 'air';
  h.disabled = s.mode != 'pitch';

  if (!dragging) {
    h.value = s.height_m;
    hval.textContent = s.height_m.toFixed(1) + ' m';
  }

  paintRecording(s.rec);
}
function fmtBytes(n){
  if (n < 1048576) return (n / 1024).toFixed(0) + ' KB';
  if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
  return (n / 1073741824).toFixed(2) + ' GB';
}
function fmtElapsed(sec){
  var m = Math.floor(sec / 60), r = Math.floor(sec %% 60);
  return m + ':' + (r < 10 ? '0' : '') + r;
}
// The button follows the server, never the tap. A tap only sends intent; the
// dot lights when the tracking loop reports a file is actually open. If the
// board is wedged the button stays dark, which is the truth and is the point.
function paintRecording(rec){
  var b = document.getElementById('b_record');
  var line = document.getElementById('rec_line');

  // No rec block at all means recording was never wired up on this board --
  // different from "not recording", and it gets no button rather than a dead one.
  document.getElementById('files_row').hidden = !rec;
  b.hidden = !rec;
  if (!rec) { line.textContent = ''; return; }

  b.classList.toggle('on', rec.is_recording);
  b.setAttribute('aria-label', rec.is_recording ? 'Stop recording' : 'Start recording');
  b.querySelector('.record-label').textContent = fmtElapsed(rec.elapsed_s);

  document.getElementById('b_files').disabled = rec.is_recording;

  line.classList.toggle('err', !!rec.last_error);
  if (rec.last_error) {
    line.textContent = rec.last_error;
  } else if (rec.is_recording) {
    line.textContent = rec.rec_id + '  ' + fmtBytes(rec.bytes_written) +
                       '  \\u00b7  ' + fmtBytes(rec.free_bytes) + ' free';
  } else {
    line.textContent = fmtBytes(rec.free_bytes) + ' free on drone';
  }
}
function toggleFiles(){
  filesOpen = !filesOpen;
  document.getElementById('files').hidden = !filesOpen;
  if (filesOpen) loadFiles();
}
function loadFiles(){
  var el = document.getElementById('files');
  el.innerHTML = '<div class="empty">loading...</div>';
  fetch('/api/record/files')
    .then(function(r){ return r.json(); })
    .then(function(d){ renderFiles(d.files || []); })
    .catch(function(){
      el.innerHTML = '<div class="empty">could not reach the drone</div>';
    });
}
function renderFiles(files){
  var el = document.getElementById('files');
  el.innerHTML = '';
  if (!files.length) {
    el.innerHTML = '<div class="empty">no recordings yet</div>';
    return;
  }
  files.forEach(function(f){
    var a = document.createElement('a');
    a.href = '/api/record/files/' + encodeURIComponent(f.name) + '/download';
    a.setAttribute('download', f.name);
    a.textContent = f.name + '   ' + fmtBytes(f.bytes);
    a.onclick = guardDownload;
    el.appendChild(a);
  });
}
// A few hundred MB pulled off the board competes with the live view for the
// same Wi-Fi. That is the operator's eyes, so it is worth an interruption.
function guardDownload(e){
  if (st.rec && st.rec.is_recording) {
    e.preventDefault();
    alert('Stop recording first. Downloading now would fight the recorder for the disk.');
  } else if (st.follow_enabled &&
             !confirm('The drone is following. A large download will stall the live view. Continue?')) {
    e.preventDefault();
  }
}
// The phone copy. Same frames, different machine: the drone can be lost, run
// out of disk, or never come back, and the flight still exists on the handset.
// mp4 first because iOS plays nothing else; webm because that is what Android
// actually gives us. Empty string is a valid answer -- recorder present, none
// of these names recognised -- and means "let the browser pick", so the
// unsupported case has to be null, not falsy.
var PHONE_MIMES = ['video/mp4;codecs=avc1', 'video/webm;codecs=vp9',
                   'video/webm;codecs=vp8', 'video/webm'];
var PHONE_FPS = 20;
var PHONE_CHUNK_MS = 1000;
var PHONE_MAX_S = 900;        // a tab left recording overnight must not eat the phone
var PHONE_STALL_POLLS = 10;   // 500ms each: 5s of silence means the board is gone

var phone = {rec: null, chunks: [], mime: null, startedAt: 0, bytes: 0,
             timer: 0, note: '', noteErr: false, canvas: null, url: null};
var pollFails = 0;

function phoneMime(){
  if (!window.MediaRecorder) return null;
  if (!document.createElement('canvas').captureStream) return null;
  for (var i = 0; i < PHONE_MIMES.length; i++)
    if (MediaRecorder.isTypeSupported(PHONE_MIMES[i])) return PHONE_MIMES[i];
  return '';
}
function phoneNote(text, isErr){
  phone.note = text;
  phone.noteErr = !!isErr;
}
function startPhoneRecording(){
  if (phone.rec) return;
  if (phone.mime === null) {
    phoneNote('phone recording unavailable here -- drone copy only', true);
    return;
  }
  // naturalWidth stays 0 until the first frame decodes. Sizing the canvas off
  // it is the only way to match the stream, so no frame means no recording.
  var cam = document.getElementById('cam');
  if (!cam.naturalWidth) { phoneNote('phone: no video yet, try again', true); return; }

  var c = phone.canvas || (phone.canvas = document.createElement('canvas'));
  c.width = cam.naturalWidth;
  c.height = cam.naturalHeight;
  var ctx = c.getContext('2d');

  var mr;
  try {
    var stream = c.captureStream(PHONE_FPS);
    mr = phone.mime ? new MediaRecorder(stream, {mimeType: phone.mime})
                    : new MediaRecorder(stream);
  } catch (e) {
    phoneNote('phone recording failed to start (' + e.name + ')', true);
    return;
  }

  // The previous take's Save button goes away now: leaving it up next to a
  // running recording invites saving the wrong flight.
  document.getElementById('phone_save_row').hidden = true;

  phone.chunks = [];
  phone.bytes = 0;
  phone.startedAt = Date.now();
  mr.ondataavailable = function(e){
    if (e.data && e.data.size) { phone.chunks.push(e.data); phone.bytes += e.data.size; }
  };
  mr.onstop = savePhoneRecording;
  phone.timer = setInterval(function(){
    // A tainted canvas throws here on every single frame, so one strike ends it
    // rather than filling the console for the length of the flight.
    try { ctx.drawImage(cam, 0, 0, c.width, c.height); }
    catch (e) {
      phoneNote('phone: cannot read the video (' + e.name + ')', true);
      stopPhoneRecording();
      return;
    }
    if ((Date.now() - phone.startedAt) / 1000 > PHONE_MAX_S) {
      phoneNote('phone: hit the ' + Math.round(PHONE_MAX_S / 60) + ' min cap', false);
      stopPhoneRecording();
    }
  }, Math.round(1000 / PHONE_FPS));

  phone.rec = mr;
  mr.start(PHONE_CHUNK_MS);   // timeslice: chunks land as we go, not all at the end
  phoneNote('', false);
}
function stopPhoneRecording(){
  if (phone.timer) { clearInterval(phone.timer); phone.timer = 0; }
  var mr = phone.rec;
  phone.rec = null;
  if (!mr) return;
  // If stop() throws, onstop never fires and the chunks would be dropped on
  // the floor -- save them by hand instead.
  try { mr.stop(); } catch (e) { savePhoneRecording(); }
}
// Offered as a button rather than downloaded automatically. The file is only
// ready in MediaRecorder's onstop, which fires well after the tap that caused
// it, and iOS Safari will not treat a download from there as user-initiated --
// it refuses, or navigates away and takes the whole page with it. One extra tap
// costs nothing and works on every browser.
function savePhoneRecording(){
  var chunks = phone.chunks;
  phone.chunks = [];
  if (!chunks.length) { phoneNote('phone: nothing was captured', true); return; }

  var type = chunks[0].type || phone.mime || 'video/webm';
  var blob = new Blob(chunks, {type: type});
  var name = 'drone_' + phoneStamp() + (type.indexOf('mp4') >= 0 ? '.mp4' : '.webm');

  var link = document.getElementById('phone_save');
  if (phone.url) URL.revokeObjectURL(phone.url);
  phone.url = URL.createObjectURL(blob);
  link.href = phone.url;
  link.setAttribute('download', name);
  link.textContent = 'Save video  \\u00b7  ' + name + '  \\u00b7  ' + fmtBytes(blob.size);
  // Saving is what drops the stream on iOS. Don't wait for the watchdog to
  // notice six seconds later -- reconnect as soon as the download is away.
  link.onclick = function(){ setTimeout(reloadStream, 1500); };
  document.getElementById('phone_save_row').hidden = false;

  // Append rather than replace. Every interesting save is one the operator did
  // not ask for -- a tainted canvas, a lost link, the duration cap -- and the
  // reason matters more than the filename. Overwriting it would leave a
  // reassuring "ready" where the diagnosis should be.
  var ready = 'ready to save  \\u00b7  ' + fmtBytes(blob.size);
  phoneNote(phone.note ? phone.note + '  \\u00b7  ' + ready : 'phone: ' + ready,
            phone.noteErr);
}
function phoneStamp(){
  var d = new Date(), p = function(n){ return (n < 10 ? '0' : '') + n; };
  return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '_' +
         p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
}
function paintPhone(){
  var line = document.getElementById('phone_line');
  if (phone.rec) {
    line.classList.remove('err');
    line.textContent = 'phone ' + fmtElapsed((Date.now() - phone.startedAt) / 1000) +
                       '  \\u00b7  ' + fmtBytes(phone.bytes);
  } else {
    line.classList.toggle('err', phone.noteErr);
    line.textContent = phone.note;
  }
}
// The board stopped answering: Ctrl-C, a crash, or simply out of range. What
// is buffered on the phone is now the only copy of the flight, so finalise it
// rather than let it die with the tab.
function onLinkFailure(){
  pollFails++;
  if (pollFails < PHONE_STALL_POLLS || !phone.rec) return;
  phoneNote('drone stopped answering -- saving the phone recording', true);
  stopPhoneRecording();
}
function send(cmd){
  fetch('/api/state', {method:'POST', body: JSON.stringify(cmd)})
    .then(function(r){ return r.json(); })
    .then(function(s){ pollFails = 0; paint(s); })
    .catch(onLinkFailure);
}
function chooseDomain(domain){
  domainChosen = true;
  send({domain: domain, follow_enabled: false});
}
function setMode(mode){ send({mode: mode}); }
function toggleFollow(){ send({follow_enabled: !st.follow_enabled}); }
function toggleRecording(){
  if (!st.rec) return;
  var want = !st.rec.is_recording;
  // Driven by the tap, not by the board's answer. If the drone refuses to
  // record -- full disk, dead encoder -- its copy is the one we lose, and
  // making the phone wait for its blessing would throw away the other one.
  if (want) startPhoneRecording(); else stopPhoneRecording();
  send({recording: want});
  if (filesOpen) loadFiles();   // a finished recording should appear in the list
}
// Poll by POST, not GET: the empty command doubles as the watchdog heartbeat,
// and only POSTs refresh it.
function poll(){ send({}); paintPhone(); }

phone.mime = phoneMime();
if (phone.mime === null)
  phoneNote('phone recording unavailable in this browser -- drone copy only', true);
paintPhone();
poll(); setInterval(poll, 500);
</script></body></html>
"""


class _Handler(BaseHTTPRequestHandler):
    state = None
    stream_port = STREAM_PORT

    # Both None when main.py runs without recording. Every recording route
    # then 503s and the page hides its REC button, rather than crashing on the
    # one flight where somebody commented the recorder out.
    rec_state = None
    recorder = None

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args) -> None:
        """Silence per-request logging; it would drown the tracker's output."""

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        # Error paths may not have drained the request body. Under HTTP/1.1
        # keep-alive the leftover bytes would be parsed as the next request
        # line, so close rather than reuse the connection.
        if code >= 400:
            self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, obj: dict) -> None:
        self._send(200, json.dumps(obj).encode(), "application/json")

    def _full_state(self) -> dict:
        """Follow state, plus recorder truth under "rec" when one is attached.

        Nested rather than merged so the page can tell "not recording" apart
        from "recording was never wired up" -- they want different buttons.
        """
        body = self.state.to_dict()
        if self.rec_state is not None:
            body["rec"] = self.rec_state.to_dict()
        return body

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]

        if path == "/":
            page = PAGE % {
                "hmin": FollowState.HEIGHT_MIN_M,
                "hmax": FollowState.HEIGHT_MAX_M,
                "stream_port": self.stream_port,
            }
            self._send(200, page.encode(), "text/html; charset=utf-8")
        elif path == "/api/state":
            self._send_json(self._full_state())
        elif path == "/stream":
            self._relay_stream()
        elif path == "/api/record/files":
            self._list_recordings()
        elif path.startswith(DOWNLOAD_PREFIX) and path.endswith(DOWNLOAD_SUFFIX):
            name = path[len(DOWNLOAD_PREFIX):-len(DOWNLOAD_SUFFIX)]
            self._download(urllib.parse.unquote(name))
        else:
            self._send(404, b"not found", "text/plain")

    def _relay_stream(self) -> None:
        """Pump :8000 through :8080 so the page and the video share an origin.

        JpegStreamer sends no Access-Control-Allow-Origin and cannot be
        configured to (measured), so a page on :8080 drawing an <img> from
        :8000 taints the canvas and phone-side recording becomes impossible.
        Relaying is the whole fix: same origin, no CORS involved.

        The bytes are never parsed -- multipart framing is upstream's business.
        """
        url = "http://127.0.0.1:%d/stream" % self.stream_port
        try:
            upstream = urllib.request.urlopen(
                url, timeout=RELAY_CONNECT_TIMEOUT_S)
        except Exception as e:
            self._send(502, ("stream unavailable (%s)" % type(e).__name__).encode(),
                       "text/plain")
            return

        # No Content-Length is possible for a stream that never ends, so under
        # HTTP/1.1 closing the connection is what delimits the body.
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", upstream.headers.get(
            "Content-Type", "multipart/x-mixed-replace; boundary=frame"))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        try:
            while True:
                chunk = upstream.read(RELAY_CHUNK_BYTES)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except Exception:
            # A phone closing its tab lands here every single time. It is the
            # normal end of a stream, not an error worth printing.
            pass
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    def _list_recordings(self) -> None:
        if self.recorder is None:
            self._send(503, b"recording not available", "text/plain")
            return
        self._send_json({"files": self.recorder.list_recordings()})

    def _download(self, name: str) -> None:
        """Serve one finalized recording, in chunks, with single-Range support.

        `name` came from a URL on an unauthenticated network. resolve() is the
        only thing standing between it and the filesystem: it rejects anything
        outside ^rec_\\d{4,}\\.mjpeg$ and re-checks the resolved path is still
        inside the recordings directory. An in-progress .part file cannot match
        that pattern, so a half-written flight can never be downloaded as if it
        were whole.
        """
        if self.recorder is None:
            self._send(503, b"recording not available", "text/plain")
            return

        path = self.recorder.resolve(name)
        if path is None:
            self._send(404, b"no such recording", "text/plain")
            return

        try:
            size = os.path.getsize(path)
            f = open(path, "rb")
        except OSError:
            self._send(404, b"no such recording", "text/plain")
            return

        with f:
            span = parse_range(self.headers.get("Range"), size)
            if span is None:
                start, end = 0, size - 1
                code = 200
            else:
                start, end = span
                code = 206

            self.send_response(code)
            self.send_header("Content-Type", "video/x-motion-jpeg")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % name)
            if code == 206:
                self.send_header("Content-Range",
                                 "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()

            try:
                f.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = f.read(min(DOWNLOAD_CHUNK_BYTES, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except Exception:
                # Phone walked out of Wi-Fi range mid-download. It will send a
                # Range request when it comes back; nothing to report here.
                self.close_connection = True

    def do_POST(self) -> None:
        if self.path != "/api/state":
            self._send(404, b"not found", "text/plain")
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send(400, b"bad Content-Length", "text/plain")
            return
        if length < 0 or length > MAX_BODY_BYTES:
            # Never allocate whatever the header claims.
            self._send(413, b"body too large", "text/plain")
            return

        try:
            cmd = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send(400, b"malformed JSON", "text/plain")
            return
        if not isinstance(cmd, dict):
            self._send(400, b"body must be a JSON object", "text/plain")
            return

        rejected = self.state.apply(cmd)
        if self.rec_state is not None:
            rejected += self.rec_state.apply(cmd)
        elif "recording" in cmd:
            rejected.append("recording")
        self.state.mark_contact()

        body = self._full_state()
        if rejected:
            body["rejected"] = rejected
        self._send_json(body)


def start_control_server(state: FollowState, port: int = CONTROL_PORT,
                         stream_port: int = STREAM_PORT,
                         rec_state=None, recorder=None):
    """Serve the control page in a daemon thread. Returns the server or None.

    Returns rather than raises: losing the control page must not take down
    tracking.

    `rec_state` and `recorder` are optional; without them the recording routes
    report 503 and everything else works exactly as before.
    """
    handler = type("Handler", (_Handler,),
                   {"state": state, "stream_port": stream_port,
                    "rec_state": rec_state, "recorder": recorder})
    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    except Exception as e:
        print("WARNING: control server failed to bind :%d (%s: %s) -- phone "
              "control is off, tracking continues."
              % (port, type(e).__name__, e))
        return None

    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
