# -*- coding: utf-8 -*-
"""动态更新网页卡片1/2/3: 数组 + KPI
数据来自 recalc_core.py 生成的 series/sealrate/board/promotion JSON。
"""
import json, re, statistics

def loads(name):
    return json.load(open(name, encoding='utf-8'))

def md(d):
    return d[5:]

series = loads('series_40.json')
seal = loads('sealrate_40.json')
board = loads('board_sealrate_40.json')
promo = loads('promotion_40.json')

# ---- 数组 ----
premiumD = [md(x['T1']) for x in series]
limitupD = [md(x['T']) for x in series]
med = [x['median'] for x in series]
std = [x['pstdev'] for x in series]
ns = [x['n'] for x in series]
sealRate = [x['seal_rate'] for x in seal]
boardR1 = [x['r1'] for x in board]
boardR2 = [x['r2'] for x in board]
boardR3 = [x['r3'] for x in board]
promo12 = [x['r12'] for x in promo]
promo23 = [x['r23'] for x in promo]
promoFirst = [x['r1'] for x in promo]
# 悬浮窗数量映射(当日涨停总数 -> 封板/晋级数量)
board_counts = [{'total': x['total'], 's1': x['s1'], 'b1': x['b1'],
                 's2': x['s2'], 'b2': x['b2'], 's3': x['s3'], 'b3': x['b3']} for x in board]
promo_counts = [{'total': x['total'], 'p1': x['p1'], 'c2': x['c2'],
                 'p2': x['p2'], 'c3': x['c3'], 's1': x['s1'], 'b1': x['b1']} for x in promo]

def jarr(a):
    return json.dumps(a, ensure_ascii=False)

def jsstr_arr(a):
    """日期数组用单引号风格, 与原网页保持一致"""
    return '[' + ','.join("'%s'" % x for x in a) + ']'

html = open('limitup_premium_trend.html', encoding='utf-8').read()

def repl_arr(name, val, quoted=False):
    global html
    val_str = jsstr_arr(val) if quoted else jarr(val)
    html, n = re.subn(r'var %s = \[.*?\];' % name, 'var %s = %s;' % (name, val_str), html, count=1, flags=re.S)
    if n != 1:
        print('警告: %s 替换%d次' % (name, n))

for name, val in [('premiumD', premiumD), ('limitupD', limitupD)]:
    repl_arr(name, val, quoted=True)
for name, val in [('boardCounts', board_counts), ('promoCounts', promo_counts)]:
    repl_arr(name, val)
for name, val in [('med', med), ('std', std), ('ns', ns), ('sealRate', sealRate),
                  ('boardR1', boardR1), ('boardR2', boardR2), ('boardR3', boardR3),
                  ('promo12', promo12), ('promo23', promo23), ('promoFirst', promoFirst)]:
    repl_arr(name, val)

# ---- 卡片1 KPI ----
med_valid = [x for x in med if x is not None]
avg_med = statistics.mean(med_valid)
pos_days = sum(1 for x in med_valid if x > 0)
std_valid = [x for x in std if x is not None]
std_lo, std_hi = min(std_valid), max(std_valid)
last_med = med[-1]; last_std = std[-1]
html = re.sub(r'(<div[^>]*class="lab">40日中位数均值</div><div[^>]*class="val red">)[^<]*(</div>)',
              lambda m: m.group(1) + '%+.2f%%' % avg_med + m.group(2), html, count=1)
html = re.sub(r'(<div[^>]*class="lab">中位数为正的天数</div><div[^>]*class="val">)[^<]*(</div>)',
              lambda m: m.group(1) + '%d / %d' % (pos_days, len(med_valid)) + m.group(2), html, count=1)
html = re.sub(r'(<div[^>]*class="lab">总体标准差区间</div><div[^>]*class="val blue">)[^<]*(</div>)',
              lambda m: m.group(1) + '%.2f – %.2f' % (std_lo, std_hi) + m.group(2), html, count=1)
# 最新一日(日期标签 + 数值)
html = re.sub(r'(<div[^>]*class="lab">最新一日\()[0-9-]+(\)</div><div[^>]*class="val">)[^<]*(<span[^>]*>/ σ )[^<]*(</span>)',
              lambda m: m.group(1) + premiumD[-1] + m.group(2) + '%+.2f%% ' % last_med + m.group(3) + '%.2f' % last_std + m.group(4),
              html, count=1)

# ---- 卡片2 KPI ----
sr_valid = [x for x in sealRate if x is not None]
avg_sr = statistics.mean(sr_valid)
sr_lo, sr_hi = min(sr_valid), max(sr_valid)
hi_day = limitupD[sealRate.index(sr_hi)]
lo_day = limitupD[sealRate.index(sr_lo)]
html = re.sub(r'(<div[^>]*class="lab">40日平均封板率</div><div[^>]*class="val red">)[^<]*(</div>)',
              lambda m: m.group(1) + '%.2f%%' % avg_sr + m.group(2), html, count=1)
html = re.sub(r'(<div[^>]*class="lab">封板率区间</div><div[^>]*class="val blue">)[^<]*(</div>)',
              lambda m: m.group(1) + '%.2f%% – %.2f%%' % (sr_lo, sr_hi) + m.group(2), html, count=1)
html = re.sub(r'(<div[^>]*class="lab">最高 \()[^)]*(\)</div><div[^>]*class="val red">)[^<]*(</div>)',
              lambda m: m.group(1) + hi_day + m.group(2) + '%.2f%%' % sr_hi + m.group(3), html, count=1)
html = re.sub(r'(<div[^>]*class="lab">最低 \()[^)]*(\)</div><div[^>]*class="val">)[^<]*(</div>)',
              lambda m: m.group(1) + lo_day + m.group(2) + '%.2f%%' % sr_lo + m.group(3), html, count=1)
# 卡片2 口径与说明 (全市场非ST)
html = re.sub(r'(每日封板率\s*<span[^>]*class="tag"[^>]*>)[^<]*(</span>)',
              lambda m: m.group(1) + '全市场非ST口径' + m.group(2), html, count=1)
html = re.sub(r'口径：主板 = 沪深主板（剔除创业板/科创板/ST/北交所）；封板率 = [^\n<]*炸板指盘中触及涨停但收盘未封住。',
              '口径：全市场非ST = 沪深主板/创业板/科创板/北交所（仅剔除ST）；封板率 = 全市场非ST涨停家数 ÷ (全市场非ST涨停家数 + 全市场非ST炸板家数)。炸板指盘中触及涨停但收盘未封住。',
              html, count=1)
hi_seal = seal[sealRate.index(sr_hi)]
lo_seal = seal[sealRate.index(sr_lo)]
note = ('说明：封板率反映当日封板资金的坚决程度。%s 达 %.2f%% 为区间峰值（当日涨停%d只），%s 仅 %.2f%% 为谷值（炸板%d只 &gt; 涨停%d只），显示打板情绪剧烈波动。'
        % (hi_day, sr_hi, hi_seal['lu'], lo_day, sr_lo, lo_seal['break'], lo_seal['lu']))
html = re.sub(r'说明：封板率反映当日封板资金的坚决程度。[^\n<]*剧烈波动。',
              lambda m: note, html, count=1)

# ---- 卡片3 KPI (JS内硬编码, 313-319行) ----
r1_valid = [x for x in boardR1 if x is not None]
r2_valid = [x for x in boardR2 if x is not None]
r3_valid = [x for x in boardR3 if x is not None]
p12_valid = [x for x in promo12 if x is not None]
p23_valid = [x for x in promo23 if x is not None]
pf_valid = [x for x in promoFirst if x is not None]
seal_avg = [statistics.mean(r1_valid), statistics.mean(r2_valid), statistics.mean(r3_valid)]
promo_avg = [statistics.mean(p12_valid), statistics.mean(p23_valid)]
pf_avg = statistics.mean(pf_valid) if pf_valid else 0
p1_base = statistics.mean([x['p1'] for x in promo])
p2_base = statistics.mean([x['p2'] for x in promo])
s_total = sum(x['s1'] for x in board); b_total = sum(x['b1'] for x in board)
s12_total = sum(x['s2'] for x in board); b12_total = sum(x['b2'] for x in board)
s23_total = sum(x['s3'] for x in board); b23_total = sum(x['b3'] for x in board)
html = re.sub(r"(getElementById\('kpi1'\)\.textContent = )(?:isSeal \? )?'[^']*'(?: : '[^']*')?",
              lambda m: m.group(1) + "isSeal ? '%.2f%%' : '%.2f%%'" % (seal_avg[0], pf_avg), html, count=1)
html = re.sub(r"(getElementById\('kpi2'\)\.textContent = isSeal \? ')[^']*(' : ')[^']*(';)",
              lambda m: m.group(1) + '%.2f%%' % seal_avg[1] + m.group(2) + '%.2f%%' % promo_avg[0] + m.group(3), html, count=1)
html = re.sub(r"(getElementById\('kpi3'\)\.textContent = isSeal \? ')[^']*(' : ')[^']*(';)",
              lambda m: m.group(1) + '%.2f%%' % seal_avg[2] + m.group(2) + '%.2f%%' % promo_avg[1] + m.group(3), html, count=1)
html = re.sub(r"(getElementById\('kpi4'\)\.textContent = isSeal \? ')[^']*(' : ')[^']*(';)",
              lambda m: m.group(1) + '%d / %d / %d' % (s_total + b_total, s12_total + b12_total, s23_total + b23_total) + m.group(2) + '均约 %d / %d' % (round(p1_base), round(p2_base)) + m.group(3), html, count=1)

# ---- 取数时点 ----
today = __import__('datetime').datetime.now(__import__('datetime').timezone(__import__('datetime').timedelta(hours=8))).strftime('%Y-%m-%d')
html = html.replace('取数时点 2026-12-19', '取数时点 ' + today)

open('limitup_premium_trend.html', 'w', encoding='utf-8').write(html)
print('卡片1/2/3已更新 | premiumD末=', premiumD[-1], '| 中位均值=%+.2f%%' % avg_med,
      '| 平均封板率=%.2f%%' % avg_sr)
