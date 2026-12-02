#!/usr/bin/env python3
"""Run the engine tests: pull the ENGINE and PROTO sections out of the single source file and run them with macOS jsc."""
import os, re, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = open(os.path.join(ROOT, 'src', 'saltmarket.src.html'), encoding='utf-8').read()
def section(n):
    m = re.search(r'/\*@@%s-BEGIN@@\*/(.*?)/\*@@%s-END@@\*/' % (n, n), src, re.S)
    assert m, n
    return m.group(1)
prelude = "var self = this; var crypto = {getRandomValues: function(a){ for (var i=0;i<a.length;i++) a[i]=Math.floor(Math.random()*256); return a; }};\n"
code = prelude + section('ENGINE') + section('PROTO') + open(os.path.join(ROOT, 'tests', 'engine_test.js')).read()
with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False) as f:
    f.write(code)
jsc = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc'
r = subprocess.run([jsc, f.name], capture_output=True, text=True)
print(r.stdout[-6000:], r.stderr[-3000:])
sys.exit(0 if 'ENGINE TESTS PASSED' in r.stdout else 1)
