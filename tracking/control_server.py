"""Phone control page + JSON API for follow mode (MaixCAM2 / MaixPy).

Page on :8080; the stream stays on :8000 because JpegStreamer owns that port
and has no route API. Commands land in a FollowState the tracking loop
snapshots once per frame -- the web thread never calls into the tracker.

Imports nothing from maix, so test_control_state.py runs it on a laptop.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONTROL_PORT = 8080
STREAM_PORT = 8000

# A command is four short fields; anything larger is not one of ours.
MAX_BODY_BYTES = 1024

# Four missed 500ms polls. Long enough to ride out a hiccup, short enough that
# a dropped phone stops the drone before it travels far.
LINK_TIMEOUT_S = 2.0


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
body{margin:0;background:#111;color:#eee;
     font:15px system-ui,-apple-system,sans-serif}
.wrap{max-width:560px;margin:0 auto;padding:12px}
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
button.on{background:#2563eb;border-color:#2563eb}
button.stop.on{background:#dc2626;border-color:#dc2626}

/* Rotation, not writing-mode: that needs a recent browser. -90deg puts min at
   the bottom; 90deg inverts it silently and drags backwards. */
.hcol{width:64px;text-align:center;flex:none}
.hval{font-variant-numeric:tabular-nums;margin-bottom:6px}
.hwrap{position:relative;width:64px;height:210px}
.hwrap input{position:absolute;left:50%%;top:50%%;margin:0;
             width:210px;height:64px;
             transform:translate(-50%%,-50%%) rotate(-90deg)}
</style></head><body><div class="wrap">

<img id="cam" alt="stream">
<div class="tel">
  <span><b id="t_state">-</b></span>
  <span><b id="t_fps">-</b> fps</span>
  <span>err <b id="t_err">-</b></span>
</div>

<div class="pad">
  <div class="hcol" id="height_control" hidden>
    <div class="hval" id="h_val">-</div>
    <div class="hwrap">
      <input type="range" id="h" min="%(hmin)s" max="%(hmax)s" step="0.1">
    </div>
    <div class="lab" style="margin-top:6px">Height</div>
  </div>

  <div class="ctrl">
    <div class="row">
      <div class="lab">Follow</div>
      <div class="seg">
        <button id="b_follow" class="stop" onclick="toggleFollow()">HOLD</button>
      </div>
    </div>
    <div class="row">
      <div class="lab">Mode</div>
      <div class="seg">
        <button id="m_level" onclick="send({mode:'level'})">Level<br>behind</button>
        <button id="m_pitch" onclick="send({mode:'pitch'})">Fixed<br>height</button>
      </div>
    </div>
    <div class="row">
      <div class="lab">Domain</div>
      <div class="seg">
        <button id="d_ground" onclick="send({domain:'ground'})">Ground</button>
        <button id="d_air" onclick="send({domain:'air'})">Air</button>
      </div>
    </div>
  </div>
</div>

</div><script>
// Not from the Host header: that breaks on IPv6 and trusts a client header.
document.getElementById('cam').src =
  'http://' + location.hostname + ':%(stream_port)s/stream';

var st = {}, dragging = false;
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

  var b = document.getElementById('b_follow');
  b.textContent = s.follow_enabled ? 'FOLLOWING' : 'HOLD';
  b.classList.toggle('on', s.follow_enabled);

  document.getElementById('m_level').classList.toggle('on', s.mode == 'level');
  document.getElementById('m_pitch').classList.toggle('on', s.mode == 'pitch');
  document.getElementById('d_ground').classList.toggle('on', s.domain == 'ground');
  document.getElementById('d_air').classList.toggle('on', s.domain == 'air');
  document.getElementById('height_control').hidden = s.domain != 'air';

  if (!dragging) {
    h.value = s.height_m;
    hval.textContent = s.height_m.toFixed(1) + ' m';
  }
}
function send(cmd){
  fetch('/api/state', {method:'POST', body: JSON.stringify(cmd)})
    .then(function(r){ return r.json(); }).then(paint).catch(function(){});
}
function toggleFollow(){ send({follow_enabled: !st.follow_enabled}); }
// Poll by POST, not GET: the empty command doubles as the watchdog heartbeat,
// and only POSTs refresh it.
function poll(){ send({}); }
poll(); setInterval(poll, 500);
</script></body></html>
"""


class _Handler(BaseHTTPRequestHandler):
    state = None
    stream_port = STREAM_PORT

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

    def do_GET(self) -> None:
        if self.path == "/":
            page = PAGE % {
                "hmin": FollowState.HEIGHT_MIN_M,
                "hmax": FollowState.HEIGHT_MAX_M,
                "stream_port": self.stream_port,
            }
            self._send(200, page.encode(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            self._send_json(self.state.to_dict())
        else:
            self._send(404, b"not found", "text/plain")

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
        self.state.mark_contact()

        body = self.state.to_dict()
        if rejected:
            body["rejected"] = rejected
        self._send_json(body)


def start_control_server(state: FollowState, port: int = CONTROL_PORT,
                         stream_port: int = STREAM_PORT):
    """Serve the control page in a daemon thread. Returns the server or None.

    Returns rather than raises: losing the control page must not take down
    tracking.
    """
    handler = type("Handler", (_Handler,),
                   {"state": state, "stream_port": stream_port})
    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    except Exception as e:
        print("WARNING: control server failed to bind :%d (%s: %s) -- phone "
              "control is off, tracking continues."
              % (port, type(e).__name__, e))
        return None

    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
