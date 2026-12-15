import os, re, json, time, subprocess
from playwright.sync_api import sync_playwright

URL = os.environ["CHART_URL"].strip()

GRAB = """() => {
  try { if (window.Chart && Chart.instances) {
    const c = Object.values(Chart.instances)[0];
    if (c) return {src:'chartjs', labels:c.data.labels, values:c.data.datasets[0].data};
  } } catch(e){}
  try { if (window.Highcharts && Highcharts.charts.filter(Boolean).length) {
    const s = Highcharts.charts.filter(Boolean)[0].series[0];
    return {src:'highcharts', labels:s.data.map(p=>p.name||p.category||p.x), values:s.data.map(p=>p.y)};
  } } catch(e){}
  try { const el = document.querySelector('.js-plotly-plot');
    if (el && el.data) return {src:'plotly', labels:el.data[0].x, values:el.data[0].y}; } catch(e){}
  try { if (window.echarts) { const el = document.querySelector('[_echarts_instance_]');
    const o = echarts.getInstanceByDom(el).getOption();
    return {src:'echarts', labels:o.xAxis[0].data, values:o.series[0].data}; } } catch(e){}
  return null;
}"""

def num(v):
    if isinstance(v, dict): v = v.get('value', v.get('y'))
    if isinstance(v, (list, tuple)): v = v[-1]
    if isinstance(v, (int, float)): return int(round(v))
    return int(round(float(re.sub(r'[^\d.\-]', '', str(v)))))

def find_id(texts):
    for t in texts:
        m = re.search(r'"assignment"\s*:\s*"([^"]+)"', t) or \
            re.search(r'assignment\s*(?:id)?\s*[:#=]?\s*((?=[A-Za-z0-9_-]*\d)[A-Za-z0-9][A-Za-z0-9_-]{3,})', t, re.I)
        if m: return m.group(1)
    return None

vals, aid = None, None
with sync_playwright() as p:
    browser = p.chromium.launch()
    while True:
        page = None
        try:
            page = browser.new_page()
            bodies = []
            def on_resp(r):
                try:
                    if 'json' in (r.headers.get('content-type') or ''):
                        bodies.append(r.text())
                except Exception:
                    pass
            page.on('response', on_resp)
            page.goto(URL, wait_until='networkidle', timeout=60000)
            page.wait_for_timeout(4000)
            text = page.inner_text('body')
            vals = None
            d = page.evaluate(GRAB)
            if d and d.get('labels'):
                vals = {str(l): num(v) for l, v in zip(d['labels'], d['values'])}
                print('method', d['src'], flush=True)
            if not vals:
                pairs = re.findall(r'"(D\d{2,3})"\s*:\s*(-?\d+(?:\.\d+)?)', ' '.join(bodies))
                if pairs:
                    vals = {k: int(round(float(v))) for k, v in pairs}
                    print('method network', flush=True)
            if not vals:
                pairs = re.findall(r'\b(D\d{2,3})\b\D{0,8}?\$?\s?(-?[\d,]+(?:\.\d+)?)', text)
                if pairs:
                    vals = {k: int(round(float(v.replace(',', '')))) for k, v in pairs}
                    print('method text', flush=True)
            aid = find_id(bodies + [text])
            if vals and aid:
                break
            print('no chart yet', flush=True)
        except Exception as e:
            print('error', type(e).__name__, flush=True)
        finally:
            if page:
                try: page.close()
                except Exception: pass
        time.sleep(30)
    browser.close()

json.dump({"assignment": aid, "values": vals}, open("report.json", "w"))
def sh(*a): subprocess.run(a, check=True)
sh('git', 'add', 'report.json', 'README.md', 'extract.txt')
sh('git', 'commit', '--allow-empty', '-m', 'chart report')
sh('git', 'pull', '--rebase')
sh('git', 'push')
sha = subprocess.check_output(['git', 'rev-parse', 'HEAD']).decode().strip()
link = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/blob/{sha}/report.json"
print(link, flush=True)
open(os.environ.get('GITHUB_STEP_SUMMARY', os.devnull), 'a').write(link + '\n')