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

TESTS = [('onephone', lambda pw, b: t_onephone_full(b)), ('online', lambda pw, b: t_online(b)), ('upgrade', lambda pw, b: t_upgrade(b)),
         ('alerts', lambda pw, b: t_alerts(b)), ('relay', lambda pw, b: t_relay(b)), ('seat', lambda pw, b: t_seat(b)), ('reopen', lambda pw, b: t_reopen(pw)), ('offline', lambda pw, b: t_offline(b)),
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
