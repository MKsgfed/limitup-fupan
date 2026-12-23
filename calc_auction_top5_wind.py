# -*- coding: utf-8 -*-
"""第5卡片重算: 开盘啦实际流通股本口径(替代 Wind 自由流通股本)

昨日>=2连板主板股 -> 今日9:25竞价换手率前5 -> 收盘涨停成功率(40日)
分母 = 开盘啦「实际流通市值(元)」÷ 当日收盘价 = 实际流通股本(股)
来源: apphis.longhuvip.com HisLimitResumption/GetPlateInfo_w38 (s[15]) + 同花顺涨停池 last_price
注意: 股票池/竞价量/涨停判定/主板筛选 全部沿用原脚本, 保证单变量对比
"""
import json, glob, statistics
from _shadow_kpl_fetch import ensure_cache, ff_asof

# ---------- 1. 开盘啦实际流通股本缓存(无需本地 Wind 种子) ----------
kpl_cache = ensure_cache()
def get_ff(code, D):
    return ff_asof(kpl_cache, code.split('.')[0], D)

# ---------- 2. 加载涨停池 ----------
def load_pool(d):
    items = []
    for f in glob.glob(f'pool_{d}*.json'):
        items += json.load(open(f, encoding='utf-8'))['data']['item']
    seen = set(); out = []
    for x in items:
        if x['thscode'] in seen: continue
        seen.add(x['thscode']); out.append(x)
    return out

def mb(t, name):
    if 'ST' in name.upper(): return False
    if t.startswith(('300','301','688','43','83','87','92')): return False
    return t.startswith(('600','601','603','605','000','001','002','003'))

# ---------- 3. 逐日重算 ----------
lines = [l.rstrip('\n') for l in open('daily_twoplus_codes.txt', encoding='utf-8') if l.strip()]
rows = []
for line in lines:
    parts = line.split(' ', 2)
    D, T, codes = parts[0], parts[1], parts[2]
    two_codes = set(codes.split(','))

    # 当日竞价异动(全量>=2连板代码过滤取回)
    auct = {}
    for pat in (f'auction2_{D}_b*.json', f'auction_{D}_p*.json', f'auction_{D}_b*.json'):
        for f in glob.glob(pat):
            for x in json.load(open(f, encoding='utf-8'))['data']['item']:
                auct[x['thscode']] = x

    # 竞价换手率 = 竞价量(股) / 开盘啦实际流通股本(股) * 100
    missing = sorted(c for c in two_codes if c in auct and not get_ff(c, D))
    if missing:
        print('  ⚠ %s 有 %d 只竞价异动股缺开盘啦实际流通股本, 已从排名剔除: %s' % (D, len(missing), missing))
    cand = []
    for c in two_codes:
        a = auct.get(c)
        if not a: continue
        sh = get_ff(c, D)              # <-- 唯一改动处: 开盘啦实际流通股本
        if not sh: continue
        bv = a.get('bid_volume') or 0
        if bv <= 0: continue
        turn = bv / sh * 100
        cand.append({'code': c, 'ticker': a['ticker'], 'name': a['name'],
                     'warn': a['warn_name'], 'bid_volume': bv,
                     'turn': round(turn, 4), 'auction_pct': round(a.get('bid_change_ratio', 0)*100, 2),
                     'board': None})
    cand.sort(key=lambda x: -x['turn'])
    top5 = cand[:5]

    # 昨日连板数
    board_map = {}
    for x in load_pool(T):
        board_map[x['thscode']] = x.get('continue_day_cnt')
    for x in top5:
        x['board'] = board_map.get(x['code'])

    # 当日涨停池(收盘涨停, 主板)
    up_codes = {x['thscode'] for x in load_pool(D) if mb(x['ticker'], x['name'])}
    for x in top5:
        x['limit_up'] = x['code'] in up_codes

    n = len(top5)
    success = sum(1 for x in top5 if x['limit_up'])
    rate = round(success / n * 100, 2) if n else None
    rows.append({'D': D, 'T': T, 'n_two': len(two_codes), 'n_auction': len(cand),
                 'success': success, 'top5_n': n, 'rate': rate, 'top5': top5})

# 滚动40日窗口(与卡片1/2/3及竞价卡保持同一日期轴)
rows = rows[-40:]

json.dump(rows, open('auction_top5_40_wind.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
json.dump(rows, open('auction_top5_40_kpl.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)

# ---------- 4. 与 v2(流通股本口径) 对比 ----------
v2 = json.load(open('auction_top5_40_v2.json', encoding='utf-8'))
v2map = {r['D']: r for r in v2}
print('=== 开盘啦实际流通股本口径 vs 流通股本口径 (40日 五虎成功率) ===')
rate_free=[]; rate_old=[]
for r in rows:
    o = v2map.get(r['D'], {})
    rf, ro = r['rate'], o.get('rate')
    if rf is not None: rate_free.append(rf)
    if ro is not None: rate_old.append(ro)
print('有效天数 开盘啦:',len(rate_free),' 流通:',len(rate_old))
print('平均成功率 开盘啦:',round(statistics.mean(rate_free),2),'%  流通:',round(statistics.mean(rate_old),2),'%')
