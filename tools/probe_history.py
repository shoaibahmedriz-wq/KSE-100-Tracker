"""One-off: the public 'Historical' page - its form, and whether it serves KSE-100 index history."""
import sys, re
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
t = h.get(k.BASE + "/historical")
i = t.find("<form"); print(t[i:i+2500] if i >= 0 else "NO FORM")
for m in re.findall(r"<script[^>]*src=\"([^\"]+)\"", t): print("SCRIPT", m)
opts = re.findall(r'<option[^>]*value="([^"]*)"', t); print("OPTIONS", len(opts), opts[:40], [o for o in opts if "KSE" in o or "100" in o][:10])
