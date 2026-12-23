# -*- coding: utf-8 -*-
"""把自由流通口径重算结果写入网页第5卡片(只改第5卡片相关JS数组+KPI+说明)"""
import json, re, statistics

rows = json.load(open('auction_top5_40_wind.json', encoding='utf-8'))
v2 = {r['D']: r for r in json.load(open('auction_top5_40_v2.json', encoding='utf-8'))}

# ---- 生成各数组 ----
au_rate = [r['rate'] for r in rows]
au_dates = [r['D'] for r in rows]

# auDetail: [日期, 昨日>=2板数, "代码 名称(板) 换手率✓/✗ | ...", 涨停数, 入选数, 成功率]
au_detail = []
for r in rows:
    parts = []
    for x in r['top5']:
        mark = '✓' if x['limit_up'] else '✗'
        board = f"({x['board']}板)" if x['board'] else ''
        parts.append(f"{x['ticker']} {x['name']}{board} {x['turn']:.2f}%{mark}")
    au_detail.append([r['D'], r['n_two'], ' | '.join(parts), r['success'], r['top5_n'], r['rate']])

# auWinners: 只含收盘涨停的, "名字(板) 换手率%"
au_winners = []
for r in rows:
    au_winners.append([f"{x['name']}({x['board']}板) {x['turn']:.2f}%" if x['board'] else f"{x['name']} {x['turn']:.2f}%"
                       for x in r['top5'] if x['limit_up']])

def jsarr(a):
    return json.dumps(a, ensure_ascii=False)

# ---- 读取HTML ----
html = open('limitup_premium_trend.html', encoding='utf-8').read()

# 替换数组(用非贪婪匹配到分号)
html = re.sub(r'var auRate = \[.*?\];', 'var auRate = ' + jsarr(au_rate) + ';', html, count=1, flags=re.S)
html = re.sub(r'var auDates = \[.*?\];', 'var auDates = ' + jsarr(au_dates) + ';', html, count=1, flags=re.S)
html = re.sub(r'var auDetail = \[.*?\];', 'var auDetail = ' + jsarr(au_detail) + ';', html, count=1, flags=re.S)
html = re.sub(r'var auWinners = \[.*?\];', 'var auWinners = ' + jsarr(au_winners) + ';', html, count=1, flags=re.S)

# ---- KPI 数字(正则按标签定位, 避免硬编码旧值导致后续更新失效) ----
avg = round(statistics.mean(au_rate), 2)
vals = [x['rate'] for x in rows]
n100 = sum(1 for x in vals if x == 100)
n0 = sum(1 for x in vals if x == 0)
last = rows[-1]['rate']
last_date = rows[-1]['D']
last_succ = rows[-1]['success']
last_n = rows[-1]['top5_n']
# 只在五虎卡区块内替换 KPI, 避免误改卡片1同名的"最新一日"KPI
# 兼容页面编辑器注入的 data-page-node-id 等属性
body_start = html.find('<body')
sec_start = html.find('五虎成功率', body_start if body_start >= 0 else 0)
chart_idx = html.find('id="auctionChart"', sec_start) if sec_start >= 0 else -1
sec_end = html.find('>', chart_idx) + 1 if chart_idx >= 0 else -1
if sec_start < 0 or sec_end < 0:
    raise RuntimeError('找不到五虎卡区块')
sec = html[sec_start:sec_end]
sec, n = re.subn(r'(<div[^>]*class="lab">40日平均成功率</div><div[^>]*class="val red"[^>]*>)[^<]*(</div>)',
                 lambda m: m.group(1) + '%.2f%%' % avg + m.group(2), sec, count=1)
if n != 1: print('警告: 40日平均成功率 KPI 未匹配')
sec, n = re.subn(r'(<div[^>]*class="lab">最新一日(?:\([0-9-]+\))?成功率</div><div[^>]*class="val"[^>]*>)[^<]*(<span[^>]*style="font-size:13px;color:#8f959e">/ )[^<]*(</span>)',
                 lambda m: m.group(1) + '%.0f%% ' % last + m.group(2) + '%d of %d' % (last_succ, last_n) + m.group(3),
                 sec, count=1)
if n != 1: print('警告: 最新一日 KPI 未匹配')
html = html[:sec_start] + sec + html[sec_end:]

# ---- 标题加口径标签 ----
html = html.replace('今日竞价换手率前5 → 收盘涨停成功率 <span class="tag">主板口径</span>',
                    '今日竞价换手率前5 → 收盘涨停成功率 <span class="tag">自由流通口径</span> <span class="tag">主板口径</span>')

# ---- 说明文字(口径段) ----
old_note = '口径：竞价换手率 = 竞价成交量 ÷ 实际流通股份 × 100%，与当日竞价快照的 auction_turnover_pct 完全一致（5只样本校验）。分母为实际流通股份（流通市值口径）：同花顺 float_market_cap ÷ 收盘价即得，已用通达信股本结构反推验证（如 000586 为 191,190,000 股 = 总股本剔除限售股）。注意此口径≠"竞价实际换手率/换手Z"——后者分母是自由流通股本（再剔除控股股东、高管、战投锁定筹码，000586 为 137,316,670 股，数值更大），同花顺 CLI 快照未提供该口径，故本图采用可稳定回溯的竞价换手率。实际流通股份取 12-18 快照值，期间若发生送转/解禁会有偏差，但排序以相对大小为主，影响有限。'
new_note = '口径：竞价换手率 = 竞价成交量 ÷ 自由流通股本 × 100%（即"竞价实际换手率/换手Z"口径）。分子为同花顺竞价异动的竞价成交量 bid_volume（单位：股）；分母为自由流通股本，取自 Wind 金融数据（自由流通股本字段，已剔除控股股东、高管、战投锁定筹码，如 600586 金晶科技为 95,970 万股，小于其流通股本 141,734 万股），取 2026-12-18 快照值。已核验：Wind 数据内部自洽（自由流通市值 ÷ 收盘价 = 自由流通股本），且与同花顺反推的流通股本口径一致（如 600586 均为 141,734 万股）。自由流通股本长期稳定，期间若有个股送转/解禁会有偏差，但排序以相对大小为主，影响有限。同花顺 CLI 快照仅提供流通口径的 auction_turnover_pct（无历史），故历史自由流通口径只能按此方式自行计算。'
if old_note not in html:
    print('警告: 未找到旧口径说明段')
else:
    html = html.replace(old_note, new_note)

# 数据来源补一句
html = html.replace('数据来源：同花顺金融数据 API（历史涨停池 + 竞价异动 + 竞价快照），取数时点 2026-12-19。',
                    '数据来源：同花顺金融数据 API（历史涨停池 + 竞价异动 + 竞价快照）+ Wind 金融数据（自由流通股本），取数时点 2026-12-19。')

open('limitup_premium_trend.html', 'w', encoding='utf-8').write(html)
print('网页已更新')
print('平均成功率:', avg, '% (原 43.00%)')
print('100%/0%天数:', n100, '/', n0)
print('最新一日:', last_date, last, '%', last_succ, 'of', last_n)
print('auDetail长度:', len(au_detail), 'auWinners长度:', len(au_winners))
