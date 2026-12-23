# -*- coding: utf-8 -*-
"""动态重算卡片1/2/3: 开盘溢价 + 封板率 + 分层封板率/晋级率
日期窗口从 _window.json 读取(由 daily_update.py 生成), 不再硬编码。
"""
import json, glob, statistics
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))


def bj(ms):
    return datetime.fromtimestamp(ms / 1000, TZ).strftime('%Y-%m-%d')


def is_mainboard(t, name):
    if 'ST' in name.upper(): return False
    if t.startswith(('300', '301', '688', '43', '83', '87', '92')): return False
    return t.startswith(('600', '601', '603', '605', '000', '001', '002', '003'))


def is_all_nost(t, name):
    """全市场(沪深主板/创业板/科创板/北交所), 仅剔除 ST"""
    return 'ST' not in name.upper()


def load(prefix, d):
    items = []
    for f in glob.glob('%s_%s*.json' % (prefix, d)):
        try:
            items += json.load(open(f, encoding='utf-8'))['data']['item']
        except Exception:
            pass
    seen = set(); out = []
    for x in items:
        if x['thscode'] in seen: continue
        seen.add(x['thscode']); out.append(x)
    return out


def load_bars():
    bars = {}
    for pat in ['mb_hist_*.json', 'mbh_new_*.json', 'mbh_add_*.json', 'k_new_*.json']:
        for f in glob.glob(pat):
            try:
                d = json.load(open(f, encoding='utf-8'))
            except Exception:
                continue
            if not d.get('ok'): continue
            for g in d['data']['item']:
                cur = bars.setdefault(g['thscode'], {})
                for b in g['item']:
                    cur[bj(b['date_ms'])] = b
    return bars


win = json.load(open('_window.json', encoding='utf-8'))
cal = json.load(open('cal_probe.json', encoding='utf-8'))['data']['item']
cal = [bj(b['date_ms']) for b in cal]
idx = {d: i for i, d in enumerate(cal)}
md_to_full = {}
for d in cal:
    md_to_full[d[5:]] = d   # 后出现的覆盖先出现的, 避免跨年 MM-DD 歧义


def full_date(x):
    return x if len(x) > 5 else md_to_full.get(x, x)


axis = [full_date(x) for x in win['axis']]             # 溢价日/封板日/竞价日轴 (YYYY-MM-DD)
limitup_days = [full_date(x) for x in win['limitup_days']]   # 涨停日 (YYYY-MM-DD)
bars = load_bars()

# ===== 卡片1: 开盘溢价 =====
series = []
for D, T in zip(axis, limitup_days):
    pool = load('pool', T[5:])
    pcts = []
    for x in pool:
        if not is_mainboard(x['ticker'], x['name']): continue
        b = bars.get(x['thscode'], {})
        k0, k1 = b.get(T), b.get(D)
        if not k0 or not k1: continue
        pcts.append((k1['open_price'] / k0['close_price'] - 1) * 100)
    if not pcts:
        series.append({'T': T, 'T1': D, 'n': 0, 'median': None, 'pstdev': None})
        continue
    series.append({'T': T, 'T1': D, 'n': len(pcts),
                   'median': round(statistics.median(pcts), 4),
                   'pstdev': round(statistics.pstdev(pcts), 4)})
json.dump(series, open('series_40.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('series_40.json:', len(series), '首', series[0]['T'], '末', series[-1]['T'])

# ===== 卡片2: 封板率 (全市场非ST口径, 与卡片3/晋级率一致) =====
seal = []
for D in axis:
    d = D[5:]
    up = [x for x in load('pool', d) if is_all_nost(x['ticker'], x['name'])]
    bk = [x for x in load('break', d) if is_all_nost(x['ticker'], x['name'])]
    lu, lb = len(up), len(bk)
    seal.append({'D': D, 'lu': lu, 'break': lb, 'touched': lu + lb,
                 'seal_rate': round(lu / (lu + lb) * 100, 4) if (lu + lb) else 0})
json.dump(seal, open('sealrate_40.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('sealrate_40.json:', len(seal), '首', seal[0]['D'], '末', seal[-1]['D'])

# ===== 卡片3: 分层封板率 + 晋级率 (统一全市场非ST口径) =====
board = []
for D in axis:
    d = D[5:]
    prev = cal[idx[D] - 1]
    prev_d = prev[5:]
    up = [x for x in load('pool', d) if is_all_nost(x['ticker'], x['name'])]
    seal_cnt = {1: 0, 2: 0, 3: 0}
    for x in up:
        c = x.get('continue_day_cnt')
        if c in seal_cnt: seal_cnt[c] += 1
    prev_up = [x for x in load('pool', prev_d) if is_all_nost(x['ticker'], x['name'])]
    prev_pool = {x['thscode']: x.get('continue_day_cnt') for x in prev_up}
    first_cnt = sum(1 for x in prev_up if x.get('continue_day_cnt') == 1)
    two_cnt = sum(1 for x in prev_up if x.get('continue_day_cnt') == 2)
    bk = [x for x in load('break', d) if is_all_nost(x['ticker'], x['name'])]
    break_cnt = {1: 0, 2: 0, 3: 0}
    for x in bk:
        pc = prev_pool.get(x['thscode'], 0)
        if pc == 0: break_cnt[1] += 1
        elif pc == 1: break_cnt[2] += 1
        elif pc == 2: break_cnt[3] += 1
    def rate(k):
        t = seal_cnt[k] + break_cnt[k]
        return round(seal_cnt[k] / t * 100, 2) if t > 0 else None
    r1, r2, r3 = rate(1), rate(2), rate(3)
    # 晋级率: 首板->2板, 2板->3板
    c2 = seal_cnt[2]   # 今日2板数
    c3 = seal_cnt[3]   # 今日3板数
    r12 = round(c2 / first_cnt * 100, 2) if first_cnt > 0 else None
    r23 = round(c3 / two_cnt * 100, 2) if two_cnt > 0 else None
    board.append({'D': D, 'prev': prev, 'total': len(up),
                  's1': seal_cnt[1], 'b1': break_cnt[1], 'r1': r1,
                  's2': seal_cnt[2], 'b2': break_cnt[2], 'r2': r2,
                  's3': seal_cnt[3], 'b3': break_cnt[3], 'r3': r3})
    # promotion 单独存
json.dump(board, open('board_sealrate_40.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)

# 晋级率(以及本口径下的首板封板率参照): 全市场不含 ST, 主板/创业/科创/北交全计入
promo = []
for D in axis:
    d = D[5:]
    prev = cal[idx[D] - 1]
    prev_d = prev[5:]
    prev_up = [x for x in load('pool', prev_d) if is_all_nost(x['ticker'], x['name'])]
    prev_pool = {x['thscode']: x.get('continue_day_cnt') for x in prev_up}
    first_cnt = sum(1 for x in prev_up if x.get('continue_day_cnt') == 1)
    two_cnt = sum(1 for x in prev_up if x.get('continue_day_cnt') == 2)
    up = [x for x in load('pool', d) if is_all_nost(x['ticker'], x['name'])]
    c2 = sum(1 for x in up if x.get('continue_day_cnt') == 2)
    c3 = sum(1 for x in up if x.get('continue_day_cnt') == 3)
    s1 = sum(1 for x in up if x.get('continue_day_cnt') == 1)
    bk = [x for x in load('break', d) if is_all_nost(x['ticker'], x['name'])]
    b1 = sum(1 for x in bk if prev_pool.get(x['thscode'], 0) == 0)
    promo.append({'D': D, 'prev': prev, 'total': len(up),
                  'p1': first_cnt, 'c2': c2,
                  'p2': two_cnt, 'c3': c3,
                  's1': s1, 'b1': b1,
                  'r12': round(c2 / first_cnt * 100, 2) if first_cnt else 0,
                  'r23': round(c3 / two_cnt * 100, 2) if two_cnt else 0,
                  'r1': round(s1 / (s1 + b1) * 100, 2) if (s1 + b1) else None})
json.dump(promo, open('promotion_40.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('board/promo:', len(board), '首', board[0]['D'], '末', board[-1]['D'])
