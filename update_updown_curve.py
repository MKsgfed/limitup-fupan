# -*- coding: utf-8 -*-
"""非ST全市场涨停/跌停家数曲线：补齐本地池数据并把序列写入网页"""
import glob, json, os, re, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import daily_update as du

HTML = 'limitup_premium_trend.html'
SERIES = 'updown_series.json'


def nost_count(items):
    seen = set()
    n = 0
    for x in items:
        code = x.get('thscode') or x.get('ticker')
        if code in seen:
            continue
        if 'ST' in (x.get('name') or '').upper():
            continue
        seen.add(code)
        n += 1
    return n


def fetch_pool(kind, D, tag):
    """kind: 'limit-up-pool' | 'limit-down-pool'; 带2次重试"""
    d = D[5:]
    prefix = 'pool' if kind == 'limit-up-pool' else 'down'
    existing = glob.glob('%s_%s*.json' % (prefix, d))
    if existing:
        return True
    last_err = None
    for attempt in range(3):
        try:
            first = du.run_cli(['special', kind, '--date-ms', str(du.ms_of(D)), '--size', '200'],
                               output='%s_%s.json' % (prefix, d))
            total = first['data']['pagination']['total']
            page = 1
            while page * 200 < total:
                page += 1
                du.run_cli(['special', kind, '--date-ms', str(du.ms_of(D)), '--size', '200', '--page', str(page)],
                           output='%s_%s_p%d.json' % (prefix, d, page))
            return True
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(0.5)
    print('  ⚠ %s %s 拉取失败: %s' % (tag, D, str(last_err)[:120]))
    return False


def load_pool_files(prefix, d):
    items = []
    for f in sorted(glob.glob('%s_%s*.json' % (prefix, d))):
        try:
            items += json.load(open(f, encoding='utf-8'))['data']['item']
        except Exception:
            pass
    return items


def main():
    s = open(HTML, encoding='utf-8').read()
    m = re.search(r'var adjsDates = (\[.*?\]);', s, re.S)
    assert m, '找不到 adjsDates'
    dates = json.loads(m.group(1).replace("'", '"'))
    cal = du.get_calendar()
    by_md = {c[5:]: c for c in cal}
    full = [by_md[x] for x in dates]
    missing = [x for x in dates if x not in by_md]
    assert not missing, '日期映射失败: %s' % missing

    cache = json.load(open(SERIES, encoding='utf-8')) if os.path.exists(SERIES) else {}
    fetched = 0
    for D in full:
        d = D[5:]
        if d not in cache:
            if not fetch_pool('limit-up-pool', D, '涨停池'):
                continue
            if not fetch_pool('limit-down-pool', D, '跌停池'):
                continue
            up = nost_count(load_pool_files('pool', d))
            down = nost_count(load_pool_files('down', d))
            cache[d] = {'up': up, 'down': down}
            fetched += 1
    json.dump(cache, open(SERIES, 'w', encoding='utf-8'), ensure_ascii=False, indent=1, sort_keys=True)
    up_arr = [cache.get(d, {}).get('up') for d in dates]
    down_arr = [cache.get(d, {}).get('down') for d in dates]
    if any(x is None for x in up_arr) or any(x is None for x in down_arr):
        raise RuntimeError('涨停/跌停序列存在缺失日期: %s' %
                           [d for d, u, w in zip(dates, up_arr, down_arr) if u is None or w is None])
    print('✓ 非ST全市场涨停/跌停序列就绪: %d 日, 新增补齐 %d 日, 末日 %s 涨停 %d / 跌停 %d'
          % (len(dates), fetched, dates[-1], up_arr[-1], down_arr[-1]))

    s = re.sub(r'var udUp = \[.*?\];', 'var udUp = ' + json.dumps(up_arr) + ';', s, count=1, flags=re.S)
    s = re.sub(r'var udDown = \[.*?\];', 'var udDown = ' + json.dumps(down_arr) + ';', s, count=1, flags=re.S)
    open(HTML, 'w', encoding='utf-8').write(s)
    print('✓ 已写入网页 udUp / udDown')


if __name__ == '__main__':
    main()
