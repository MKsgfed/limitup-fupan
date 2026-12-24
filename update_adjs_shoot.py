# -*- coding: utf-8 -*-
"""
ADJS 涨跌家数(卡片0) + 出手条件十项(1号卡) · 每日收盘自动更新
=========================================================
用法:
  python update_adjs_shoot.py                    # 用现有adj_raw.csv + nasdaq_raw.json刷新网页
  python update_adjs_shoot.py --ingest <json>     # 先把iFinD新拉的数据并入adjs_raw.csv再刷新
  python update_adjs_shoot.py --check             # 仅检查输入与最新日期, 不改文件

输入文件:
  adjs_raw.csv      iFinD「A股涨跌家数统计」历史表(UTF-8-SIG, 表头见文件首行)
  adjs_latest.json  [可选]本次iFinD新拉行, 字段名同CSV表头; --ingest 时合并去重
  nasdaq_raw.json   Wind get_index_kline(IXIC.GI) 返回的 {"rows": [[TIME, OPEN, MATCH, ...], ...]}

出手条件口径(十项, 前两项在最上方):
  以网页最新溢价日 T+1 为「出手日」, 前一交易日 T 为「昨日」:
    ① 炸板率 >= 40%                     (100 - sealRate[-1], 最新交易日)
    ② 五虎成功率 <= 40%                 (auRate[-1], 最新交易日)
    ③ 昨日 ADJS < -1000                 (iFinD 沪市上涨-沪市下跌, 最新交易日 T+1)
    ④ 昨日大盘收阴                      (iFinD 沪市_上综指涨跌幅(%) < 0, 最新交易日 T+1)
    ⑤ 正章减少                          (今日涨停数 < 昨日, 仅剔除ST, 其余板块全计入)
    ⑥ 连板标的减少                      (T+1日主板非ST >=2连板数 < T日)
    ⑦ 中位数低于昨日                    (卡片3 med[-1] < med[-2])
    ⑧ 标准差大于昨日                    (卡片3 std[-1] > std[-2])
    ⑨ 极差大于昨日                      (竞价卡 auSpread[-1] > auSpread[-2])
    ⑩ 昨日纳斯达克跌幅 > 2%             (T日对应的美股收盘涨跌幅 < -2%)
"""
import sys, os, csv, json, glob, re, ast, shutil
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
HTML = 'limitup_premium_trend.html'
ADJS_CSV = 'adjs_raw.csv'
ADJS_JSON = 'adjs_series.json'
NASDAQ_JSON = 'nasdaq_raw.json'
KEEP_ADJS = 50          # ADJS 柱状图保留交易日数
MB_PREFIX = ('600', '601', '603', '605', '000', '001', '002', '003')


def log(*a):
    print('[%s]' % datetime.now(TZ).strftime('%H:%M:%S'), *a, flush=True)


def read_arr(s, name):
    m = re.search(r'var %s = (\[.*?\]);' % name, s, re.S)
    if not m:
        raise RuntimeError('网页中找不到数组 %s' % name)
    return ast.literal_eval(m.group(1))


# ---------- 输入: ADJS ----------
def load_adjs_raw():
    if not os.path.isfile(ADJS_CSV):
        raise RuntimeError('缺少 %s' % ADJS_CSV)
    with open(ADJS_CSV, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    out = {}
    for r in rows:
        dt = (r.get('日期') or '').strip()
        if not re.match(r'^\d{4}-\d{2}-\d{2}$', dt):
            continue
        try:
            out[dt] = dict(
                up=int(float(r['沪市_上涨'])),
                down=int(float(r['沪市_下跌'])),
                adjs=int(float(r['沪市_上涨'])) - int(float(r['沪市_下跌'])),
                sh_chg=float(r['沪市_上综指涨跌幅(%)']),
            )
        except (KeyError, ValueError):
            continue
    return out


def ingest(path):
    """把本次 iFinD 新拉的行并入 adjs_raw.csv (按日期去重, 保留全部历史)"""
    with open(path, encoding='utf-8') as f:
        new_rows = json.load(f)
    if isinstance(new_rows, dict):
        new_rows = new_rows.get('rows', new_rows.get('data', []))
    with open(ADJS_CSV, encoding='utf-8-sig', newline='') as f:
        rd = csv.DictReader(f)
        fields = rd.fieldnames
        old = list(rd)
    by_date = {r['日期'].strip(): r for r in old if r.get('日期')}
    added = 0
    for r in new_rows:
        dt = (r.get('日期') or '').strip()
        if not re.match(r'^\d{4}-\d{2}-\d{2}$', dt):
            continue
        clean = {k: r.get(k, '') for k in fields}
        clean['日期'] = dt
        if dt not in by_date or by_date[dt] != clean:
            added += 1
        by_date[dt] = clean
    merged = [by_date[k] for k in sorted(by_date, reverse=True)]
    tmp = ADJS_CSV + '.tmp'
    with open(tmp, 'w', encoding='utf-8-sig', newline='') as f:
        wr = csv.DictWriter(f, fieldnames=fields)
        wr.writeheader()
        wr.writerows(merged)
    os.replace(tmp, ADJS_CSV)
    log('已并入 iFinD 涨跌家数: %d 行更新, 共 %d 行 (%s ~ %s)' %
        (added, len(merged), merged[-1]['日期'], merged[0]['日期']))


# ---------- 输入: 纳指 ----------
def nasdaq_chg_on_or_before(day):
    """取 <= 美股日期 day 的最后一个交易日的收盘涨跌幅(%)"""
    if not os.path.isfile(NASDAQ_JSON):
        return None
    try:
        d = json.load(open(NASDAQ_JSON, encoding='utf-8'))
        rows = d.get('data', {}).get('rows', d.get('rows', []))
        seq = []
        for r in rows:
            dt = (r[0] or '')[:10]
            try:
                close = float(r[2])
            except (TypeError, ValueError):
                continue
            if re.match(r'^\d{4}-\d{2}-\d{2}$', dt):
                seq.append((dt, close))
        seq.sort()
        cand = [i for i, (dt, _) in enumerate(seq) if dt <= day]
        if not cand or cand[-1] == 0:
            return None
        i = cand[-1]
        return (seq[i][1] / seq[i - 1][1] - 1) * 100
    except Exception as e:
        log('  ⚠ 纳指数据解析失败: %s' % e)
        return None


# ---------- 连板标的数 ----------
def load_pool_mmdd(mmdd):
    items = []
    for f in glob.glob('pool_%s*.json' % mmdd):
        try:
            items += json.load(open(f, encoding='utf-8'))['data']['item']
        except Exception:
            pass
    seen = set()
    out = []
    for x in items:
        code = x.get('ticker', '')
        if code in seen:
            continue
        seen.add(code)
        if 'ST' in (x.get('name') or '').upper():
            continue
        if not code.startswith(MB_PREFIX):
            continue
        out.append(x)
    return out


def twoplus_count(mmdd):
    return sum(1 for x in load_pool_mmdd(mmdd) if (x.get('continue_day_cnt') or 0) >= 2)


def limitup_count(mmdd):
    """全部涨停数：仅剔除 ST, 主板/创业/科创/北交全计入"""
    items = []
    for f in glob.glob('pool_%s*.json' % mmdd):
        try:
            items += json.load(open(f, encoding='utf-8'))['data']['item']
        except Exception:
            pass
    seen = set()
    n = 0
    for x in items:
        code = x.get('thscode', '')
        if code in seen:
            continue
        seen.add(code)
        if 'ST' in (x.get('name') or '').upper():
            continue
        n += 1
    return n


# ---------- 生成 ----------
def build_adjs_series(raw):
    full_dates = sorted(raw.keys())
    dates = full_dates[-KEEP_ADJS:]
    vals = [raw[d]['adjs'] for d in dates]
    # 当日 ADJS < -1000(极冰) 即在柱状图下方标「出击」
    signals = [dates[i][5:] for i in range(len(dates)) if vals[i] < -1000]
    return [d[5:] for d in dates], vals, signals, full_dates


def shoot_row(ok, label, val):
    if ok is None:   # 纯展示行, 不计入九项判定
        cls, mark = 'shoot-check shoot-na', '·'
    else:
        cls, mark = ('shoot-check', '✓') if ok else ('shoot-check shoot-x', '✗')
    return ('<div class="shoot-row"><span class="%s">%s</span>'
            '<span class="shoot-label">%s</span>'
            '<span class="shoot-val">%s</span></div>') % (cls, mark, label, val)


def build_shoot(s, adjs_dates, adjs_vals, full_dates, raw):
    premium = read_arr(s, 'premiumD')
    med = read_arr(s, 'med')
    std = read_arr(s, 'std')
    spread = read_arr(s, 'auSpread')
    seal_rate = read_arr(s, 'sealRate')
    au_rate = read_arr(s, 'auRate')
    if len(premium) < 2 or len(med) < 2 or len(std) < 2 or len(spread) < 2:
        raise RuntimeError('主图/竞价卡数组不足2日, 无法计算出手条件')
    if not seal_rate or not au_rate:
        raise RuntimeError('封板率/五虎成功率数组为空, 无法计算出手条件')
    today, prev = premium[-1], premium[-2]
    by_md = {d[5:]: d for d in full_dates}
    full_today, full_prev = by_md.get(today), by_md.get(prev)
    if not full_prev:
        raise RuntimeError('ADJS 数据未覆盖 %s' % prev)

    # ①②按用户口径取最新交易日(出手日)的 ADJS 与上证涨跌幅, 与柱状图最新日一致
    if not full_today:
        log('  ⚠ ADJS 原始表未覆盖最新交易日 %s, ①②将沿用 %s 的数据(数据滞后!)' % (today, full_prev))
    latest_day = full_today or full_prev
    adjs_ref = raw[latest_day]['adjs']
    sh_chg = raw[latest_day]['sh_chg']
    tp_today = twoplus_count(today)
    tp_prev = twoplus_count(prev)
    lu_today = limitup_count(today)
    lu_prev = limitup_count(prev)
    nd_prev = nasdaq_chg_on_or_before(full_prev) if full_prev else None

    break_rate = 100 - seal_rate[-1]
    wuhu = au_rate[-1]
    checks = [
        (break_rate >= 40, '炸板率≥40%', '%.2f%%' % break_rate),
        (wuhu <= 40, '五虎成功率≤40%', '%.2f%%' % wuhu),
        (adjs_ref < -1000, 'ADJS 小于 −1000', str(adjs_ref)),
        (sh_chg < 0, '大盘收阴', '%.2f%% %s' % (sh_chg, '阴' if sh_chg < 0 else '阳')),
        (lu_today < lu_prev, '正章减少', '今日 %d / 昨日 %d 只' % (lu_today, lu_prev)),
        (tp_today < tp_prev, '连板标的减少', '今日 %d / 昨日 %d 只' % (tp_today, tp_prev)),
        (med[-1] < med[-2], '中位数（涨幅第3）低于昨日', '%.2f%% / 昨 %.2f%%' % (med[-1], med[-2])),
        (std[-1] > std[-2], '标准差大于昨日', '%.2f / 昨 %.2f' % (std[-1], std[-2])),
        (spread[-1] > spread[-2], '极差大于昨日', '%.2f / 昨 %.2f' % (spread[-1], spread[-2])),
        (nd_prev is not None and nd_prev < -2, '昨日纳斯达克跌幅大于 2%',
         ('%+.2f%% %s' % (nd_prev, '跌' if nd_prev < 0 else '涨')) if nd_prev is not None else '数据缺失'),
    ]
    score = sum(1 for c in checks if c[0] is True)
    return score, today, prev, tp_today, tp_prev, checks, nd_prev


def replace_html(s, adjs_dates, adjs_vals, adjs_signals, score, checks, today, prev, tp_today, tp_prev):
    # 1) ADJS 三个数组
    for name, val in (('adjsDates', json.dumps(adjs_dates, ensure_ascii=False)),
                      ('adjsVals', json.dumps(adjs_vals)),
                      ('adjsSignals', json.dumps(adjs_signals, ensure_ascii=False))):
        s, n = re.subn(r'var %s = \[.*?\];' % name, 'var %s = %s;' % (name, val),
                       s, count=1, flags=re.S)
        if n != 1:
            raise RuntimeError('替换 %s 失败' % name)

    # 2) 出手条件 badge + 副标题(兼容预览面板注入的 data-page-node-id 属性)
    s, n = re.subn(r'(<span[^>]*class="shoot-badge"[^>]*>)\d+ / \d+(</span>)',
                   lambda m: m.group(1) + ('%d / 10' % score) + m.group(2), s, count=1)
    if n != 1:
        raise RuntimeError('找不到出手条件徽章')
    s = re.sub(r'(<span[^>]*class="shoot-sub"[^>]*>)[^<]*要素对照(</span>)',
               lambda m: m.group(1) + '十项要素对照' + m.group(2), s, count=1)
    # 3) 条件行(兼容旧7行->新9行及 data-page-node-id 属性, 固定10空格缩进幂等;
    #    兼容 2026-12-24 两列 shoot-cols 布局)
    sc = re.search(r'<div[^>]*class="shoot-cols"[^>]*>', s)
    if sc:
        depth, j = 0, None
        for t in re.finditer(r'<div\b|</div>', s[sc.start():]):
            depth += 1 if t.group(0) == '<div' else -1
            if depth == 0:
                j = sc.start() + t.end()
                break
        if j is None:
            raise RuntimeError('shoot-cols 结构不完整')
        left = '\n'.join('          ' + shoot_row(*c) for c in checks[:5]) + '\n'
        right = '\n'.join('          ' + shoot_row(*c) for c in checks[5:]) + '\n'
        block = ('          <div class="shoot-cols">\n'
                 '            <div class="shoot-col">\n' + left +
                 '            </div>\n'
                 '            <div class="shoot-col">\n' + right +
                 '            </div>\n'
                 '          </div>')
        s = s[:sc.start()] + block + s[j:]
    else:
        pat = re.compile(r'(?:[ \t]*<div[^>]*class="shoot-row"[^>]*>.*?</div>[ \t]*\r?\n)+')
        m = pat.search(s)
        if not m:
            raise RuntimeError('找不到出手条件行')
        rows_html = '\n'.join('          ' + shoot_row(*c) for c in checks) + '\n'
        s = s[:m.start()] + rows_html + s[m.end():]

    # 2b) 1号卡顶部标题：打勾数 >= 5 时显示「出击」, 否则「9要素」
    title_html = '<span class="shoot-signal">出击</span>' if score >= 5 else '9要素'
    s, n = re.subn(r'(<div[^>]*class="sec-title"[^>]*style="font-weight:700">).*?(</div>)',
                   lambda m: m.group(1) + title_html + m.group(2), s, count=1, flags=re.S)
    if n != 1:
        raise RuntimeError('找不到1号卡顶部标题')

    # 3) 两连板及以上个股数小卡
    bpat = re.compile(
        r'(<div[^>]*class="board-row"[^>]*><span[^>]*>昨日\()\d{2}-\d{2}(\)</span><b[^>]*>)\d+( 只</b></div>\s*'
        r'<div[^>]*class="board-row"[^>]*><span[^>]*>今日\()\d{2}-\d{2}(\)</span><b[^>]*class="red"[^>]*>)\d+( 只</b></div>)', re.S)
    bm = bpat.search(s)
    if bm:
        # 两连板小卡存在则同步(2026-12-24 布局改版后该 KPI 卡已按批注移除, 缺省跳过)
        repl = (bm.group(1) + prev + bm.group(2) + str(tp_prev) + bm.group(3) +
                today + bm.group(4) + str(tp_today) + bm.group(5))
        s = s[:bm.start()] + repl + s[bm.end():]
    return s


def main():
    args = sys.argv[1:]
    if '--ingest' in args:
        i = args.index('--ingest')
        if i + 1 >= len(args):
            raise RuntimeError('--ingest 需要指定 JSON 路径')
        ingest_path = args[i + 1]
        if os.path.isfile(ingest_path):
            ingest(ingest_path)
        else:
            log('  ⚠ 未找到新拉数据 %s, 沿用现有 adjs_raw.csv' % ingest_path)

    raw = load_adjs_raw()
    if not raw:
        raise RuntimeError('adjs_raw.csv 无有效数据')
    adjs_dates, adjs_vals, adjs_signals, full_dates = build_adjs_series(raw)
    s = open(HTML, encoding='utf-8').read()
    score, today, prev, tp_today, tp_prev, checks, nd_prev = \
        build_shoot(s, adjs_dates, adjs_vals, full_dates, raw)

    log('ADJS: %s ~ %s (%d日), 最新=%+d | 信号=%d' %
        (adjs_dates[0], adjs_dates[-1], len(adjs_dates), adjs_vals[-1], len(adjs_signals)))
    log('出手日=%s 昨日=%s | 徽章=%d / 10 | 两连板=%d(昨%d) | 纳指昨夜=%s' %
        (today, prev, score, tp_today, tp_prev,
         ('%+.2f%%' % nd_prev) if nd_prev is not None else '缺失'))
    for ok, label, val in checks:
        log('  %s %s : %s' % ('·' if ok is None else ('✓' if ok else '✗'), label, val))

    if '--check' in args:
        return 0

    new_s = replace_html(s, adjs_dates, adjs_vals, adjs_signals,
                         score, checks, today, prev, tp_today, tp_prev)
    # 校验关键结构
    assert 'var adjsDates = ' in new_s and new_s.count('class="shoot-row"') == 10
    assert re.search(r'class="shoot-badge">%d / 10</span>' % score, new_s)
    if new_s == s:
        log('✓ 网页 ADJS/出手条件已是最新, 无需写入')
        return 0
    json.dump({'dates': adjs_dates, 'adjs': adjs_vals},
              open(ADJS_JSON, 'w', encoding='utf-8'), ensure_ascii=False)
    bak = HTML.replace('.html', '_bak_adjs_%s.html' % datetime.now(TZ).strftime('%Y%m%d_%H%M%S'))
    shutil.copy(HTML, bak)
    open(HTML, 'w', encoding='utf-8').write(new_s)
    log('✓ 网页已更新 ADJS 与出手条件 (备份 %s)' % os.path.basename(bak))

    site_dir = os.path.join(BASE, 'site')
    if os.path.isdir(site_dir):
        shutil.copy(HTML, os.path.join(site_dir, 'index.html'))
        log('✓ 已同步 site/index.html')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        log('✗ 更新失败: %s' % e)
        import traceback
        traceback.print_exc()
        sys.exit(1)
