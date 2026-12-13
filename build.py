#!/usr/bin/env python3
"""Build the standalone site from the single source file.
Writes the site next to this script (GitHub Pages serves the repo root): index.html, sw.js, manifest.webmanifest, icons, README.md.
The cache name in sw.js changes on every build so phones pick up new versions. Icons need Pillow."""
import hashlib, json, os, time
from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, 'src', 'saltmarket.src.html')
OUT = ROOT

src = open(SRC, encoding='utf-8').read()
for name in ('ENGINE', 'PROTO', 'NET', 'UI'):
    assert f'/*@@{name}-BEGIN@@*/' in src and f'/*@@{name}-END@@*/' in src, f'missing {name} markers'
digest = hashlib.sha256(src.encode()).hexdigest()[:8]
version = os.environ.get('SM_VERSION') or time.strftime('%Y%m%d-%H%M') + '-' + digest
html = src.replace('@@VERSION@@', version)
open(os.path.join(OUT, 'index.html'), 'w', encoding='utf-8').write(html)

LIB = 'https://cdn.jsdelivr.net/npm/ggwave@0.4.0/ggwave.js'
sw = f"""// Saltmarket service worker. Pages: network first (so updates arrive), everything else: cache first.
const CACHE = 'saltmarket-{version}';
const LIB = '{LIB}';
const CORE = ['./', 'index.html', 'manifest.webmanifest', 'icon-192.png', 'icon-512.png', 'apple-touch-icon.png'];
self.addEventListener('install', e => {{
  e.waitUntil(caches.open(CACHE).then(async c => {{
    await c.addAll(CORE);
    try {{ const r = await fetch(LIB, {{mode: 'cors'}}); if (r.ok) await c.put(LIB, r); }} catch (_) {{}}
  }}).then(() => self.skipWaiting()));
}});
self.addEventListener('activate', e => {{
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
}});
self.addEventListener('fetch', e => {{
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.hostname.endsWith('ntfy.sh') || url.hostname.startsWith('game-relay.')) return;   // live relay and alerts: never cache
  if (req.mode === 'navigate') {{
    e.respondWith(fetch(req).then(r => {{ if (r.ok) {{ const copy = r.clone(); caches.open(CACHE).then(c => c.put('index.html', copy)); }} return r; }})
      .catch(() => caches.match('index.html', {{ignoreSearch: true}})));
    return;
  }}
  e.respondWith(caches.open(CACHE).then(async c => {{
    const hit = await c.match(req, {{ignoreSearch: url.origin === location.origin}});
    if (hit) return hit;
    try {{ const r = await fetch(req); if (r.ok || r.type === 'opaque') c.put(req, r.clone()); return r; }}
    catch (_) {{ return url.origin === location.origin ? c.match('index.html') : Response.error(); }}
  }}));
}});
"""
open(os.path.join(OUT, 'sw.js'), 'w').write(sw)

manifest = {
    "name": "Saltmarket", "short_name": "Saltmarket",
    "description": "A two-player trading duel on a moonlit harbor. Take, swap and sell goods before the prices fall. One phone, two phones online, or by sound.",
    "start_url": "./", "scope": "./", "display": "standalone", "orientation": "portrait",
    "background_color": "#08141f", "theme_color": "#08141f",
    "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png"},
              {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]}
open(os.path.join(OUT, 'manifest.webmanifest'), 'w').write(json.dumps(manifest, indent=2) + '\n')

# Original icon: a small sailing skiff under a full moon on a night sea, with a lantern-gold glow.
def icon(size):
    S = 1024
    im = Image.new('RGB', (S, S), (8, 20, 31))
    d = ImageDraw.Draw(im)
    for y in range(S):
        t = y / S
        d.line([(0, y), (S, y)], fill=(int(10 + 18 * t), int(29 + 39 * t), int(46 + 50 * t)))
    from PIL import ImageChops
    glow = Image.new('RGB', (S, S), (0, 0, 0)); g = ImageDraw.Draw(glow)
    g.ellipse([S*0.44, S*0.10, S*0.86, S*0.52], fill=(255, 214, 130))
    glow = glow.filter(ImageFilter.GaussianBlur(70))
    im = ImageChops.add(im, ImageChops.multiply(glow, Image.new('RGB', (S, S), (120, 100, 70))))
    d = ImageDraw.Draw(im)
    d.ellipse([S*0.53, S*0.17, S*0.77, S*0.41], fill=(255, 244, 207))
    d.ellipse([S*0.60, S*0.23, S*0.64, S*0.27], fill=(239, 224, 180)); d.ellipse([S*0.68, S*0.31, S*0.71, S*0.34], fill=(239, 224, 180))
    # sea
    d.rectangle([0, S*0.68, S, S], fill=(10, 34, 50))
    for k in range(6):
        y = S * (0.71 + k * 0.045); w = S * (0.30 - k * 0.035)
        d.rounded_rectangle([S*0.65 - w/2, y, S*0.65 + w/2, y + 10], radius=5, fill=(255, 231, 168) if k < 3 else (196, 178, 132))
    # skiff
    hull = [(S*0.14, S*0.62), (S*0.70, S*0.62), (S*0.61, S*0.74), (S*0.23, S*0.74)]
    d.polygon(hull, fill=(138, 90, 43), outline=(58, 36, 16))
    d.line([(S*0.18, S*0.665), (S*0.66, S*0.665)], fill=(200, 147, 90), width=10)
    d.line([(S*0.41, S*0.18), (S*0.41, S*0.62)], fill=(58, 36, 16), width=16)
    d.polygon([(S*0.43, S*0.20), (S*0.66, S*0.58), (S*0.43, S*0.58)], fill=(244, 233, 210), outline=(90, 69, 40))
    d.polygon([(S*0.39, S*0.26), (S*0.21, S*0.58), (S*0.39, S*0.58)], fill=(226, 210, 176), outline=(90, 69, 40))
    d.polygon([(S*0.41, S*0.18), (S*0.51, S*0.205), (S*0.41, S*0.23)], fill=(239, 82, 102))
    # lantern on the stern
    lg = Image.new('RGB', (S, S), (0, 0, 0)); ld = ImageDraw.Draw(lg)
    ld.ellipse([S*0.60, S*0.47, S*0.76, S*0.63], fill=(255, 190, 90)); lg = lg.filter(ImageFilter.GaussianBlur(26))
    im = ImageChops.add(im, lg); d = ImageDraw.Draw(im)
    d.line([(S*0.68, S*0.50), (S*0.68, S*0.62)], fill=(58, 36, 16), width=8)
    d.rounded_rectangle([S*0.655, S*0.52, S*0.705, S*0.585], radius=8, fill=(255, 215, 127), outline=(59, 42, 18), width=6)
    for k in range(3):
        y = S * (0.80 + k * 0.06)
        pts = [(x, y + 10 * __import__('math').sin(x / S * 18 + k)) for x in range(0, S + 1, 16)]
        d.line(pts, fill=(95, 212, 220), width=6)
    return im.resize((size, size), Image.LANCZOS)
for name, size in (('icon-512.png', 512), ('icon-192.png', 192), ('apple-touch-icon.png', 180)):
    icon(size).save(os.path.join(OUT, name), optimize=True)

readme = f"""# Saltmarket

A two-player trading duel for phones. Two rival traders share one moonlit quay. On each turn you take a good,
take every skiff, swap goods, or sell one kind for coins. Prices fall with every sale, big sales earn hidden
chests, and the trader with the most skiffs earns a fleet bonus. Win a round by ending it richer; two rounds win the match.

**Play:** https://jeremyeic.github.io/saltmarket/

Saltmarket uses the familiar set-collection trading mechanics of the genre, with original names, text, art and theme.

## Ways to play
- **One phone:** pass and play, with a pass-the-phone screen that hides each hand.
- **Two phones online:** one phone taps *Host online* and shares the 5-character code; the other taps *Join online*.
  Moves travel through the game relay, a small Cloudflare Worker (`relay/` in the Games folder). No accounts.
- **Two phones by sound:** *Host by sound* / *Join by sound*. Moves are sent as short chirps from speaker to
  microphone using [ggwave](https://github.com/ggerganov/ggwave). No internet needed. Ultrasonic by default (near-silent);
  audible modes if ultrasonic misses. When sound is on, a small ↻ button in the top bar re-chirps the last move.
- **Game check:** the Connection menu shows a 4-letter code for the current game state. Both phones should match.
- **Turn alerts:** turn on in Connection (or Options on the home screen), subscribe to the shown topic in the free
  [ntfy app](https://ntfy.sh), and the other phone pushes a notification when it passes the turn to you (not when you
  already have the game open in front of you). Tapping it reopens that game in the browser and catches up on every move.
- Switch modes anytime from the menu: internet or sound on/off, one phone (the other watches live) and back, or
  upgrade a pass-and-play game to two phones.

## How sync works
Both phones build the same game from a seed derived from the game code, then replay the same short move codes.
Each move message (at most 16 characters) carries the game code, the move number and a checksum of the
resulting state, so a phone that falls out of step shows a warning and can ask for a resend. A phone that opens
an online game asks the other for any moves it missed.

The relay (https://game-relay.jeremyeichhorn.workers.dev) keeps a game's moves for 30 days after its last one, with no
daily limit. Turn alerts still go through ntfy.sh, which allows about 250 a day per network. If the phones ever
disagree, tap *Resend everything* in the Connection menu.

## Development
Everything lives in one file, `src/saltmarket.src.html`, split into marked sections
(`/*@@ENGINE-BEGIN@@*/` ... `/*@@UI-END@@*/`). `python3 build.py` (needs Pillow) writes the site files next to it.
Tests: `python3 tests/run_engine.py` (rules engine, macOS jsc) and `tests/e2e.py` (Playwright, two simulated phones).

Build: {version}
"""
open(os.path.join(OUT, 'README.md'), 'w').write(readme)
print('built', version, {f: os.path.getsize(os.path.join(OUT, f)) for f in sorted(os.listdir(OUT)) if os.path.isfile(os.path.join(OUT, f))})
