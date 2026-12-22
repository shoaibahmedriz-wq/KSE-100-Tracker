import re, sys, json, requests
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (KSE-100 tracker)"})
for u in sys.argv[1].split(","):
    r = s.get(u, timeout=40); t = r.text
    print("=" * 80, "\n", u, r.status_code, len(t))
    print("NEXT_DATA" if "__NEXT_DATA__" in t else "no NEXT_DATA", "| RSC pushes:", t.count("self.__next_f.push"))
    txt = re.sub(r"<script.*?</script>|<style.*?</style>", " ", t, flags=re.S); txt = re.sub(r"<[^>]+>", " ", txt); txt = re.sub(r"\s+", " ", txt)
    for key in ["Daily", "by day", "Date", "Foreign corporates", "Overseas Pakistanis", "Mutual funds", "Net"]:
        i = txt.find(key)
        if i >= 0: print("--", key, ":", txt[i:i+700]); 
    # json-ish arrays with dates in the RSC payload
    for m in re.findall(r'\{[^{}]{0,300}"date"\s*:\s*"20\d\d-\d\d-\d\d"[^{}]{0,400}\}', t.replace('\\"', '"'))[:6]: print("JSON", m[:600])
    print("tables", t.count("<table"), "rows", t.count("<tr"))
if len(sys.argv) > 2:
    sys.path.insert(0, "scraper"); import macro, pathlib
    print("MACRO", macro.update(pathlib.Path("/tmp/macro.json")))
    d = json.load(open("/tmp/macro.json")); c = d.get("cpi", {}); f = d.get("reserves", {})
    print("CPI last", sorted(c.items())[-14:]); print("RES", sorted(f.items())[:3], sorted(f.items())[-8:])
