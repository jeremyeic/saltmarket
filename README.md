# Saltmarket

A two-player trading duel for phones. Two rival traders share one moonlit quay. On each turn you take a good,
take every skiff, swap goods, or sell one kind for coins. Prices fall with every sale, big sales earn hidden
chests, and the trader with the most skiffs earns a fleet bonus. Win a round by ending it richer; two rounds win the match.

**Play:** https://jeremyeic.github.io/saltmarket/

Saltmarket uses the familiar set-collection trading mechanics of the genre, with original names, text, art and theme.

## Ways to play
- **One phone:** pass and play, with a pass-the-phone screen that hides each hand.
- **Two phones online:** one phone taps *Host online* and shares the 5-character code; the other taps *Join online*.
  Moves travel through the public [ntfy.sh](https://ntfy.sh) relay. No accounts.
- **Two phones by sound:** *Host by sound* / *Join by sound*. Moves are sent as short chirps from speaker to
  microphone using [ggwave](https://github.com/ggerganov/ggwave). No internet needed. Ultrasonic by default (near-silent);
  audible modes if ultrasonic misses. When sound is on, a small ↻ button in the top bar re-chirps the last move.
- **Game check:** the Connection menu shows a 4-letter code for the current game state. Both phones should match.
- **Turn alerts:** turn on in Connection (or Options on the home screen), subscribe to the shown topic in the free
  [ntfy app](https://ntfy.sh), and the other phone pushes a notification when it passes the turn to you. Tapping it
  reopens that game in the browser and catches up on every move.
- Switch modes anytime from the menu: internet or sound on/off, one phone (the other watches live) and back, or
  upgrade a pass-and-play game to two phones.

## How sync works
Both phones build the same game from a seed derived from the game code, then replay the same short move codes.
Each move message (at most 16 characters) carries the game code, the move number and a checksum of the
resulting state, so a phone that falls out of step shows a warning and can ask for a resend. A phone that opens
an online game asks the other for any moves it missed.

The relay keeps messages for about 12 hours and allows roughly 250 messages per day per phone. After a long
break, tap *Resend everything* in the Connection menu.

## Development
Everything lives in one file, `src/saltmarket.src.html`, split into marked sections
(`/*@@ENGINE-BEGIN@@*/` ... `/*@@UI-END@@*/`). `python3 build.py` (needs Pillow) writes the site files next to it.
Tests: `python3 tests/run_engine.py` (rules engine, macOS jsc) and `tests/e2e.py` (Playwright, two simulated phones).

Build: 20261202-0048-817dfcd6
