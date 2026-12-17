import os, re, json, time, shutil, subprocess, requests
from playwright.sync_api import sync_playwright

URL = os.environ["CHART_URL"].strip()
NTFY = os.environ.get("NTFY_TOPIC", "").strip()
POLL = int(os.environ.get("POLL", "30"))
CODE = re.compile(r"^D\d{2,3}$")
NEED = 12
PREF = ("revenue", "value", "y", "amount", "sales")


def clean(s):
    s = re.sub(r"\?\S*", "?...", str(s))
    return re.sub(r"[\w.+-]+(@|%40)[\w.-]+", "EMAIL", s)


def notify(msg):
    if NTFY:
        try:
            requests.post("https://ntfy.sh/" + NTFY, data=msg.encode(), timeout=10)
        except Exception:
            pass


def tonum(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(round(v))
    if isinstance(v, str):
        try:
            return int(round(float(re.sub(r"[^\d.\-]", "", v))))
        except ValueError:
            return None
    return None


def isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def walk(o):
    """Search parsed JSON for date-code values and an assignment id."""
    vals, aid = None, None
    stack = [o]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if aid is None:
                for k in ("assignment", "assignment_id", "assignmentId", "id"):
                    v = x.get(k)
                    if isinstance(v, str) and v and not CODE.match(v):
                        aid = v
                        break
            if not vals:
                good = {k: tonum(v) for k, v in x.items() if CODE.match(k)}
                good = {k: v for k, v in good.items() if v is not None}
                if len(good) >= NEED:
                    vals = good
            lists = {k: v for k, v in x.items() if isinstance(v, list) and len(v) >= NEED}
            labs = [k for k, v in lists.items() if all(isinstance(i, str) and CODE.match(i) for i in v)]
            if labs and not vals:
                L = lists[labs[0]]
                for k, v in lists.items():
                    if k != labs[0] and len(v) == len(L) and all(isnum(i) for i in v):
                        vals = {a: int(round(b)) for a, b in zip(L, v)}
                        break
                if not vals and isinstance(x.get("datasets"), list):
                    for ds in x["datasets"]:
                        d = ds.get("data") if isinstance(ds, dict) else None
                        if isinstance(d, list) and len(d) == len(L) and all(isnum(i) for i in d):
                            vals = {a: int(round(b)) for a, b in zip(L, d)}
                            break
            stack.extend(x.values())
        elif isinstance(x, list):
            if len(x) >= NEED and all(isinstance(i, dict) for i in x) and not vals:
                got = {}
                for i in x:
                    lab = next((v for v in i.values() if isinstance(v, str) and CODE.match(v)), None)
                    if not lab:
                        continue
                    num = next((i[k] for k in PREF if isnum(i.get(k))), None)
                    if num is None:
                        nums = [v for v in i.values() if isnum(v)]
                        num = nums[-1] if nums else None
                    if num is not None:
                        got[lab] = int(round(num))
                if len(got) >= NEED:
                    vals = got
            stack.extend(x)
    return vals, aid


def shape(o, d=0):
    if isinstance(o, dict):
        return {k: shape(v, d + 1) for k, v in list(o.items())[:25]} if d < 5 else "{..}"
    if isinstance(o, list):
        return [len(o), shape(o[0], d + 1)] if o and d < 5 else [len(o)]
    if isinstance(o, str):
        return "str:" + clean(o[:60])
    return type(o).__name__


def find_id_text(text):
    for pat in (r"assignment(?:\s*(?:id|code|number))?\s*[:#=\-]?\s*([A-Za-z0-9][A-Za-z0-9_\-]{3,})",
                r"\bID\s*[:#=]\s*([A-Za-z0-9][A-Za-z0-9_\-]{3,})"):
        m = re.search(pat, text, re.I)
        if m:
            return m.group(1)
    return None


GRAB = """() => {
  try { if (window.Chart && Chart.instances) { const c = Object.values(Chart.instances)[0];
    if (c) return {labels:c.data.labels, values:c.data.datasets[0].data}; } } catch(e){}
  try { if (window.Highcharts) { const s = Highcharts.charts.filter(Boolean)[0].series[0];
    return {labels:s.data.map(p=>p.name||p.category||p.x), values:s.data.map(p=>p.y)}; } } catch(e){}
  try { const el = document.querySelector('.js-plotly-plot');
    if (el && el.data) return {labels:el.data[0].x, values:el.data[0].y}; } catch(e){}
  try { if (window.echarts) { const el = document.querySelector('[_echarts_instance_]');
    const o = echarts.getInstanceByDom(el).getOption();
    return {labels:o.xAxis[0].data, values:o.series[0].data}; } } catch(e){}
  return null;
}"""

TIP = """() => [...document.querySelectorAll('[class*=tooltip],[class*=Tooltip],[role=tooltip],[id*=tooltip]')]
  .map(e => e.innerText || e.textContent).join(' ')"""

SEL = ("svg circle, svg rect, svg path[class*=point], svg path[class*=dot], "
       "[class*=point], [class*=dot], [class*=bar], [data-code], [data-date], [data-value]")


def hover_scan(page):
    got = {}
    for el in page.query_selector_all(SEL)[:400]:
        try:
            el.hover(timeout=1500)
            page.wait_for_timeout(120)
            t = page.evaluate(TIP) or ""
            t += " " + (el.get_attribute("aria-label") or "")
            t += " " + (el.evaluate("e => (e.querySelector('title')||{}).textContent || ''") or "")
            m = re.search(r"\b(D\d{2,3})\b", t)
            if m:
                rest = t.replace(m.group(1), " ")
                n = re.search(r"-?\d[\d,]*(?:\.\d+)?", rest)
                if n:
                    got[m.group(1)] = int(round(float(n.group(0).replace(",", ""))))
        except Exception:
            pass
    return got


def render(url, state):
    vals, aid = None, None
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        bodies = []

        def on_resp(r):
            try:
                if "json" in (r.headers.get("content-type") or ""):
                    bodies.append(r.text())
            except Exception:
                pass

        page.on("response", on_resp)
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3000)
        text = page.inner_text("body")
        for body in bodies:
            try:
                v, a = walk(json.loads(body))
            except Exception:
                continue
            vals = vals or v
            aid = aid or a
        if not vals:
            d = page.evaluate(GRAB)
            if d and d.get("labels"):
                vals = {str(l): tonum(v if not isinstance(v, (dict, list)) else (v.get("y") if isinstance(v, dict) else v[-1])) for l, v in zip(d["labels"], d["values"])}
        if not vals or len(vals) < NEED:
            h = hover_scan(page)
            if len(h) >= NEED:
                vals = h
        if not vals or len(vals) < NEED:
            pairs = re.findall(r"\b(D\d{2,3})\b\D{0,10}?\$?\s?(-?\d[\d,]*(?:\.\d+)?)", text)
            if len(pairs) >= NEED:
                vals = {k: int(round(float(v.replace(",", "")))) for k, v in pairs}
        aid = aid or find_id_text(text)
        if not state.get("recon"):
            state["recon"] = True
            info = page.evaluate("""() => ({
              svg: document.querySelectorAll('svg').length, canvas: document.querySelectorAll('canvas').length,
              circle: document.querySelectorAll('svg circle').length, rect: document.querySelectorAll('svg rect').length,
              path: document.querySelectorAll('svg path').length,
              libs: ['Chart','Highcharts','Plotly','echarts','d3','Vega','vegaEmbed'].filter(k => window[k]),
              scripts: [...document.scripts].map(s => s.src).filter(Boolean).slice(0, 8)})""")
            print("RECON page:", clean(json.dumps(info)), flush=True)
            print("RECON title:", clean(page.title()), flush=True)
            print("RECON text:", clean(text[:500].replace("\n", " | ")), flush=True)
        b.close()
    return vals, aid


def attempt(r, state):
    ctype = r.headers.get("content-type", "")
    sig = (r.status_code, ctype, len(r.text))
    j = None
    if "json" in ctype:
        try:
            j = r.json()
        except Exception:
            pass
    if sig != state.get("sig"):
        state["sig"] = sig
        print("OPEN response:", r.status_code, ctype, len(r.text), flush=True)
        print("RECON shape:", json.dumps(shape(j))[:1500] if j is not None else clean(r.text[:400].replace("\n", " ")), flush=True)
    vals, aid = (None, None)
    if j is not None:
        vals, aid = walk(j)
    if (not vals or len(vals) < NEED) and "html" in ctype:
        v2, a2 = render(URL, state)
        vals, aid = v2 or vals, aid or a2
    if (not vals or len(vals) < NEED) and j is not None:
        urls = []

        def collect(o):
            if isinstance(o, dict):
                [collect(v) for v in o.values()]
            elif isinstance(o, list):
                [collect(v) for v in o]
            elif isinstance(o, str) and re.match(r"(https?://|/)[^\s]{3,500}$", o):
                urls.append(o)

        collect(j)
        for u in urls[:3]:
            if u.startswith("/"):
                u = re.match(r"https?://[^/]+", URL).group(0) + u
            try:
                v2, a2 = render(u, state)
            except Exception as e:
                print("render error", type(e).__name__, flush=True)
                continue
            vals, aid = v2 or vals, aid or a2
            if vals and len(vals) >= NEED:
                break
    return vals, aid


def publish(aid, vals):
    json.dump({"assignment": aid, "values": vals}, open("report.json", "w"))
    shutil.copy(__file__, "extract.txt")
    if not os.path.exists("README.md"):
        open("README.md", "w").write("Script that reads chart revenue and publishes report.json. See extract.txt.\n")
    sh = lambda *a: subprocess.run(a, check=True)
    sh("git", "add", "report.json", "README.md", "extract.txt")
    sh("git", "commit", "--allow-empty", "-m", "chart report")
    sh("git", "pull", "--rebase")
    sh("git", "push")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip()
    link = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/blob/{sha}/report.json"
    print("PERMALINK", link, flush=True)
    open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a").write(link + "\n")
    return link


state = {}
announced = False
while True:
    try:
        r = requests.get(URL, timeout=30)
        if r.status_code == 404 or (r.status_code >= 400 and "No chart" in r.text):
            print("closed", flush=True)
            time.sleep(POLL)
            continue
        if r.status_code in (401, 403):
            print("LINK REJECTED", r.status_code, flush=True)
            notify("GA6 chart link rejected (expired?)")
            time.sleep(300)
            continue
        if not announced:
            announced = True
            notify("GA6 chart is OPEN. Robot is working on it.")
        vals, aid = attempt(r, state)
        if vals and aid and len(vals) >= NEED:
            link = publish(aid, vals)
            notify("Report pushed. Submit this on GA6: " + link)
            break
        print("open but not extracted: values=%d id=%s" % (len(vals or {}), "yes" if aid else "NO"), flush=True)
    except Exception as e:
        print("error", type(e).__name__, flush=True)
    time.sleep(POLL)
