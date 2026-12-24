# -*- coding: utf-8 -*-
"""
每日完整性校验 · 防漏天 / 防漏项
=================================
检查网页所有数据轴、长度、出手条件十项、外部数据源新鲜度，
任何一项缺失或滞后即打印 ✗ 清单并返回非 0，阻止带缺口部署。

用法:
  python verify_daily.py            # 校验并打印逐项清单
  python verify_daily.py --quiet    # 仅有问题时输出
"""
import sys, os, csv, json, re, ast, glob
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
HTML = 'limitup_premium_trend.html'
WINDOW = 40
ADJS_KEEP = 50
QUIET = '--quiet' in sys.argv[1:]

results = []   # (ok, 分类, 说明)


def check(ok, cat, msg):
    results.append((bool(ok), cat, msg))


def get_arr(s, name):
    m = re.search(r'var %s = (\[.*?\]);' % name, s, re.S)
    if not m:
        return None
    try:
        return ast.literal_eval(m.group(1).replace('null', 'None'))
    except Exception:
        return None


def bj(ms):
    return datetime.fromtimestamp(ms / 1000, TZ).strftime('%Y-%m-%d')


def main():
    s = open(HTML, encoding='utf-8').read()

    # 1) 确定「最新已收盘交易日」= 涨停池与 ADJS 原始表共同的最新日
    pool_days = sorted({m.group(1) for f in glob.glob('pool_[0-9][0-9]-[0-9][0-9].json')
                        for m in [re.search(r'pool_(\d{2}-\d{2})\.json$', os.path.basename(f))] if m})
    with open('adjs_raw.csv', encoding='utf-8-sig') as f:
        adj_dates = sorted(r['日期'].strip() for r in csv.DictReader(f)
                           if re.match(r'^\d{4}-\d{2}-\d{2}$', (r.get('日期') or '').strip()))
    if not pool_days or not adj_dates:
        check(False, '数据源', '涨停池或 ADJS 原始表为空')
        latest = None
    else:
        latest = adj_dates[-1] if pool_days[-1] == adj_dates[-1][5:] else None
        check(latest is not None, '数据源',
              '涨停池最新=%s / ADJS原始表最新=%s %s' %
              (pool_days[-1], adj_dates[-1], '一致' if latest else '不一致(有滞后)'))

    # 2) 各日期轴：末端日期符合当前时段(盘前/盘后)，长度符合窗口且为连续交易日
    #    盘前(9:25后): 竞价卡与「昨日涨停 中位数/标准差」卡已可提前定值，领先收盘卡一日
    #    盘后(16:00后): 全部卡片对齐最新已收盘交易日
    cds = []
    try:
        cal = json.load(open('cal_probe.json', encoding='utf-8'))['data']['item']
        cds = [bj(b['date_ms']) for b in cal]
    except Exception:
        pass
    cal_latest = cds[-1] if cds else None
    pre_close = bool(latest and cal_latest and cal_latest > latest)
    intraday_end = cal_latest if pre_close else latest
    if intraday_end and intraday_end in cds and cds.index(intraday_end) > 0:
        intraday_prev = cds[cds.index(intraday_end) - 1][5:]
    else:
        intraday_prev = None
    if latest and latest in cds and cds.index(latest) > 0:
        prev_day = cds[cds.index(latest) - 1][5:]
    else:
        prev_day = None
    axes = [
        ('premiumD', WINDOW, '主图溢价日轴', intraday_end[5:] if intraday_end else None),
        ('limitupD', WINDOW, '主图涨停日轴', intraday_prev),
        ('auDates', WINDOW, '五虎成功率日期轴', latest[5:] if latest else None),
        ('auSpreadDates', WINDOW, '竞价三指标日期轴', intraday_end[5:] if intraday_end else None),
        ('adjsDates', ADJS_KEEP, 'ADJS柱状图日期轴', latest[5:] if latest else None),
    ]
    for name, want_len, desc, want_last in axes:
        arr = get_arr(s, name)
        ok = arr is not None and len(arr) == want_len and (want_last is None or arr[-1] == want_last)
        if ok and name in ('premiumD', 'limitupD', 'auDates', 'auSpreadDates') and cds:
            all_md = [d[5:] for d in cds]
            j = max([i for i, x in enumerate(all_md) if x == want_last], default=-1)
            want_slice = all_md[j - want_len + 1:j + 1] if j >= want_len - 1 else None
            ok = arr == want_slice
        check(ok, '日期轴', '%s: 长度=%s/%s 末日=%s (应=%s)%s' %
              (desc, len(arr) if arr else '缺失', want_len,
               arr[-1] if arr else '—', want_last or '—',
               '' if ok else ' [非连续交易日或缺日]'))
    # 盘前两张可提前定值的卡片必须同步到同一交易日
    pm_arr, au_arr = get_arr(s, 'premiumD'), get_arr(s, 'auSpreadDates')
    check(pm_arr is not None and au_arr is not None and pm_arr == au_arr,
          '日期轴', '溢价卡与竞价卡日期轴同步 (溢价卡=%s / 竞价卡=%s)' %
                (pm_arr[-1] if pm_arr else '缺失', au_arr[-1] if au_arr else '缺失'))

    # 3) 各数值数组长度与空值
    series = ['med', 'std', 'ns', 'sealRate', 'auRate', 'boardR1', 'boardR2',
              'promo12', 'promo23', 'auSpread', 'auSpreadMed', 'auSpreadStd']
    for name in series:
        arr = get_arr(s, name)
        n_null = sum(1 for x in arr if x is None) if arr else 0
        ok = arr is not None and len(arr) == WINDOW and n_null == 0
        check(ok, '数值列', '%s: 长度=%s/%s 空值=%d' % (name, len(arr) if arr else '缺失', WINDOW, n_null))
    # boardR3 允许 null(当日无2进3样本)
    arr = get_arr(s, 'boardR3')
    check(arr is not None and len(arr) == WINDOW,
          '数值列', 'boardR3: 长度=%s/%s (允许null)' % (len(arr) if arr else '缺失', WINDOW))
    arr = get_arr(s, 'adjsVals')
    check(arr is not None and len(arr) == ADJS_KEEP and all(x is not None for x in arr),
          '数值列', 'adjsVals: 长度=%s/%s 空值=%d' %
          (len(arr) if arr else '缺失', ADJS_KEEP, sum(1 for x in arr if x is None) if arr else 0))

    # 4) 出手条件十项 + 徽章 + 标题
    rows = re.findall(r'<div[^>]*class="shoot-row"[^>]*>.*?</div>', s, re.S)
    marks = [re.search(r'class="shoot-check[^"]*">([^<]+)<', r) for r in rows]
    marks = [m.group(1) for m in marks if m]
    n_tick = marks.count('✓')
    bm = re.search(r'class="shoot-badge">(\d+)\s*/\s*(\d+)<', s)
    badge_ok = bm and int(bm.group(1)) == n_tick and int(bm.group(2)) == 10
    check(len(rows) == 10, '出手条件', '条件行数=%s/10' % len(rows))
    check(badge_ok, '出手条件',
          '徽章=%s 实际打勾=%d/10' % (bm.group(0) if bm else '缺失', n_tick))
    title_m = re.search(r'<div[^>]*data-page-node-id="5A9G2OCrgDQh8QbPCiz6Ws"[^>]*>(.*?)</div>', s, re.S)
    want_title = '出击' if n_tick >= 5 else '9要素'
    check(title_m is not None and want_title in title_m.group(1), '出手条件',
          '标题=%s (应=%s)' % (re.sub(r'<[^>]+>', '', title_m.group(1)) if title_m else '缺失', want_title))
    check('十项要素对照' in s, '出手条件', '副标题「十项要素对照」')

    # 5) 外部数据源新鲜度
    check(latest is not None and adj_dates[-1] >= latest, '外部数据',
          'ADJS原始表末日=%s (最新交易日=%s)' % (adj_dates[-1] if adj_dates else '—', latest or '—'))
    try:
        nd = json.load(open('nasdaq_raw.json', encoding='utf-8'))
        nd_rows = nd.get('data', {}).get('rows', nd.get('rows', []))
        nd_last = nd_rows[-1][0][:10] if nd_rows else '—'
        # 纳指与A股有时差: 最新美股日应 >= A股最新交易日的前一自然日
        ok_nd = bool(nd_rows) and (latest is None or nd_last >= (
            datetime.strptime(latest, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d'))
        check(ok_nd, '外部数据', '纳指日K末日=%s 条数=%d %s' %
              (nd_last, len(nd_rows), '新鲜' if ok_nd else '滞后'))
    except Exception as e:
        check(False, '外部数据', '纳指日K读取失败: %s' % e)
    for name in ('udUp', 'udDown'):
        arr = get_arr(s, name)
        check(arr is not None and len(arr) == ADJS_KEEP and all(x is not None for x in arr),
              '数值列', '%s: 长度=%s/%s 空值=%d' %
              (name, len(arr) if arr else '缺失', ADJS_KEEP,
               sum(1 for x in arr if x is None) if arr else 0))
    if latest:
        check(bool(glob.glob('pool_%s*.json' % latest[5:])), '外部数据', '%s 涨停池文件' % latest)
        check(bool(glob.glob('break_%s*.json' % latest[5:])), '外部数据', '%s 炸板池文件' % latest)
        check(bool(glob.glob('down_%s*.json' % latest[5:])), '外部数据', '%s 跌停池文件' % latest)
        # 竞价卡与五虎卡涨停标记
        check('var auDetail = ' in s or 'var auTripleRows = ' in s, '数据完整性', '竞价明细/悬浮窗数据')

    # 输出
    bad = [(ok, cat, msg) for ok, cat, msg in results if not ok]
    if not QUIET or bad:
        print('=== 每日完整性校验 ===')
        for ok, cat, msg in results:
            print('  %s [%s] %s' % ('✓' if ok else '✗', cat, msg))
        if bad:
            print('✗ 共 %d 项异常: %s' % (len(bad), '; '.join(m for _, _, m in bad)))
        else:
            print('✓ 全部通过: %d 项 (最新交易日 %s)' % (len(results), latest or '—'))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
