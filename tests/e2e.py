#!/usr/bin/env python3
"""End-to-end tests with Playwright (Python) driving the installed Google Chrome at phone size.
Two browser contexts = two phones. tests/mock_relay.py stands in for the game relay (POST + WebSocket) and for ntfy.sh (JSON alerts).
Run: <venv>/bin/python tests/e2e.py [--only name] [--shots DIR]
"""
import json, os, random, struct, sys, tempfile, threading, time, shutil, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler, SimpleHTTPRequestHandler
from functools import partial
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = None
if '--shots' in sys.argv: SHOTS = sys.argv[sys.argv.index('--shots') + 1]; os.makedirs(SHOTS, exist_ok=True)
ONLY = sys.argv[sys.argv.index('--only') + 1] if '--only' in sys.argv else None
PHONE = {'width': 390, 'height': 844}
results = []

# ---------------- mock game relay (moves) + ntfy alerts: tests/mock_relay.py ----------------
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mock_relay import RELAY, serve_relay

def serve(handler, port):
    s = ThreadingHTTPServer(('127.0.0.1', port), handler); s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start(); return s
class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
# free ports picked by the system (fixed ones clash with other local servers); SITE_PORT / RELAY_PORT to pin them
_site = serve(partial(Quiet, directory=ROOT), int(os.environ.get('SITE_PORT') or 0)); _relay = serve_relay(int(os.environ.get('RELAY_PORT') or 0))
SITE_PORT, RELAY_PORT = _site.server_address[1], _relay.server_address[1]
# LIVE=https://jeremyeic.github.io/saltmarket/ plays the published site through the real game relay (alerts stay mocked)
LIVE = os.environ.get('LIVE')
URL = LIVE or 'http://127.0.0.1:%d/' % SITE_PORT
INIT = """(() => { const R='http://127.0.0.1:%d'; window.__RELAY=R;
  const of=window.fetch; window.fetch=(u,o)=>of(typeof u==='string'?u.replace('https://ntfy.sh',R):u,o);
  window.__hide=h=>{ Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>h?'hidden':'visible'}); Object.defineProperty(document,'hidden',{configurable:true,get:()=>!!h}); document.dispatchEvent(new Event('visibilitychange')); };
  window.__flashes=0; const watch=()=>new MutationObserver(ms=>{ for(const m of ms) for(const n of m.addedNodes) if(n.classList&&n.classList.contains('turnflash')) window.__flashes++; }).observe(document.documentElement,{childList:true,subtree:true});
  if(document.documentElement) watch(); else document.addEventListener('readystatechange', watch, {once:true});
})();""" % RELAY_PORT
if LIVE: INIT = INIT.replace(" window.__RELAY=R;", "").replace("window.fetch=(u,o)=>of(typeof u==='string'?u.replace('https://ntfy.sh',R):u,o);", "")
def _fake_ntfy(route, request):
    """LIVE: turn alerts (to the relay's /alert) are caught here instead of reaching ntfy.sh (an https page can't reach the local mock)."""
    if request.method == 'POST':
        try: RELAY.alerts.append(json.loads(request.post_data or '{}'))
        except ValueError: pass
    route.fulfill(status=200, body='{}', headers={'Access-Control-Allow-Origin': '*', 'Content-Type': 'application/json'})

# ---------------- helpers ----------------
class Phone:
    def __init__(self, ctx, name):
        self.ctx = ctx; self.name = name; self.errors = []
        self.page = ctx.pages[0] if ctx.pages else ctx.new_page()
        self.page.on('console', lambda m: m.type == 'error' and self.errors.append(m.text))
        self.page.on('pageerror', lambda e: self.errors.append('pageerror: ' + str(e)))
    def ev(self, js, arg=None): return self.page.evaluate(js, arg) if arg is not None else self.page.evaluate(js)
    def click(self, sel, timeout=5000): self.page.locator(sel).first.click(timeout=timeout)
    def visible(self, sel): return self.page.locator(sel).first.is_visible()
    def moves(self): return self.ev('() => window.__SM.G ? window.__SM.G.moves.length : -1')
    def hash(self): return self.ev('() => window.__SM.S ? window.__SM.P.stateHash(window.__SM.S) : null')
    def shot(self, n):
        if SHOTS: self.page.screenshot(path=os.path.join(SHOTS, n + '.png'))

def new_ctx(browser, **kw):
    ctx = browser.new_context(viewport=PHONE, device_scale_factor=2, service_workers='block', permissions=['microphone', 'clipboard-read', 'clipboard-write'], **kw)
    ctx.add_init_script(INIT)
    if LIVE: ctx.route('https://ntfy.sh/**', _fake_ntfy); ctx.route('https://game-relay.jeremyeichhorn.workers.dev/alert', _fake_ntfy)
    return ctx

def bar(ph):
    """Close any open sheet or the final scores so the board and top bar are reachable."""
    for _ in range(4):
        dismiss(ph)
        if not ph.page.locator('#layer .scrim').count(): return
        for sel in ('.scrim [data-act=close]', '.scrim [data-act=closeover]'):
            if ph.page.locator(sel).count():
                try: ph.page.locator(sel).first.click(timeout=2000); break
                except Exception: pass
        time.sleep(0.2)
def dismiss(ph):
    for _ in range(6):
        did = False
        for sel in ['.gate [data-act=gateok]', '.toast [data-act=toastok]', '.recap[data-act=recapok]']:
            loc = ph.page.locator(sel)
            if loc.count() and loc.first.is_visible():
                try: loc.first.click(timeout=1500); did = True
                except Exception: pass
        if not did: return

def choose(ph, rng):
    L = ph.ev('() => window.__SM.canAct() ? window.__SM.E.legal(window.__SM.S) : []')
    if not L: return None
    w = [0.06 if a['t'] == 'swap' else 3 if a['t'] == 'sell' else 2 if a['t'] == 'take' else 1.5 for a in L]
    return rng.choices(L, weights=w)[0]

def ui_do(ph, a):
    """Perform one move by clicking through the real UI: select cards, then confirm."""
    bar(ph)
    if ph.page.locator('[data-act=clearsel]').count(): ph.click('[data-act=clearsel]')
    t = a['t']; seat = ph.ev('() => window.__SM.E.actor(window.__SM.S)')
    mk = lambda i: ph.click('#market [data-k="m%d"]' % i)
    hand = lambda g, j: ph.click('#handcards [data-k="h%s%d-%d"]' % (seat, g, j))
    if t == 'take': mk(a['i']); ph.click('[data-act=dogo]')
    elif t == 'skiffs':
        if random.random() < 0.5: ph.click('[data-act=doskiffs]')
        else: mk(ph.ev('() => window.__SM.S.market.indexOf(6)')); ph.click('[data-act=dogo]')
    elif t == 'sell':
        for j in range(a['n']): hand(a['g'], j)
        ph.click('[data-act=dogo]')
    elif t == 'swap':
        for i in range(5):
            if a['m'] & (1 << i): mk(i)
        used = {}
        for g in a['g']:
            if g == 6: ph.click('[data-act=skp]')
            else: hand(g, used.get(g, 0)); used[g] = used.get(g, 0) + 1
        ph.click('[data-act=dogo]')
    else: raise Exception('unknown move ' + t)

def wait_moves(ph, n, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if ph.moves() >= n: return True
        time.sleep(0.05)
    return False

def check(name, cond, detail=''):
    results.append((name, bool(cond), detail)); print(('PASS ' if cond else 'FAIL ') + name + ((' :: ' + str(detail)) if detail and not cond else ''))
    return cond

def no_errors(name, *phones):
    errs = [p.name + ': ' + e for p in phones for e in p.errors]
    check(name + ': no console errors', not errs, errs[:5])

def host_online(ph, name, seat='A'):
    ph.page.goto(URL); ph.page.fill('#myname', name)
    ph.click('[data-act=hostnet]'); dismiss_primer(ph)
    return ph.ev('() => window.__SM.G.gid')
def dismiss_primer(ph):
    for _ in range(4):
        dismiss(ph)
        if ph.visible('.scrim [data-act=close]'):
            try: ph.click('.scrim [data-act=close]', timeout=2000)
            except Exception: time.sleep(0.3)
def join_online(ph, name, code):
    ph.page.goto(URL); ph.page.fill('#myname', name); ph.click('[data-act=joinnet]'); ph.page.fill('#jcode', code); ph.click('[data-act=joingo]')
    ph.page.wait_for_function('() => window.__SM.G && window.__SM.G.mySeat', timeout=15000)

def play_two(A, B, rng, steps, undo_at=(), label='online'):
    """Play moves on whichever phone holds the acting seat, checking both stay in step."""
    phones = {'A': A, 'B': B}; mism = 0
    for i in range(steps):
        over = A.ev('() => window.__SM.S.phase') == 'over'
        if over: break
        seat = A.ev('() => { const S=window.__SM.S, a=window.__SM.E.actor(S), G=window.__SM.G; return G.oneSeat ? G.oneSeat : a; }')
        me = A if A.ev('() => window.__SM.G.mySeat') == seat else B
        other = B if me is A else A
        if i in undo_at and me.ev('() => window.__SM.canUndo()'):
            n0 = me.moves(); dismiss(me)
            try: me.page.locator('[data-act=undo]').last.click(timeout=5000); me.click('[data-act=undook]')
            except Exception as e:
                me.shot('fail-undo-%d' % n0); print('UNDO STATE', me.ev('() => JSON.stringify({ sheet:window.__SM.ui.sheet, gate:window.__SM.ui.gate, toast:window.__SM.ui.toastQ, top:(()=>{const b=document.querySelector("[data-act=undo]").getBoundingClientRect(); const el=document.elementFromPoint(b.x+b.width/2,b.y+b.height/2); return el&&el.outerHTML.slice(0,200);})()})')); raise
            wait_moves(other, n0 + 1); time.sleep(0.2)
            if not check(label + ': take-back syncs at move %d' % n0, A.hash() == B.hash(), (A.hash(), B.hash())): mism += 1
            continue
        a = choose(me, rng)
        if a is None: time.sleep(0.2); continue
        n0 = me.moves()
        try: ui_do(me, a)
        except Exception as e:
            me.shot('fail-%s-%d' % (label, i)); check(label + ': UI move %s' % json.dumps(a), False, str(e)[:300]); return False
        if not wait_moves(me, n0 + 1, 6): check(label + ': move registered %s' % json.dumps(a), False); return False
        if not wait_moves(other, n0 + 1, 15): check(label + ': other phone got move %d' % (n0 + 1), False); return False
        if A.hash() != B.hash():
            time.sleep(0.5)
            if A.hash() != B.hash(): mism += 1; check(label + ': hashes match after move %d' % n0, False, (A.hash(), B.hash()))
    return mism == 0

# ---------------- tests ----------------
def t_onephone_full(browser):
    ctx = new_ctx(browser); ph = Phone(ctx, 'solo'); rng = random.Random(7)
    ph.page.goto(URL); check('home loads', ph.page.locator('h1').inner_text().strip() == 'Saltmarket')
    ph.shot('home'); ph.click('[data-act=local]'); dismiss(ph); dismiss_primer(ph)
    ph.shot('solo-start')
    n = 0; rounds_seen = 0
    while ph.ev('() => window.__SM.S.phase') != 'over' and n < 900:
        r = ph.ev('() => window.__SM.S.rounds.length')
        if r > rounds_seen:
            rounds_seen = r; time.sleep(0.3)
            check('one phone: round %d summary pops up' % r, ph.ev('() => window.__SM.ui.sheet && window.__SM.ui.sheet.k') == 'round' or ph.ev('() => window.__SM.S.phase') == 'over')
            ph.shot('solo-round-%d' % r)
        a = choose(ph, rng)
        if a is None: dismiss(ph); n += 1; continue
        m0 = ph.moves()
        try: ui_do(ph, a)
        except Exception as e: ph.shot('fail-solo'); check('one phone: UI move ' + json.dumps(a), False, str(e)[:300]); break
        if not wait_moves(ph, m0 + 1, 5): ph.shot('fail-solo-reg'); check('one phone: move registered ' + json.dumps(a), False, ph.ev('() => document.getElementById("actpanel") && document.getElementById("actpanel").innerText')); break
        if n in (6, 40): ph.shot('solo-mid-%d' % n)
        n += 1
    over = ph.ev('() => window.__SM.S.phase') == 'over'
    check('one phone: match finishes (%d moves)' % n, over)
    if over:
        time.sleep(0.6); ph.shot('solo-over')
        w = ph.ev('() => { const S=window.__SM.S; return {w:S.winner.who, pen:S.pen, wins:S.rounds.filter(r=>r.winner===S.winner.who).length, ok:S.rounds.every(r=>!r.winner||r.tie||r[r.winner].total>r[r.winner==="A"?"B":"A"].total)}; }')
        check('one phone: winner has 2 pennants and won 2 rounds on coins', w['pen'][w['w']] == 2 and w['wins'] == 2 and w['ok'], w)
        title = ph.page.locator('.scrim .banner h2').inner_text()
        check('one phone: final screen names the winner', ph.ev('() => window.__SM.S.names[window.__SM.S.winner.who]') in title, title)
        ph.click('[data-act=rematch]'); dismiss(ph)
        check('one phone: rematch starts a fresh game', ph.ev('() => window.__SM.S.phase === "play" && window.__SM.G.moves.length === 0'))
    no_errors('one phone', ph); ctx.close()

def t_online(browser):
    RELAY.alerts.clear()
    A = Phone(new_ctx(browser), 'A'); B = Phone(new_ctx(browser), 'B'); rng = random.Random(11)
    code = host_online(A, 'Ana')
    A.shot('online-host')
    join_online(B, 'Ben', code)
    check('online: guest takes seat B', B.ev('() => window.__SM.G.mySeat') == 'B')
    A.page.wait_for_function('() => window.__SM.G.joined', timeout=10000)
    check('online: host sees guest name', A.ev('() => window.__SM.G.names.B') == 'Ben')
    ok = play_two(A, B, rng, 60, undo_at=(5, 17, 30))
    check('online: 60 moves in step', ok)
    check('online: turn flash fired on the receiving phone', A.ev('() => window.__flashes') + B.ev('() => window.__flashes') > 0, [ph.ev('() => { const M=window.__SM; return {fl:window.__flashes, q:M.ui.quietUntil-Date.now(), cap:M.ui.quietCap-Date.now(), pf:M.prefs.flash, one:M.G.oneSeat, seat:M.G.mySeat, net:M.G.net, role:M.G.role}; }') for ph in (A,B)])
    A.shot('online-A'); B.shot('online-B')
    # game check code shown in the connection sheet matches
    bar(A); bar(B); A.click('[data-act=link]'); B.click('[data-act=link]')
    ha = A.page.locator('#shash').inner_text(); hb = B.page.locator('#shash').inner_text()
    check('online: game check codes match', ha == hb and len(ha) == 4, (ha, hb))
    A.shot('online-link'); A.click('.scrim [data-act=close]'); B.click('.scrim [data-act=close]')
    # switch to one phone on A, B watches
    bar(A); A.click('[data-act=menu]'); A.click('[data-act=onephone]')
    B.page.wait_for_function('() => window.__SM.G.oneSeat === "A"', timeout=10000)
    check('online: other phone shows watching live', 'Watching live' in B.page.locator('.turnbar').inner_text())
    B.shot('watching')
    n0 = A.moves(); i = 0
    while i < 8 and A.ev('() => window.__SM.S.phase') == 'play':
        a = choose(A, rng); m0 = A.moves(); ui_do(A, a); wait_moves(A, m0 + 1, 5); i += 1
    wait_moves(B, A.moves(), 15); time.sleep(0.3)
    check('online: watcher follows one-phone moves', A.hash() == B.hash() and A.moves() > n0, (A.moves(), B.moves()))
    bar(A); A.click('[data-act=menu]'); A.click('[data-act=twophones]')
    B.page.wait_for_function('() => !window.__SM.G.oneSeat', timeout=10000)
    check('online: back to two phones', True)
    ok = play_two(A, B, rng, 700)
    check('online: plays to the end in step', ok and A.ev('() => window.__SM.S.phase') == 'over', A.ev('() => window.__SM.S.phase'))
    time.sleep(0.4); A.shot('online-over-A'); B.shot('online-over-B')
    check('online: both phones agree on the winner', A.ev('() => JSON.stringify(window.__SM.S.winner)') == B.ev('() => JSON.stringify(window.__SM.S.winner)'))
    no_errors('online', A, B); A.ctx.close(); B.ctx.close()

def t_upgrade(browser):
    A = Phone(new_ctx(browser), 'A2'); B = Phone(new_ctx(browser), 'B2'); rng = random.Random(5)
    A.page.goto(URL); A.page.fill('#myname', 'Ana'); A.click('[data-act=local]'); dismiss(A); dismiss_primer(A)
    for _ in range(12):
        a = choose(A, rng); m0 = A.moves(); ui_do(A, a); wait_moves(A, m0 + 1, 5)
    bar(A); A.click('[data-act=menu]'); A.click('[data-act=upgrade]'); A.click('[data-act=upseat][data-s="A"]'); A.click('[data-act=upgo]')
    code = A.ev('() => window.__SM.G.gid')
    # the game already has moves, so the second phone asks which player it is; the guest seat is still open
    B.page.goto(URL); B.page.fill('#myname', 'Ben'); B.click('[data-act=joinnet]'); B.page.fill('#jcode', code); B.click('[data-act=joingo]')
    B.page.wait_for_selector('[data-act=seatpick]', timeout=20000)
    labels = B.page.locator('[data-act=seatpick]').all_inner_texts()
    check('upgrade: the second phone offers the open seat under its own name', any('Join as Ben' in l for l in labels), labels)
    B.page.locator('[data-act=seatpick][data-s=B]').click()
    B.page.wait_for_function('() => window.__SM.G.mySeat', timeout=10000)
    A.page.wait_for_function('() => window.__SM.G.joined', timeout=10000)
    check('upgrade: the host learns the guest name', A.ev('() => window.__SM.G.names.B') == 'Ben')
    ok = wait_moves(B, A.moves(), 15); time.sleep(0.3)
    check('upgrade: second phone catches up on every move', ok and A.hash() == B.hash(), (A.moves(), B.moves()))
    check('upgrade: guest got the other seat', B.ev('() => window.__SM.G.mySeat') == 'B')
    ok = play_two(A, B, rng, 20, label='upgrade')
    check('upgrade: keeps playing in step', ok)
    no_errors('upgrade', A, B); A.ctx.close(); B.ctx.close()

def t_alerts(browser):
    RELAY.alerts.clear()
    A = Phone(new_ctx(browser), 'A3'); B = Phone(new_ctx(browser), 'B3'); rng = random.Random(3)
    code = host_online(A, 'Ana'); join_online(B, 'Ben', code)
    A.page.wait_for_function('() => window.__SM.G.joined', timeout=10000)
    bar(B); B.click('[data-act=link]'); B.click('[data-act=talert]')
    check('alerts: topic shown with copy and test buttons', B.visible('[data-act=acopy]') and B.visible('[data-act=atest]'))
    B.shot('alerts-on'); dismiss(B); B.click('.scrim [data-act=close]')
    A.page.wait_for_function('() => window.__SM.G.alertIds && window.__SM.G.alertIds.B', timeout=10000)
    check('alerts: host learned the guest alert topic', True)
    # round 1's opener is random: if B opens, B plays until it's A's turn
    while B.ev('() => window.__SM.E.actor(window.__SM.S)') == 'B':
        dismiss(B); a = choose(B, rng); m0 = B.moves(); ui_do(B, a); wait_moves(B, m0 + 1, 5); wait_moves(A, m0 + 1, 10)
    # B has the game open in front of it: no push when the turn passes to B
    A.page.wait_for_function('() => window.__SM.NET.here("B")', timeout=20000)
    RELAY.alerts.clear(); dismiss(A)
    while A.ev('() => window.__SM.E.actor(window.__SM.S)') == 'A':
        a = choose(A, rng); m0 = A.moves(); ui_do(A, a); wait_moves(A, m0 + 1, 5)
    wait_moves(B, A.moves(), 10); time.sleep(1.5)
    check('alerts: no push while the other phone is looking at the game', not RELAY.alerts, RELAY.alerts)
    # B plays back to A, then puts the phone away (page hidden)
    while B.ev('() => window.__SM.E.actor(window.__SM.S)') == 'B':
        dismiss(B); a = choose(B, rng); m0 = B.moves(); ui_do(B, a); wait_moves(B, m0 + 1, 5); wait_moves(A, m0 + 1, 10)
    B.ev('() => window.__hide(true)')
    A.page.wait_for_function('() => !window.__SM.NET.here("B")', timeout=10000)
    check('alerts: a hidden phone counts as away', True)
    RELAY.alerts.clear(); dismiss(A)
    # A plays until the turn passes to B
    while A.ev('() => window.__SM.E.actor(window.__SM.S)') == 'A':
        a = choose(A, rng); m0 = A.moves(); ui_do(A, a); wait_moves(A, m0 + 1, 5)
    t0 = time.time()
    while not RELAY.alerts and time.time() - t0 < 10: time.sleep(0.1)
    check('alerts: a push was sent when the turn passed', bool(RELAY.alerts))
    if not RELAY.alerts: return
    al = RELAY.alerts[-1]; click = al['click']
    check('alerts: push goes to the guest topic with a game link', al['topic'].startswith('saltmarket-turn-') and ('g=' + code) in click and 's=B' in click and 'h=A' in click, al)
    check('alerts: message carries the game check code', 'check ' in al['message'], al['message'])
    wait_moves(B, A.moves(), 10)
    # open the link in a brand-new browser with nothing saved
    C = Phone(new_ctx(browser), 'C3')
    C.page.goto(click)
    ok = wait_moves(C, A.moves(), 15); time.sleep(0.3)
    check('alerts: fresh browser rebuilds the game from the link', ok and C.hash() == A.hash() and C.ev('() => window.__SM.G.mySeat') == 'B', (C.moves(), A.moves()))
    check('alerts: quiet catch-up (no recap, no flash)', C.ev('() => !window.__SM.ui.recap && window.__flashes === 0'))
    check('alerts: link cleaned from the address bar', '?' not in C.page.url)
    C.shot('alert-link')
    a = choose(C, rng); m0 = C.moves(); ui_do(C, a); wait_moves(C, m0 + 1, 5)
    ok = wait_moves(A, m0 + 1, 15); time.sleep(0.2)
    check('alerts: move from the link copy reaches the host', ok and A.hash() == C.hash())
    B.page.reload(); B.page.wait_for_function('() => window.__SM.G', timeout=10000)
    ok = wait_moves(B, m0 + 1, 15); time.sleep(0.2)
    check('alerts: original copy catches up when reopened', ok and B.hash() == A.hash(), (B.moves(), A.moves()))
    # relay expiry: clear it, then a fresh copy must recover through a catch-up request answered by the host
    urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:%d/__clear' % RELAY_PORT, data=b'', method='POST')).read()
    D = Phone(new_ctx(browser), 'D3'); D.page.goto(click)
    ok = wait_moves(D, A.moves(), 20); time.sleep(0.3)
    check('alerts: after relay expiry a new copy recovers via catch-up request', ok and D.hash() == A.hash(), (D.moves(), A.moves()))
    no_errors('alerts', A, B, C, D)
    for p in (A, B, C, D): p.ctx.close()

def t_relay(browser):
    """The game relay: a dropped connection comes back by itself and fetches only what it missed; a relay that has
    forgotten the game (as on the switch from ntfy.sh, or after 30 quiet days) is refilled by the phone that reopens."""
    A = Phone(new_ctx(browser), 'A4'); B = Phone(new_ctx(browser), 'B4'); rng = random.Random(21)
    code = host_online(A, 'Ana'); join_online(B, 'Ben', code)
    A.page.wait_for_function('() => window.__SM.G.joined', timeout=10000)
    ok = play_two(A, B, rng, 6, label='relay'); check('relay: first moves in step', ok)
    topic = A.ev('() => window.__SM.NET.topicOf(window.__SM.G.gid)')
    check('relay: both phones hold a socket', len(RELAY.sockets(topic)) == 2, len(RELAY.sockets(topic)))
    RELAY.drop(topic)
    A.page.wait_for_function('() => window.__SM.NET.status === "online"', timeout=15000)
    B.page.wait_for_function('() => window.__SM.NET.status === "online"', timeout=15000)
    check('relay: both reconnect after a dropped connection', len(RELAY.sockets(topic)) == 2)
    ok = play_two(A, B, rng, 6, label='relay'); check('relay: moves flow again after reconnecting', ok)
    # the relay forgets the game; B closes and reopens it: A answers B's catch-up request
    RELAY.clear(); n = A.moves(); h = A.hash()
    B.page.reload(); B.page.wait_for_function('() => window.__SM.G && window.__SM.NET.status === "online"', timeout=15000); dismiss(B)
    ok = play_two(A, B, rng, 4, label='relay'); check('relay: play continues after the relay forgot the game', ok and A.moves() > n)
    check('relay: a reload on the same game in step', A.hash() == B.hash())
    check('relay: messages reached the relay as one game topic', topic.startswith('saltmarket-' + code + '-'), topic)
    no_errors('relay', A, B); A.ctx.close(); B.ctx.close()

def t_seat(browser):
    """A phone that enters the code of a game already under way asks which player it is and takes over that side
    (no new name, no new guest); a fresh invite still joins without asking; it also works after the relay forgot the game."""
    A = Phone(new_ctx(browser), 'A6'); B = Phone(new_ctx(browser), 'B6'); rng = random.Random(33)
    code = host_online(A, 'Ana'); join_online(B, 'Ben', code)
    check('seat: a fresh invite joins as the guest without asking', B.ev('() => window.__SM.G.mySeat') == 'B' and not B.visible('[data-act=seatpick]'))
    A.page.wait_for_function('() => window.__SM.G.joined', timeout=10000)
    ok = play_two(A, B, rng, 5, label='seat'); check('seat: first moves in step', ok)
    names = lambda ph: ph.ev('() => window.__SM.G.names')
    def join_code(ph, name):
        ph.page.goto(URL); ph.page.fill('#myname', name); ph.click('[data-act=joinnet]'); ph.page.fill('#jcode', code); ph.click('[data-act=joingo]')
        ph.page.wait_for_selector('[data-act=seatpick]', timeout=20000)
        return ph.page.locator('[data-act=seatpick]').all_inner_texts()
    # a new phone with another name takes over Ana's side
    C = Phone(new_ctx(browser), 'C6'); labels = join_code(C, 'Cyd')
    check('seat: the picker names both players', any('Ana' in l for l in labels) and any('Ben' in l for l in labels), labels)
    time.sleep(1); C.shot('seat-picker')
    C.page.locator('[data-act=seatpick][data-s=A]').click()
    C.page.wait_for_function('() => window.__SM.G.mySeat === "A"', timeout=10000)
    wait_moves(C, A.moves()); time.sleep(0.6)
    check('seat: the new phone is in step', C.hash() == A.hash(), (C.hash(), A.hash()))
    check('seat: the new phone holds the host seat', C.ev('() => window.__SM.G.role') == 'host')
    check('seat: names unchanged on every phone', names(A) == names(B) == names(C) == {'A': 'Ana', 'B': 'Ben'}, (names(A), names(B), names(C)))
    errs = A.errors[:]; A.ctx.close()          # the old phone is gone: play on with the new one
    ok = play_two(C, B, rng, 4, label='seat-new'); check('seat: the new phone and the guest play on', ok)
    if not LIVE:
        # the relay forgets the game; one more phone takes over Ben's side while the others are open
        RELAY.clear()
        D = Phone(new_ctx(browser), 'D6'); labels = join_code(D, 'Dee')
        check('seat: after the relay forgot, the picker still names both players', any('Ana' in l for l in labels) and any('Ben' in l for l in labels), labels)
        D.page.locator('[data-act=seatpick][data-s=B]').click()
        D.page.wait_for_function('() => window.__SM.G.mySeat === "B"', timeout=10000)
        wait_moves(D, C.moves()); time.sleep(0.6)
        check('seat: that phone catches up on every move', D.hash() == C.hash() and D.moves() == C.moves(), (D.moves(), C.moves()))
        errs += B.errors; B.ctx.close()
        ok = play_two(C, D, rng, 4, label='seat-forgot'); check('seat: play goes on with two replacement phones', ok)
        check('seat: names still unchanged', names(C) == names(D) == {'A': 'Ana', 'B': 'Ben'}, (names(C), names(D)))
        no_errors('seat', C, D); D.ctx.close()
    else: errs += B.errors; B.ctx.close(); no_errors('seat', C)
    check('seat: no console errors on the old phones', not errs, errs[:5])
    C.ctx.close()

def t_reopen(pw):
    d = tempfile.mkdtemp(prefix='sm-persist-'); rng = random.Random(9)
    ctx = pw.chromium.launch_persistent_context(d, channel='chrome', headless=True, viewport=PHONE, service_workers='block')
    ctx.add_init_script(INIT); ph = Phone(ctx, 'persist')
    ph.page.goto(URL); ph.click('[data-act=local]'); dismiss(ph); dismiss_primer(ph)
    for _ in range(15):
        a = choose(ph, rng); m0 = ph.moves(); ui_do(ph, a); wait_moves(ph, m0 + 1, 5)
    h = ph.hash(); n = ph.moves(); gid = ph.ev('() => window.__SM.G.gid'); ctx.close()
    ctx = pw.chromium.launch_persistent_context(d, channel='chrome', headless=True, viewport=PHONE, service_workers='block')
    ctx.add_init_script(INIT); ph = Phone(ctx, 'persist2'); ph.page.goto(URL)
    ph.page.wait_for_function('() => window.__SM.G', timeout=8000)
    check('reopen: game restored after closing the browser', ph.hash() == h and ph.moves() == n)
    bar(ph)
    try: ph.click('[data-act=menu]'); ph.click('[data-act=home]')
    except Exception:
        ph.shot('fail-reopen'); print('REOPEN STATE', ph.ev('() => JSON.stringify({ sheet:window.__SM.ui.sheet, gate:window.__SM.ui.gate, top:(()=>{const b=document.querySelector("[data-act=menu]").getBoundingClientRect(); const el=document.elementFromPoint(b.x+b.width/2,b.y+b.height/2); return el&&el.outerHTML.slice(0,200);})()})')); raise
    check('reopen: home lists the saved game', ph.page.locator('[data-act=gopen][data-g="%s"]' % gid).count() == 1)
    ph.shot('home-saved')
    ph.click('[data-act=gopen][data-g="%s"]' % gid); dismiss(ph)
    check('reopen: open from the list', ph.hash() == h)
    no_errors('reopen', ph); ctx.close(); shutil.rmtree(d, ignore_errors=True)

def t_offline(browser):
    ctx = browser.new_context(viewport=PHONE); ph = Phone(ctx, 'sw')
    ph.page.goto(URL); ph.page.wait_for_function('() => navigator.serviceWorker && navigator.serviceWorker.controller || new Promise(r=>navigator.serviceWorker.ready.then(()=>r(false)))', timeout=10000)
    ph.page.reload(); time.sleep(1)
    ctx.set_offline(True); ph.page.reload()
    check('offline: page loads from the service worker cache', ph.page.locator('h1').inner_text().strip() == 'Saltmarket')
    check('offline: sound library cached', ph.ev('() => typeof ggwave_factory === "function"'))
    ctx.close()

# ---- sound: real ggwave chirps fed to a fake microphone ----
def wav_write(path, samples, rate=48000):
    data = b''.join(struct.pack('<h', max(-32767, min(32767, int(s * 32767)))) for s in samples)
    with open(path, 'wb') as f:
        f.write(b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVEfmt ' + struct.pack('<IHHIIHH', 16, 1, 1, rate, rate * 2, 2, 16) + b'data' + struct.pack('<I', len(data)) + data)
def chirp_wav(page, texts, path, proto):
    out = []
    for t in texts:
        f = page.evaluate("""async ([t,proto]) => { const gg=await ggwave_factory(); const p=gg.getDefaultParameters(); p.sampleRateInp=48000; p.sampleRateOut=48000;
          const inst=gg.init(p); const w=gg.encode(inst,t,gg.ProtocolId[proto],50); return Array.from(new Float32Array(w.buffer.slice(w.byteOffset,w.byteOffset+w.byteLength))); }""", [t, proto])
        out += [0.0] * 24000 + f
    out += [0.0] * 48000
    wav_write(path, out)
def snd_ctx(pw, d, wav):
    args = ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', '--use-file-for-fake-audio-capture=' + wav, '--autoplay-policy=no-user-gesture-required']
    ctx = pw.chromium.launch_persistent_context(d, channel='chrome', headless=True, viewport=PHONE, args=args, service_workers='block', permissions=['microphone'])
    ctx.add_init_script(INIT); return ctx
def t_sound(pw, proto='GGWAVE_PROTOCOL_ULTRASOUND_FAST'):
    tmp = tempfile.mkdtemp(prefix='sm-snd-'); dA = os.path.join(tmp, 'A'); dB = os.path.join(tmp, 'B')
    silence = os.path.join(tmp, 'silence.wav'); wav_write(silence, [0.0] * 48000)
    A = Phone(snd_ctx(pw, dA, silence), 'sndA'); A.page.goto(URL); A.page.fill('#myname', 'Ana')
    A.ev('(p) => window.__SM.SND.setOpt("proto", p)', proto)
    A.click('[data-act=hostsnd]')
    try: A.page.wait_for_function('() => window.__SM.G && window.__SM.SND.started', timeout=15000)
    except Exception:
        print('SND STATE', A.ev('() => ({G:!!window.__SM.G, started:window.__SM.SND.started, err:window.__SM.SND.err, diag:window.__SM.SND.diag()})'), A.errors); raise
    dismiss_primer(A)
    rng = random.Random(21)
    while A.ev('() => window.__SM.E.actor(window.__SM.S)') == 'A':
        a = choose(A, rng); m0 = A.moves(); ui_do(A, a); wait_moves(A, m0 + 1, 5)
    nA = A.moves()
    A.page.wait_for_function('() => (window.__sndLog||[]).length >= ' + ('2' if nA else '1') + ' && !window.__SM.SND.sending && !window.__SM.SND.queued', timeout=30000)
    texts = A.ev('() => window.__sndLog'); hA = A.hash()
    check('sound: host chirped invite and moves', any(t.startswith('N') for t in texts) and sum(t.count('\nM') + t.startswith('M') for t in texts) >= nA, texts)
    wav = os.path.join(tmp, 'toB.wav'); chirp_wav(A.page, texts, wav, proto); A.ctx.close()
    B = Phone(snd_ctx(pw, dB, wav), 'sndB'); B.page.goto(URL); B.page.fill('#myname', 'Ben')
    B.ev('(p) => window.__SM.SND.setOpt("proto", p)', proto)
    B.click('[data-act=joinsnd]')
    try:
        B.page.wait_for_function('() => window.__SM.G && window.__SM.G.moves.length >= ' + str(nA), timeout=90000)
        got = True
    except Exception: got = False
    check('sound: guest joins by sound and receives all moves (%s)' % proto, got and B.hash() == hA, (B.moves(), B.ev('() => window.__SM.SND.diag()')))
    if not got: B.ctx.close(); return False
    B.shot('sound-joined')
    dismiss(B); m0 = B.moves(); ui_do(B, choose(B, rng)); wait_moves(B, m0 + 1, 5)
    B.page.wait_for_function('() => (window.__sndLog||[]).length >= 1 && !window.__SM.SND.sending && !window.__SM.SND.queued', timeout=30000)
    btexts = B.ev('() => window.__sndLog'); hB = B.hash()
    check('sound: quick-resend button shown while sound is on', B.visible('[data-act=qresend]'))
    wav2 = os.path.join(tmp, 'toA.wav'); chirp_wav(B.page, btexts, wav2, proto); no_errors('sound guest', B); B.ctx.close()
    A = Phone(snd_ctx(pw, dA, wav2), 'sndA2'); A.page.goto(URL); A.page.wait_for_function('() => window.__SM.G', timeout=8000)
    dismiss(A); A.click('.bar2 [data-act=soundon]')
    try: A.page.wait_for_function('() => window.__SM.G.moves.length >= ' + str(nA + 1), timeout=60000); ok = True
    except Exception: ok = False
    check('sound: host hears the guest reply and move', ok and A.hash() == hB, (A.moves(), A.ev('() => window.__SM.SND.diag()')))
    check('sound: host learned guest name by sound', A.ev('() => window.__SM.G.names.B') == 'Ben')
    no_errors('sound host', A); A.ctx.close(); shutil.rmtree(tmp, ignore_errors=True)
    return ok

# ---- Pocket Table's home page: games in progress and deleting them (games-ios docs/LAYOUT.md, sections 3 and 4) ----
# The app's bridges, stood in for: what the page posts is kept in window.__sent. What a page starts is counted in
# window.__count, so ?applist=1 and ?appdelete=<code> can be shown to start nothing.
APP_STUB = """(() => { window.__sent = [];
  const h = n => ({postMessage: m => { try { window.__sent.push([n, JSON.parse(JSON.stringify(m))]); } catch (_) {} }});
  window.webkit = {messageHandlers: {app: h('app'), nearby: h('nearby')}};
  const C = window.__count = {ws: 0, fetch: 0, xhr: 0, raf: 0, interval: 0, audio: 0, play: 0, sw: 0};
  const WS = window.WebSocket; window.WebSocket = class extends WS { constructor(...a){ super(...a); C.ws++; } };
  const F = window.fetch; window.fetch = function(...a){ C.fetch++; return F.apply(this, a); };
  const XO = XMLHttpRequest.prototype.open; XMLHttpRequest.prototype.open = function(...a){ C.xhr++; return XO.apply(this, a); };
  const RAF = window.requestAnimationFrame; window.requestAnimationFrame = function(f){ C.raf++; return RAF.call(window, f); };
  const SI = window.setInterval; window.setInterval = function(...a){ C.interval++; return SI.apply(window, a); };
  const AC = window.AudioContext; if (AC) window.AudioContext = class extends AC { constructor(...a){ super(...a); C.audio++; } };
  const PL = HTMLMediaElement.prototype.play; HTMLMediaElement.prototype.play = function(){ C.play++; return PL.apply(this, arguments); };
  if (window.ServiceWorkerContainer){ const SR = ServiceWorkerContainer.prototype.register; ServiceWorkerContainer.prototype.register = function(...a){ C.sw++; return SR.apply(this, a); }; }
})();"""
STORE = '() => { const o = {}; for (let i = 0; i < localStorage.length; i++){ const k = localStorage.key(i); o[k] = localStorage.getItem(k); } return o; }'
STOPPED = ('applist: the list is told', 'appdelete: the list is told')    # the deliberate stop of those two pages
# What those pages may start: nothing but the relay client's idle heartbeat timer (NET, set when the script loads; it
# sends only over an open connection, and none is opened).
def started(count): return {k: v for k, v in count.items() if v and not (k == 'interval' and v == 1)}
JSONKEYS = ('saltmarket.games', 'near.gids', 'near.hosts')
def changed(a, b):
    "the keys whose values differ (the saved games and nearby marks compared as JSON)"
    val = lambda o, k: json.loads(o[k]) if k in JSONKEYS and o.get(k) is not None else o.get(k)
    return sorted(k for k in set(a) | set(b) if val(a, k) != val(b, k))

def t_appdelete(browser):
    ctx = new_ctx(browser); ctx.add_init_script(APP_STUB); ctx.add_init_script("window.__appPlayer = {name: 'Rosalind'};"); ph = Phone(ctx, 'app')
    J = ph.ev
    def sent(op=None): return [m for m in J('() => window.__sent') if op is None or (m[1] or {}).get('op') == op]
    def tap(act, **data):     # a button the page draws (the nearby list comes from the app, so it's put here by hand)
        J('([a, d]) => { const b = document.createElement("button"); b.dataset.act = a; Object.assign(b.dataset, d); document.getElementById("app").appendChild(b); b.click(); b.remove(); }', [act, data])
    def home(): bar(ph); tap('home'); ph.page.wait_for_function('() => window.__SM.ui.home && !window.__SM.G')
    def saved(): return json.loads(J("() => localStorage.getItem('saltmarket.games')") or '{}')
    def marks(): return J("() => [JSON.parse(localStorage.getItem('near.gids') || '[]'), JSON.parse(localStorage.getItem('near.hosts') || '[]')]")
    def delete(gid):          # __deleteSaved, and the lists it posted during the call
        return J('id => { const n = window.__sent.length, r = window.__deleteSaved(id); return [r, window.__sent.slice(n).filter(m => m[1].op === "ongoing").map(m => m[1])]; }', gid)
    def listed(m): return [e['id'] for e in m['list']]
    ph.page.goto(URL); ph.page.fill('#myname', 'Ana')
    ids = {}
    for k in ('local', 'kept', 'asked', 'appdel'):
        ph.click('[data-act=local]'); dismiss_primer(ph); ids[k] = J('() => window.__SM.G.gid'); home()
    ph.click('[data-act=hostnet]'); dismiss_primer(ph); ids['online'] = J('() => window.__SM.G.gid')
    ph.page.wait_for_function('() => window.__SM.NET.status === "online"', timeout=10000); home()
    for k in ('nearhost', 'nearhost2'):
        ph.click('[data-act=hostnear]'); dismiss_primer(ph); ids[k] = J('() => window.__SM.G.gid'); home()
    ids['nearjoin'] = 'qz9k2'; tap('nearjoin', g='qz9k2'); joined_at = time.time(); home()
    ids['nearjoin2'] = 'qz9k3'; tap('nearjoin', g='qz9k3'); home()
    J('() => { window.__SM.ui.asTable = true; }'); ids['table'] = 'tb7x3'; tap('nearjoin', g='tb7x3'); home()
    time.sleep(0.4)
    L = sent('ongoing'); last = L[-1][1] if L else {'list': []}
    check('app: the list is posted, every time with canDelete', L and all(m[1].get('canDelete') is True for m in L), [m[1].get('canDelete') for m in L])
    modes = {e['id']: e['mode'] for e in last['list']}
    check('app: every kind of game is listed', all(ids[k] in modes for k in ids) and modes[ids['local']] == 'One device' and modes[ids['online']] == 'Online'
          and modes[ids['nearhost']] == modes[ids['nearjoin']] == 'Nearby' and modes[ids['table']] == 'Table', modes)
    check('app: the nearby games are marked', all(ids[k] in marks()[0] for k in ('nearhost', 'nearhost2', 'nearjoin', 'nearjoin2', 'table')) and ids['nearhost'] in marks()[1], marks())
    topics = {m[1].get('topic') for m in sent('alerts')}
    # unknown ids
    for bad in ('zzzzz', '', 'toString', '__proto__'):
        r, posts = delete(bad); check('app: __deleteSaved(%r) is false and changes nothing' % bad, r is False and not posts and len(saved()) == len(ids), (r, posts))
    # a one-device game, from the home screen
    n1 = len(sent('ongoing')); r, posts = delete(ids['local'])
    check('app: __deleteSaved deletes a one-device game', r is True and ids['local'] not in saved() and ids['local'] not in J('() => window.__SM.games'), r)
    check('app: and posts the new list at once, with canDelete', len(posts) == 1 and posts[0].get('canDelete') is True and ids['local'] not in listed(posts[0]) and ids['kept'] in listed(posts[0]), posts)
    time.sleep(0.5); check('app: only once', len(sent('ongoing')) == n1 + 1, len(sent('ongoing')) - n1)
    check('app: the home screen no longer shows it', ph.page.locator('[data-act=gopen][data-g="%s"]' % ids['local']).count() == 0 and ph.page.locator('[data-act=gopen][data-g="%s"]' % ids['kept']).count() == 1)
    # its own question is open on the home screen when the app deletes it
    ph.click('[data-act=gdel][data-g="%s"]' % ids['asked'])
    r, posts = delete(ids['asked'])
    check('app: a "Delete this game?" for that game closes', r is True and not J('() => window.__SM.ui.sheet') and ph.page.locator('[data-act=confirmok]').count() == 0, J('() => window.__SM.ui.sheet'))
    # the open online game: home first, the relay connection closed
    J('id => window.__openSaved(id)', ids['online']); dismiss_primer(ph)
    ph.page.wait_for_function('() => window.__SM.NET.status === "online"', timeout=10000)
    r, posts = delete(ids['online'])
    check('app: deleting the open online game goes home', r is True and J('() => window.__SM.ui.home && !window.__SM.G && !window.__SM.S') and ph.page.locator('h1').inner_text().strip() == 'Saltmarket')
    check('app: and leaves the relay', J('() => window.__SM.NET.status') == 'off' and not J('() => window.__SM.NET.gid'), J('() => window.__SM.NET.status'))
    check('app: the online game is gone from storage and the list', ids['online'] not in saved() and posts and ids['online'] not in listed(posts[-1]), posts)
    # the open nearby game this device hosts
    J('id => window.__openSaved(id)', ids['nearhost']); dismiss_primer(ph); n0 = len(sent())
    r, posts = delete(ids['nearhost'])
    after = [m[1] for m in sent()[n0:] if m[0] == 'nearby']
    check('app: deleting the open nearby game goes home', r is True and J('() => window.__SM.ui.home && !window.__SM.G'))
    check('app: its nearby log is closed, as the host', any(m.get('op') == 'close' and m.get('gid') == ids['nearhost'] and m.get('host') is True for m in after), after)
    check('app: and its nearby marks are gone at once', ids['nearhost'] not in marks()[0] and ids['nearhost'] not in marks()[1], marks())
    # a joined nearby game, open while it is still reading the game from the devices nearby
    J('id => window.__openSaved(id)', ids['nearjoin']); n_join = len(sent())
    r, posts = delete(ids['nearjoin'])
    check('app: a joined nearby game, open, is deleted and the page goes home', r is True and ids['nearjoin'] not in saved() and ids['nearjoin'] not in marks()[0] and J('() => window.__SM.ui.home'), marks())
    # a joined nearby game and the table, from the home screen
    for k in ('nearjoin2', 'table'):
        r, posts = delete(ids[k])
        check('app: __deleteSaved deletes a %s game' % k, r is True and ids[k] not in saved() and ids[k] not in marks()[0] and posts and ids[k] not in listed(posts[-1]))
    check('app: the other devices are never told (no "left")', not [m for m in sent() if m[0] == 'nearby' and m[1].get('op') == 'left'])
    check('app: the alert topic is the device\'s, and stays', len({m[1].get('topic') for m in sent('alerts')}) == len(topics) == 1, topics)
    # the game's own ✕ still deletes after its question, and the app hears it
    ph.click('[data-act=local]'); dismiss_primer(ph); own = J('() => window.__SM.G.gid'); home()
    ph.click('[data-act=gdel][data-g="%s"]' % own); ph.click('[data-act=confirmok]'); time.sleep(0.5)
    check('app: the ✕ in Your games still deletes', own not in saved() and own not in listed(sent('ongoing')[-1][1]))
    # the joined game's look-up had been running when it was deleted: once it would have ended, nothing went out for it
    time.sleep(max(0, joined_at + 16.5 - time.time()))
    stray = [m for m in sent()[n_join:] if m[0] == 'nearby' and m[1].get('gid') == ids['nearjoin'] and m[1].get('op') not in ('close',)]
    check('app: nothing is sent for the deleted joined game afterwards', not stray and not any(ids['nearjoin'] in t for t in RELAY.msgs), stray)
    no_errors('app', ph)

    # ?applist=1 and ?appdelete=<code>: a fresh page, as the app's hidden view loads it
    errs = []; ph.page.on('pageerror', lambda e: errs.append(str(e))); n_err = len(ph.errors)
    missing = []; ph.page.on('response', lambda r: r.status == 404 and missing.append(r.url))
    ph.page.goto(URL + 'icon-192.png'); before = J(STORE)          # a page of the game's origin that runs nothing
    ph.page.goto(URL + '?applist=1'); time.sleep(1.5); lst = J(STORE); posts = sent(); count = J('() => window.__count')
    check('applist: the app\'s name is not applied there', json.loads(before.get('saltmarket.name') or '""') == 'Ana', before.get('saltmarket.name'))
    check('applist: writes nothing', lst == before, [k for k in set(lst) | set(before) if lst.get(k) != before.get(k)])
    check('applist: posts the list once, with canDelete', len(posts) == 1 and posts[0][1].get('op') == 'ongoing' and posts[0][1].get('canDelete') is True, posts)
    check('applist: starts nothing', not started(count) and not J('() => window.__SM') and not J('() => document.getElementById("app").innerHTML.trim()'), count)
    for target in (ids['nearhost2'], ids['appdel'], 'zzzzz'):
        ph.page.goto(URL + '?appdelete=' + target); time.sleep(1.5); now = J(STORE); posts = sent(); count = J('() => window.__count')
        want = dict(before); g = json.loads(want['saltmarket.games']); g.pop(target, None); want['saltmarket.games'] = json.dumps(g, separators=(',', ':'))
        for k in ('near.gids', 'near.hosts'): want[k] = json.dumps([x for x in json.loads(before.get(k) or '[]') if x != target], separators=(',', ':'))
        if target == 'zzzzz': want = before
        diff = changed(now, want)
        check('appdelete %s: deletes that game only, writes nothing else' % target, not diff and (target == 'zzzzz' or target in json.loads(before['saltmarket.games'])), diff)
        check('appdelete %s: posts the new list once, with canDelete' % target, len(posts) == 1 and posts[0][0] == 'app' and posts[0][1].get('op') == 'ongoing'
              and posts[0][1].get('canDelete') is True and target not in listed(posts[0][1]) and ids['kept'] in listed(posts[0][1]), posts)
        check('appdelete %s: opens, draws, connects, plays and registers nothing' % target, not started(count) and not J('() => window.__SM') and not J('() => document.getElementById("app").innerHTML.trim()'), count)
        before = now
    other = [e for e in errs if not e.startswith(STOPPED)] + [e for e in ph.errors[n_err:] if not any(s in e for s in STOPPED) and '404' not in e]
    check('applist/appdelete: no other page errors', not other, other)
    check('applist/appdelete: nothing missing but the picture page\'s favicon', all(u.endswith('/favicon.ico') for u in missing), missing)
    del ph.errors[n_err:]
    # back to the normal page: the deleted games stay deleted, the others are there
    ph.page.goto(URL); ph.page.wait_for_function('() => window.__SM'); time.sleep(0.4); count = J('() => window.__count')
    check('app: a normal start does start things (the counters work)', count['interval'] > 1 and (count['sw'] > 0 or not J('() => "serviceWorker" in navigator')), count)
    check('app: after ?appdelete the game is gone from the page too', ids['nearhost2'] not in J('() => window.__SM.games') and ids['appdel'] not in J('() => window.__SM.games') and ids['kept'] in J('() => window.__SM.games'))
    no_errors('app (after)', ph)
    ctx.close()

    # the website: no app bridge, so ?appdelete is an ordinary visit and the ✕ works as before
    W = Phone(new_ctx(browser), 'web'); W.page.goto(URL); W.page.fill('#myname', 'Ana')
    W.click('[data-act=local]'); dismiss_primer(W); a = W.ev('() => window.__SM.G.gid'); bar(W); W.click('[data-act=menu]'); W.click('[data-act=home]')
    W.click('[data-act=local]'); dismiss_primer(W); b = W.ev('() => window.__SM.G.gid'); bar(W); W.click('[data-act=menu]'); W.click('[data-act=home]')
    W.page.goto(URL + '?appdelete=' + a); W.page.wait_for_function('() => window.__SM')
    check('website: ?appdelete is ignored', a in W.ev('() => window.__SM.games') and W.page.locator('[data-act=gopen][data-g="%s"]' % a).count() == 1)
    W.click('[data-act=gdel][data-g="%s"]' % b); W.click('[data-act=confirmok]')
    check('website: the ✕ deletes after its question', b not in W.ev('() => window.__SM.games') and W.page.locator('[data-act=gopen][data-g="%s"]' % b).count() == 0 and W.ev('() => window.__SM.ui.home'))
    no_errors('website', W); W.ctx.close()

def t_appname(browser):
    """Pocket Table's one name for every game (games-ios docs/LAYOUT.md 6): window.__appPlayer, the appplayer event, op 'name'."""
    ctx = new_ctx(browser); ctx.add_init_script(APP_STUB); ctx.add_init_script("window.__appPlayer = {name: ''};"); ph = Phone(ctx, 'name')
    J = ph.ev
    def names(): return [m[1]['name'] for m in J('() => window.__sent') if m[1].get('op') == 'name']
    def saved(): return json.loads(J("() => localStorage.getItem('saltmarket.name')") or '""')
    def change(sel, v):       # typed into a box, then the box is left (the other player's box may be folded away)
        J('([s, v]) => { const e = document.querySelector(s); e.value = v; e.dispatchEvent(new Event("input", {bubbles: true})); e.dispatchEvent(new Event("change", {bubbles: true})); }', [sel, v])
    def app_name(n): J('n => { window.__appPlayer = {name: n}; window.dispatchEvent(new Event("appplayer")); }', n)
    def home(): bar(ph); ph.click('[data-act=menu]'); ph.click('[data-act=home]'); ph.page.wait_for_function('() => window.__SM.ui.home')
    # the app has no name, nor has the game
    ph.page.goto(URL); ph.page.wait_for_function('() => window.__SM')
    check('name: nothing to tell at first', names() == [] and ph.page.input_value('#myname') == '', names())
    change('#myname', 'Ana'); check('name: the player names themself: the app hears it', names() == ['Ana'] and saved() == 'Ana', names())
    ph.click('[data-act=local]'); dismiss_primer(ph)
    check('name: starting a game with it tells nothing more', names() == ['Ana'] and 'Ana' in J('() => Object.values(window.__SM.G.names)'), names())
    bar(ph); ph.click('[data-act=menu]'); ph.page.fill('#rnB', 'Zed'); ph.click('[data-act=rename]')
    check('name: renaming the players of a one-device game tells nothing', names() == ['Ana'] and J('() => window.__SM.G.names.B') == 'Zed', names())
    home(); change('#name2', 'Bo'); check('name: the other player\'s box tells nothing', names() == ['Ana'], names())
    ph.page.reload(); ph.page.wait_for_function('() => window.__SM'); time.sleep(0.3)
    check('name: while the app has none, the saved name is told once at start', names() == ['Ana'], names())
    # now the app has a name: cleaned and shortened as the name box does, saved, nothing told back
    ctx.add_init_script("window.__appPlayer = {name: 'Rosalind Q!'};"); ph.page.reload(); ph.page.wait_for_function('() => window.__SM'); time.sleep(0.3)
    check('name: the app\'s name fills the name box, cleaned and shortened', ph.page.input_value('#myname') == 'Rosalind' and saved() == 'Rosalind', (ph.page.input_value('#myname'), saved()))
    check('name: and nothing is told back', names() == [], names())
    ph.click('[data-act=local]'); dismiss_primer(ph); gid = J('() => window.__SM.G.gid')
    check('name: a new game is under it', J('() => window.__SM.G.names.A') == 'Rosalind', J('() => window.__SM.G.names'))
    app_name('Mo-2 ok')
    check('name: a new app name is saved at once', saved() == 'Mo-2 ok' and names() == [], (saved(), names()))
    check('name: a game already started keeps its names', J('() => window.__SM.G.names.A') == 'Rosalind')
    home(); check('name: the home screen shows the new name', ph.page.input_value('#myname') == 'Mo-2 ok')
    app_name('Una'); check('name: a name box on screen follows it', ph.page.input_value('#myname') == 'Una' and saved() == 'Una')
    app_name(''); check('name: an empty app name changes nothing', ph.page.input_value('#myname') == 'Una' and saved() == 'Una' and names() == [])
    ph.click('[data-act=hostnear]'); dismiss_primer(ph)
    check('name: hosting nearby uses it', J('() => window.__SM.G.names[window.__SM.G.hostSeat]') == 'Una' and names() == [], (J('() => window.__SM.G.names'), names()))
    home(); change('#myname', ' Tess*#'); check('name: the player changes it in the game: the app hears it cleaned', names() == ['Tess'] and saved() == 'Tess', names())
    ph.click('[data-act=local]'); dismiss_primer(ph); check('name: told once', names() == ['Tess'], names())
    no_errors('name', ph); ctx.close()
    # the website: no app, so no name from it and nothing posted (the page would throw on a missing bridge otherwise)
    W = Phone(new_ctx(browser), 'webname'); W.page.goto(URL); W.page.fill('#myname', 'Ana'); W.click('[data-act=local]'); dismiss_primer(W)
    check('name: the website saves the typed name as before', json.loads(W.ev("() => localStorage.getItem('saltmarket.name')")) == 'Ana' and W.ev('() => window.__SM.G.names.A') == 'Ana')
    no_errors('webname', W); W.ctx.close()

def t_report(browser):
    """Report a problem (games-ios docs/LAYOUT.md 7): from home and from the menu, with a picture, kept while offline, and in the app."""
    RELAY.reports.clear()
    ph = Phone(new_ctx(browser), 'report'); J = ph.ev
    def sheet(): return ph.page.locator('#report-sheet')
    def send(text):
        ph.page.locator('#report-sheet textarea').fill(text); ph.page.locator('#report-sheet .go').click()
    def got(n, t=8):
        t0 = time.time()
        while time.time() - t0 < t and len(RELAY.reports) < n: time.sleep(0.1)
        return len(RELAY.reports) >= n
    ph.page.goto(URL); ph.page.wait_for_function('() => window.__SM')
    build = J('() => document.querySelector("meta[name=build]").content')
    ph.click('.home [data-act=report]'); check('report: the home screen opens the sheet', sheet().count() == 1 and ph.page.locator('#report-sheet h2').inner_text() == 'Report a problem')
    check('report: Send waits for words', ph.page.locator('#report-sheet .go').is_disabled())
    ph.page.locator('#report-sheet input[type=file]').set_input_files(os.path.join(ROOT, 'icon-512.png'))
    ph.page.wait_for_function('() => { const i = document.querySelector("#report-sheet").shadowRoot.querySelector(".pic img"); return i && !i.hidden; }')
    ph.shot('report-home')
    send('The home screen looks odd'); ok = got(1)
    r = RELAY.reports[0] if ok else {}
    check('report: from home it reaches the relay', ok and r.get('game') == 'saltmarket' and r.get('where') == 'web' and r.get('text') == 'The home screen looks odd', {k: r.get(k) for k in ('game', 'where', 'text')})
    check('report: with the build, the screen and the picture', r.get('build') == build and r.get('device', {}).get('w') == PHONE['width'] and (r.get('shot') or '').startswith('data:image/jpeg') and len(r['shot']) < 600000, (r.get('build'), build, len(r.get('shot') or '')))
    check('report: at home the state says so', (r.get('state') or {}).get('home') is True and (r.get('state') or {}).get('game') is None, r.get('state'))
    ph.page.wait_for_function('() => !document.querySelector("#report-sheet")', timeout=4000); check('report: the sheet closes after "Sent"', True)
    # in a game, from the menu: the menu closes first, the game goes with it
    ph.click('[data-act=local]'); dismiss_primer(ph); m0 = ph.moves(); a = choose(ph, random.Random(3)); ui_do(ph, a); wait_moves(ph, m0 + 1, 5)
    bar(ph); ph.click('[data-act=menu]'); ph.click('.scrim [data-act=report]')
    check('report: the menu closes, the sheet opens', sheet().count() == 1 and not J('() => window.__SM.ui.sheet'))
    ph.page.keyboard.press('Escape'); check('report: Escape closes it', sheet().count() == 0)
    J('() => { window.__SM.G.alertIds = {B: "alert-secret-1"}; window.__SM.G.nonce = "seat-secret-2"; window.__SM.G.sentA = "alert-secret-3"; }')
    bar(ph); ph.click('[data-act=menu]'); ph.click('.scrim [data-act=report]'); send('A move went wrong'); ok = got(2); r = RELAY.reports[1] if ok else {}
    g = (r.get('state') or {}).get('game') or {}
    st = json.dumps(r.get('state') or {})
    check('report: no seat or alert secrets go with it', ok and 'alert-secret-1' not in st and 'seat-secret-2' not in st and 'alert-secret-3' not in st and '"alertIds"' not in st and '"nonce"' not in st, st[:200])
    check('report: from a game, its record goes with it', ok and g.get('gid') == J('() => window.__SM.G.gid') and len(g.get('moves', [])) == ph.moves() and (r.get('state') or {}).get('home') is False, (g.get('gid'), len(g.get('moves', []))))
    # untick the game: only the words
    bar(ph); ph.click('[data-act=menu]'); ph.click('.scrim [data-act=report]'); ph.page.locator('#report-sheet input.st').uncheck(); send('No game please'); ok = got(3)
    check('report: unticked, no game goes', ok and RELAY.reports[2].get('state') is None and RELAY.reports[2].get('text') == 'No game please')
    no_errors('report', ph)
    # an error on the page is in the next report
    J('() => setTimeout(() => { throw new Error("boom in a test"); })'); time.sleep(0.3)
    bar(ph); ph.click('[data-act=menu]'); ph.click('.scrim [data-act=report]'); send('After an error'); ok = got(4)
    check('report: recent errors go with it', ok and any('boom in a test' in e for e in RELAY.reports[3].get('errors', [])), RELAY.reports[3].get('errors') if ok else None)
    # keys typed into the sheet never reach the game
    before = J('() => [window.__SM.G.moves.length, JSON.stringify(window.__SM.ui.sel), window.__SM.ui.sheet]')
    bar(ph); ph.click('[data-act=menu]'); ph.click('.scrim [data-act=report]'); ph.page.locator('#report-sheet textarea').click()
    for k in ['t', 'a', 'k', 'e', 'Space', 'Enter', '1', 'Backspace', 'ArrowLeft', 'u']: ph.page.keyboard.press(k)
    typed = ph.page.locator('#report-sheet textarea').input_value()
    check('report: typing in the sheet stays in the sheet', typed == 'take u\n', repr(typed))
    ph.page.keyboard.press('Escape')
    check('report: and the game is as it was', J('() => [window.__SM.G.moves.length, JSON.stringify(window.__SM.ui.sel), window.__SM.ui.sheet]') == before, before)
    # an older relay (no /report yet) refuses it: kept, never "Sent"; one that says it isn't a report: refused, dropped
    RELAY.report_status = 404
    bar(ph); ph.click('[data-act=menu]'); ph.click('.scrim [data-act=report]'); send('An old relay')
    ph.page.wait_for_function('() => /Kept on this device/.test(document.querySelector("#report-sheet").shadowRoot.querySelector(".say").textContent)', timeout=8000)
    check('report: a relay without /report: kept, not "Sent"', len(json.loads(J("() => localStorage.getItem('report.queue.v1')") or '[]')) == 1)
    ph.page.wait_for_function('() => !document.querySelector("#report-sheet")', timeout=5000)
    RELAY.report_status = 400
    bar(ph); ph.click('[data-act=menu]'); ph.click('.scrim [data-act=report]'); send('Not a report')
    ph.page.wait_for_function('() => /refused/.test(document.querySelector("#report-sheet").shadowRoot.querySelector(".say").textContent)', timeout=8000)
    check('report: refused as not a report: dropped, says so', J("() => localStorage.getItem('report.queue.v1')") is None)
    RELAY.report_status = 0
    ph.page.wait_for_function('() => !document.querySelector("#report-sheet")', timeout=5000)
    # no internet: kept on the device, sent on the next load once it's back
    RELAY.go_down()
    bar(ph); ph.click('[data-act=menu]'); ph.click('.scrim [data-act=report]'); send('Sent while offline')
    ph.page.wait_for_function('() => /Kept on this device/.test(document.querySelector("#report-sheet").shadowRoot.querySelector(".say").textContent)', timeout=8000)
    check('report: offline, it is kept', len(RELAY.reports) == 4 and len(json.loads(J("() => localStorage.getItem('report.queue.v1')") or '[]')) == 1)
    RELAY.come_up(); ph.page.reload(); ph.page.wait_for_function('() => window.__SM'); ok = got(5, 12)
    check('report: back online, it goes by itself', ok and RELAY.reports[4].get('text') == 'Sent while offline' and J("() => localStorage.getItem('report.queue.v1')") is None)
    ph.ctx.close()
    # in the app: the app takes the picture and sends it (op snap, then op report)
    ctx = new_ctx(browser); ctx.add_init_script(APP_STUB); A = Phone(ctx, 'appreport')
    A.page.goto(URL); A.page.wait_for_function('() => window.__SM'); A.click('.home [data-act=report]')
    A.page.wait_for_function('() => window.__sent.some(m => m[1].op === "snap")', timeout=3000)
    A.ev('() => window.__reportSnapped("data:image/jpeg;base64,/9j/4AAQ")')
    A.page.wait_for_selector('#report-sheet input.sh', timeout=3000)
    check('report: in the app there is no file box, a picture box instead', A.page.locator('#report-sheet input[type=file]').count() == 0)
    A.page.locator('#report-sheet textarea').fill('From the app'); A.page.locator('#report-sheet .go').click()
    A.page.wait_for_function('() => window.__sent.some(m => m[1].op === "report")', timeout=3000)
    m = [x[1] for x in A.ev('() => window.__sent') if x[1].get('op') == 'report'][0]
    check('report: the app is handed it, picture asked for', m['report']['game'] == 'saltmarket' and m['report']['text'] == 'From the app' and m['shot'] is True and m['report']['where'] == 'app', m)
    check('report: nothing went to the relay from the page', len(RELAY.reports) == 5)
    A.ev('() => window.__reportDone({sent: true})'); A.page.wait_for_function('() => /Sent/.test(document.querySelector("#report-sheet").shadowRoot.querySelector(".say").textContent)', timeout=3000)
    check('report: the app says sent: the sheet says so', True)
    no_errors('appreport', A); ctx.close()

TESTS = [('report', lambda pw, b: t_report(b)), ('onephone', lambda pw, b: t_onephone_full(b)), ('online', lambda pw, b: t_online(b)), ('upgrade', lambda pw, b: t_upgrade(b)),
         ('alerts', lambda pw, b: t_alerts(b)), ('relay', lambda pw, b: t_relay(b)), ('seat', lambda pw, b: t_seat(b)), ('reopen', lambda pw, b: t_reopen(pw)), ('offline', lambda pw, b: t_offline(b)), ('appdelete', lambda pw, b: t_appdelete(b)), ('appname', lambda pw, b: t_appname(b)),
         ('sound', lambda pw, b: t_sound(pw) or t_sound(pw, 'GGWAVE_PROTOCOL_AUDIBLE_FAST'))]
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel='chrome', headless=True)
    for name, fn in TESTS:
        if ONLY and name not in ONLY.split(','): continue
        print('==', name)
        try: fn(pw, browser)
        except Exception as e:
            import traceback; traceback.print_exc(); check(name + ': ran without exceptions', False, str(e)[:400])
    browser.close()
fails = [r for r in results if not r[1]]
print('\n%d checks, %d failed' % (len(results), len(fails)))
for f in fails: print('  FAIL', f[0], f[2] if f[2] else '')
sys.exit(1 if fails else 0)
