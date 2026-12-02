#!/usr/bin/env python3
"""Pull Mahoning County's upcoming sheriff sale (tax foreclosure) lists from the Sheriff Sales page,
parse case / description / amount owed / parcel IDs from each PDF, attach parcel outlines from the
county GIS, and write sheriff.json for the map. Run daily by .github/workflows/sheriff-sales.yml.
Usage: python3 tools/sheriff_sync.py [out.json] [--today YYYY-MM-DD]"""
import re, sys, json, subprocess, datetime, urllib.request, urllib.parse, tempfile, os
UA = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'}
BASE = 'https://www.mahoningcountyoh.gov'
PAGE = BASE + '/992/Sheriff-Sales'
GIS = 'https://gisapp.mahoningcountyoh.gov/arcgis/rest/services/PUBLIC_WEBSITE_CADASTRAL/MapServer/2/query'
PID = re.compile(r'\b\d{2}-\d{3}-\d-\d{3}\.\d{2}-\d\b')

def get(url, t=40):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=t).read()

def parse_pdf(data):
    with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as f:
        f.write(data); fn = f.name
    txt = subprocess.run(['pdftotext', '-layout', fn, '-'], capture_output=True, text=True).stdout
    os.unlink(fn)
    m = re.search(r'(MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY),\s+([A-Z]+ \d{1,2}, \d{4})', txt)
    date = datetime.datetime.strptime(m.group(2).title(), '%B %d, %Y').date().isoformat() if m else None
    body = txt.split('NEXT AVAILABLE SHERIFF SALE')[0]
    lines = body.split('\n'); items = []; cur = None
    for ln in lines:
        h = re.match(r'^\s*(\d+)\.\s+(\d{2}\s?CV\s?\d+)(\s+)', ln)
        if h:
            cur = {'n': int(h.group(1)), 'case': h.group(2).replace(' ', ''), 'lines': [ln], 'c0': h.end(), 'c1': ln.find('$') if '$' in ln else len(ln)}
            items.append(cur)
        elif cur is not None:
            cur['lines'].append(ln)
    out = []
    for it in items:
        L = it['lines']; c0, c1 = it['c0'], it['c1']
        for ln in L[1:3]:
            k = ln.find('PLUS COSTS')
            if k > c0: c1 = min(c1, k)
        desc = []
        for ln in L:
            seg = ln[c0:c1].strip() if len(ln) > c0 else ''
            if seg and not PID.search(seg): desc.append(seg)
        blob = '\n'.join(L)
        amt = re.search(r'\$[\d,]+\.\d{2}', blob)
        status = ''
        for k in ('RECALLED', 'NO BID', 'CANCELLED', 'CANCELED', 'WITHDRAWN', 'STAYED'):
            if k in blob: status = k.title()
        out.append({'n': it['n'], 'case': it['case'], 'desc': re.sub(r'\s+', ' ', ' '.join(desc)).strip(' ,'),
                    'owed': amt.group(0) if amt else '', 'parcels': sorted(set(PID.findall(blob))), 'status': status})
    return date, out

def parcels(ids):
    res = {}
    for i in range(0, len(ids), 40):
        chunk = ids[i:i + 40]
        where = 'PARCEL_ID IN (' + ','.join("'%s'" % p for p in chunk) + ')'
        q = GIS + '?' + urllib.parse.urlencode({'f': 'json', 'where': where, 'outFields': 'PARCEL_ID,MVP_ADDRESS,TOTALMARKET,ACRES,LANDUSE',
                                               'returnGeometry': 'true', 'outSR': '4326', 'geometryPrecision': '6'})
        for f in json.loads(get(q)).get('features', []):
            a = f['attributes']; g = f.get('geometry') or {}
            res[a['PARCEL_ID']] = {'id': a['PARCEL_ID'], 'addr': (a.get('MVP_ADDRESS') or '').strip(), 'mkt': a.get('TOTALMARKET'),
                                   'acres': a.get('ACRES'), 'use': a.get('LANDUSE'), 'rings': g.get('rings', [])}
    return res

def main():
    out = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith('--') else 'sheriff.json'
    today = datetime.date.today()
    if '--today' in sys.argv: today = datetime.date.fromisoformat(sys.argv[sys.argv.index('--today') + 1])
    html = get(PAGE).decode('utf-8', 'ignore')
    links = re.findall(r'href="(/DocumentCenter/View/\d+[^"]*)"[^>]*>\s*(\d{2}/\d{2}/\d{4})', html)
    sales = []
    for href, d in links:
        dd = datetime.datetime.strptime(d, '%m/%d/%Y').date()
        if dd < today: continue
        url = BASE + href
        date, items = parse_pdf(get(url))
        sales.append({'date': date or dd.isoformat(), 'src': url, 'items': items})
    ids = sorted({p for s in sales for it in s['items'] for p in it['parcels']})
    geo = parcels(ids) if ids else {}
    for s in sales:
        for it in s['items']:
            it['parcels'] = [geo.get(p, {'id': p, 'addr': '', 'rings': []}) for p in it['parcels']]
    # sale days on the county calendar (Sheriff), so the map can say when lists are due
    try:
        cal = get(BASE + '/calendar.aspx?CID=50').decode('utf-8', 'ignore')
        upcoming = sorted({d for d in re.findall(r'Sheriff Sale</span><span itemprop="startDate"[^>]*>(\d{4}-\d{2}-\d{2})', cal) if d >= today.isoformat()})
    except Exception:
        upcoming = []
    # dates the county has posted as upcoming sale days but with no list yet
    pending = sorted({datetime.datetime.strptime(d, '%m/%d/%Y').date().isoformat() for d in re.findall(r'>\s*(\d{2}/\d{2}/\d{4})\s*(?:&nbsp;)?\s*-\s*No Properties', html)} )
    doc = {'checked': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='minutes'), 'page': PAGE,
           'online': 'https://mahoning.sheriffsaleauction.ohio.gov/index.cfm?zaction=USER&zmethod=CALENDAR',
           'sales': sorted(sales, key=lambda s: s['date']), 'upcoming': upcoming, 'noList': [d for d in pending if d >= today.isoformat()]}
    new = json.dumps(doc, separators=(',', ':'))
    old = open(out).read() if os.path.exists(out) else ''
    if old:
        o = json.loads(old); o['checked'] = doc['checked']
        if json.dumps(o, separators=(',', ':')) == new:
            print('unchanged'); return
    open(out, 'w').write(new)
    print('wrote', out, [(s['date'], len(s['items'])) for s in sales])

if __name__ == '__main__':
    main()
