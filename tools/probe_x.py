"""One-off: what do NCCPL / SBP / PBS pages return from GitHub's runners (public data only)."""
import re, sys, requests
s = requests.Session()
s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
                  "Accept-Language": "en-US,en;q=0.9"})
URLS = sys.argv[1].split(",") if len(sys.argv) > 1 and sys.argv[1] else []
for u in URLS:
    try:
        r = s.get(u, timeout=40)
        t = r.text
        print("=" * 100, "\n", u, r.status_code, r.headers.get("content-type"), len(r.content))
        if "html" in (r.headers.get("content-type") or ""):
            for m in re.findall(r'<form[^>]*>', t)[:5]: print("FORM", m[:300])
            for m in re.findall(r'<(?:input|select)[^>]*name="([^"]+)"[^>]*>', t)[:30]: print("FIELD", m)
            for m in set(re.findall(r'(?:href|src|action|data-url|wire:[a-z.]+)="([^"]*(?:api|fipi|lipi|ajax|json|csv|xls|download|export|livewire)[^"]*)"', t, re.I)): print("LINK", m[:200])
            for m in list(set(re.findall(r'(https?://[^"\'\s]*(?:api|ajax)[^"\'\s]*)', t)))[:20]: print("URL", m[:200])
            for m in re.findall(r'csrf[^>]{0,120}', t)[:3]: print("CSRF", m[:160])
            txt = re.sub(r"<script.*?</script>|<style.*?</style>", " ", t, flags=re.S)
            txt = re.sub(r"<[^>]+>", " ", txt); txt = re.sub(r"\s+", " ", txt)
            i = txt.find("CLIENT TYPE"); print("TEXT", txt[max(0,i-200):i+1500] if i >= 0 else txt[:1500])
            for m in re.findall(r'<script[^>]*src="([^"]+)"', t)[:15]: print("SCRIPT", m)
        else:
            if "xml" in (r.headers.get("content-type") or ""):
                obs = re.findall(r'<Obs [^>]*/>', t); print("OBS", len(obs)); print("\n".join(obs[:3])); print("\n".join(obs[-6:]))
                for m in set(re.findall(r'<Series ([^>]*)>', t)): print("SERIES", m[:300])
            print(t[:600] if "text" in (r.headers.get("content-type") or "") or "json" in (r.headers.get("content-type") or "") else r.content[:200])
    except Exception as e:
        print("=" * 100, "\n", u, "ERROR", e)
