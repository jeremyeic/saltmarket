"""A local stand-in for the game relay (https://game-relay.jeremyeichhorn.workers.dev, relay/worker.js) for the games'
end-to-end tests. Standard library only. One copy lives in each game's tests folder; the master is relay/testing/.

    from mock_relay import RELAY, serve_relay
    serve_relay(8794)            # then, in the page before it loads:  window.__RELAY = 'http://127.0.0.1:8794'

Speaks what the real relay speaks:
    POST /<topic>                 store a message -> {id, time}
    GET  /<topic>/ws?since=all|N  WebSocket: stored messages after N, then live ones, as {"id","time","message"} frames;
                                  'h'/'g' + seat from a phone are passed to the other sockets as {"p","s"}; 'ping' -> 'pong';
                                  live games only (LIVE: Taffy Pull): '~...' goes on unchanged to the other sockets, unstored,
                                  with the real relay's limits (length, pace, 4 sockets)
    GET  /<topic>/json?since=..   stored messages as JSON lines
and, so one mock covers the turn alerts too:
    POST /alert                   a turn alert sent through the relay ({topic, title, message, click, ...}) -> RELAY.alerts
    POST /push                    the Pocket Table app registering a device for an alert topic -> RELAY.devices {topic: {token: env}};
                                  alerts to a topic with a device answer {"ok": true, "via": "push"}
    POST /                        an ntfy JSON publish (games that still post alerts to ntfy.sh, pointed here) -> RELAY.alerts
    POST /report                  a problem report ({game, where, text, state, shot, ...}) -> RELAY.reports, {ok, id}
    GET  /reports, /reports/<id>  read them back (no key needed here)
    POST /__clear                 forget every stored message (like a long-idle game being wiped)
A leading /ntfy/ in the path is ignored, for harnesses that mount the mock under that prefix.

Test hooks: RELAY.alerts (list of alert dicts), RELAY.posts (count of POSTs), RELAY.msgs ({topic: [msg, ...]}),
RELAY.reports (problem reports received, as sent, each with an id; RELAY.report_status = 404 answers every report with that, as an older relay would), RELAY.add(topic, text) (inject a message as if a phone posted it), RELAY.clear(), RELAY.presence ([(topic, frame), ...]),
RELAY.sockets(topic) (open sockets on a topic), RELAY.drop(topic) (cut every socket on a topic, as a network blip would),
RELAY.go_down() / RELAY.come_up() (no internet for anyone: every request and socket fails), RELAY.lag (seconds a post takes).
For live frames (all 0 unless set): RELAY.live_lag (seconds each takes), RELAY.live_jitter (up to this many seconds more, at random;
frames of one sender never overtake each other), RELAY.live_drop (the chance, 0 to 1, that a frame is lost). RELAY.live_count: live
frames received so far, RELAY.live_cut: how many of them went over a limit and were dropped, as the real relay would.
"""
import base64, collections, hashlib, json, random, re, socket, struct, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
# as in worker.js (RELAY.live, liveMax, livePerSecond, liveBurst, liveSockets)
LIVE = re.compile(r'taffy-[A-Za-z0-9]{3,12}-[A-Za-z0-9]{2,8}')
LIVE_MAX, LIVE_PER_SECOND, LIVE_BURST, LIVE_SOCKETS = 6000, 40, 120, 12


class Conn:
    def __init__(self, handler, topic):
        self.h, self.topic, self.seat, self.closed, self.wlock = handler, topic, '', False, threading.Lock()
        self.live = bool(LIVE.fullmatch(topic)); self.pace = [time.monotonic(), LIVE_BURST]     # when counted, frames it may send now
        self.lcv = threading.Condition(); self.lq = collections.deque(); self.due = 0
        if self.live: threading.Thread(target=self.carry, daemon=True).start()

    def send(self, text, opcode=0x1):
        data = text.encode('utf-8') if isinstance(text, str) else text
        n = len(data)
        head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack('>H', n) if n < 65536 else bytes([127]) + struct.pack('>Q', n))
        with self.wlock:
            if self.closed: return False
            try: self.h.wfile.write(head + data); self.h.wfile.flush(); return True
            except OSError: self.closed = True; return False

    # ---- live frames from this phone: one line, in order, that waits on a thread of its own (never the reader's) ----
    def live_frame(self, text):
        def cut():
            with RELAY.cv: RELAY.live_cut += 1
        with RELAY.cv: RELAY.live_count += 1
        if len(text) > LIVE_MAX or len(text.encode('utf-16-le')) // 2 > LIVE_MAX: return cut()      # characters as the Worker counts them
        now = time.monotonic(); t, n = self.pace; n = min(LIVE_BURST, n + (now - t) * LIVE_PER_SECOND)
        self.pace = [now, n - 1 if n >= 1 else n]
        if n < 1: return cut()
        if RELAY.live_drop and random.random() < RELAY.live_drop: return
        self.due = max(self.due, now + RELAY.live_lag + random.random() * RELAY.live_jitter)
        with self.lcv: self.lq.append((self.due, text)); self.lcv.notify()

    def carry(self):
        while True:
            with self.lcv:
                while not self.lq:
                    if self.closed: return
                    self.lcv.wait(1)
                due, text = self.lq.popleft()
            wait = due - time.monotonic()
            if wait > 0: time.sleep(wait)
            RELAY.others(self, text)        # frames already on their way arrive, even if the sender has gone since

    def kill(self):
        self.closed = True
        try: self.h.connection.shutdown(2)
        except OSError: pass


class Relay:
    def __init__(self):
        self.cv = threading.Condition(); self.lock = self.cv
        self.msgs, self.alerts, self.posts, self.seq, self.presence, self.conns = {}, [], 0, 0, [], []
        self.devices = {}; self.down = False; self.lag = 0; self.reports = []; self.report_status = 0
        self.live_lag = self.live_jitter = self.live_drop = 0; self.live_count = self.live_cut = 0

    def add(self, topic, message):
        with self.cv:
            self.seq += 1
            m = {'id': self.seq, 'time': int(time.time()), 'message': message}
            self.msgs.setdefault(topic, []).append(m)
            conns = [c for c in self.conns if c.topic == topic and not c.closed]
        frame = json.dumps(m)
        for c in conns: c.send(frame)
        return m

    def clear(self):
        with self.cv: self.msgs.clear()

    def sockets(self, topic=None):
        with self.cv: return [c for c in self.conns if not c.closed and (topic is None or c.topic == topic)]

    def drop(self, topic=None):
        for c in self.sockets(topic): c.kill()

    def go_down(self): self.down = True; self.drop()
    def come_up(self): self.down = False

    def others(self, conn, frame):
        for c in self.sockets(conn.topic):
            if c is not conn: c.send(frame)


RELAY = Relay()


class RelayHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a): pass

    def cors(self):
        self.send_header('Access-Control-Allow-Origin', '*'); self.send_header('Access-Control-Allow-Headers', '*'); self.send_header('Access-Control-Allow-Methods', 'GET,POST,OPTIONS')

    def reply(self, code, body=b'{}', ctype='application/json'):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(code); self.cors(); self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

    def path_parts(self):
        u = urllib.parse.urlparse(self.path); p = u.path
        if p.startswith('/ntfy/') or p == '/ntfy': p = p[5:] or '/'
        return [x for x in p.split('/') if x], urllib.parse.parse_qs(u.query)

    def do_OPTIONS(self):
        self.send_response(204); self.cors(); self.send_header('Content-Length', '0'); self.end_headers()

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0); body = self.rfile.read(n).decode('utf-8', 'replace')
        parts, _ = self.path_parts()
        if RELAY.down: self.close_connection = True; return
        if RELAY.lag: time.sleep(RELAY.lag)
        RELAY.posts += 1
        if parts == ['__clear']: RELAY.clear(); return self.reply(200)
        if parts == ['report'] and RELAY.report_status: return self.reply(RELAY.report_status, 'refused (test)', 'text/plain')
        if parts == ['report']:
            try: o = json.loads(body); assert isinstance(o, dict) and (str(o.get('text') or '').strip() or o.get('shot'))
            except (ValueError, AssertionError): return self.reply(400, 'not a report', 'text/plain')
            with RELAY.cv: o['id'] = len(RELAY.reports) + 1; RELAY.reports.append(o)
            return self.reply(200, json.dumps({'ok': True, 'id': o['id']}))
        if not parts or parts == ['alert']:
            try: RELAY.alerts.append(json.loads(body))
            except ValueError: return self.reply(400, 'bad json', 'text/plain')
            return self.reply(200, json.dumps({'ok': True, 'via': 'push'}) if RELAY.devices.get(RELAY.alerts[-1].get('topic')) else '{}')
        if parts == ['push']:
            o = json.loads(body); d = RELAY.devices.setdefault(o['topic'], {})
            if o.get('off'): d.pop(o['token'], None)
            else: d[o['token']] = o.get('env')
            return self.reply(200, '{"ok": true}')
        if len(parts) == 2 and parts[0] == 'reports':
            with RELAY.cv: r = next((r for r in RELAY.reports if str(r['id']) == parts[1]), None)
            if not r: return self.reply(404, 'no such report', 'text/plain')
            o = json.loads(body or '{}'); r.update({k: o[k] for k in ('status', 'note') if k in o}); r['changed'] = int(time.time())
            return self.reply(200, json.dumps({k: v for k, v in r.items() if k not in ('state', 'shot')}))
        if len(parts) != 1: return self.reply(404, 'no such game', 'text/plain')
        if not body.strip(): return self.reply(400, 'empty message', 'text/plain')
        m = RELAY.add(parts[0], body)
        self.reply(200, json.dumps({'id': m['id'], 'time': m['time']}))

    def do_GET(self):
        if RELAY.down: self.close_connection = True; return
        parts, q = self.path_parts()
        since = (q.get('since') or ['all'])[0]; since = int(since) if since.isdigit() else 0
        if parts and parts[0] == 'reports':
            with RELAY.cv: lst = list(RELAY.reports)
            if len(parts) == 1: return self.reply(200, json.dumps({'reports': [{k: v for k, v in r.items() if k not in ('state', 'shot')} for r in lst if r['id'] > since]}))
            r = next((r for r in lst if str(r['id']) == parts[1]), None)
            return self.reply(200, json.dumps(r)) if r else self.reply(404, 'no such report', 'text/plain')
        if len(parts) == 2 and parts[1] == 'json':
            with RELAY.cv: lst = [m for m in RELAY.msgs.get(parts[0], []) if m['id'] > since]
            return self.reply(200, ''.join(json.dumps(m) + '\n' for m in lst), 'application/x-ndjson')
        if len(parts) == 2 and parts[1] == 'ws' and (self.headers.get('Upgrade') or '').lower() == 'websocket':
            return self.websocket(parts[0], since)
        if not parts: return self.reply(200, 'mock game relay\n', 'text/plain')
        self.reply(404, 'not here', 'text/plain')

    # ---- WebSocket (RFC 6455, text frames only) ----
    def websocket(self, topic, since):
        if LIVE.fullmatch(topic) and len(RELAY.sockets(topic)) >= LIVE_SOCKETS: return self.reply(429, 'too many connections to this game', 'text/plain')
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)       # small frames go out at once
        acc = base64.b64encode(hashlib.sha1((self.headers['Sec-WebSocket-Key'] + GUID).encode()).digest()).decode()
        self.send_response(101); self.send_header('Upgrade', 'websocket'); self.send_header('Connection', 'Upgrade'); self.send_header('Sec-WebSocket-Accept', acc); self.end_headers()
        self.close_connection = True
        conn = Conn(self, topic)
        with RELAY.cv:      # backlog and joining under one lock: no message is missed or sent twice
            for m in RELAY.msgs.get(topic, []):
                if m['id'] > since: conn.send(json.dumps(m))
            RELAY.conns.append(conn)
        try:
            while not conn.closed:
                op, data = self.read_frame()
                if op is None or op == 0x8:
                    conn.send(b'', 0x8); break
                if op == 0x9: conn.send(data, 0xA); continue
                if op != 0x1: continue
                t = data.decode('utf-8', 'replace')
                if t == 'ping': conn.send('pong'); continue
                if t[:1] == '~':
                    if conn.live: conn.live_frame(t)
                    continue
                if len(t) <= 4 and t[:1] in ('h', 'g'):
                    s = t[1:]
                    if len(s) <= 1 and s.isalpha():
                        conn.seat = s
                        RELAY.presence.append((topic, t))
                        RELAY.others(conn, json.dumps({'p': t[0], 's': s}))
        except (OSError, ValueError):
            pass
        finally:
            conn.closed = True
            with RELAY.cv:
                if conn in RELAY.conns: RELAY.conns.remove(conn)
            if conn.seat: RELAY.others(conn, json.dumps({'p': 'g', 's': conn.seat}))

    def read_exact(self, n):
        b = b''
        while len(b) < n:
            c = self.rfile.read(n - len(b))
            if not c: raise OSError('closed')
            b += c
        return b

    def read_frame(self):
        try: h = self.read_exact(2)
        except OSError: return None, None
        op, ln, masked = h[0] & 0x0F, h[1] & 0x7F, h[1] & 0x80
        if ln == 126: ln = struct.unpack('>H', self.read_exact(2))[0]
        elif ln == 127: ln = struct.unpack('>Q', self.read_exact(8))[0]
        mask = self.read_exact(4) if masked else b'\0\0\0\0'
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(self.read_exact(ln)))
        return op, data


def serve_relay(port, host='127.0.0.1'):
    s = ThreadingHTTPServer((host, port), RelayHandler); s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s
