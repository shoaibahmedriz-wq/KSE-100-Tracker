"""One-off: list PSX's official download files (looking for a daily index-history file)."""
import sys, re
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
t = h.get(k.BASE + "/downloads")
for m in sorted(set(re.findall(r'(?:href|data-url|value)="([^"]+)"', t))):
    print("LINK", m)
for m in re.findall(r'<(?:h\d|label|option|div class="downloads[^"]*")[^>]*>([^<]{3,80})<', t)[:80]:
    print("TXT", m.strip())
