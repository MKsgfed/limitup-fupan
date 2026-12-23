# -*- coding: utf-8 -*-
"""
竞价三指标 · 盘前(9:25)增量更新
================================
竞价涨幅极差/中位数/标准差 三条曲线基于「昨日>=2连板主板股今日竞价涨幅」，
竞价涨幅(bid_change_ratio)在 9:25 竞价结束时即最终确定，收盘后不再变化，
因此可在 9:25 竞价结束后立即算出当天值并更新网页，无需等收盘。

本脚本在 9:25 后同时更新两张可提前定值的卡片:
  1) 竞价涨幅极差卡: auSpreadDates/auSpread/auSpreadMed/
     auSpreadStd/auSpreadDetail/auTripleRows (昨日>=2连板主板股今日竞价涨幅)
  2) 昨日涨停 中位数和标准差卡: premiumD/limitupD/med/std/ns
     (前一交易日涨停主板股今日开盘溢价, 9:25 开盘价已锁定)
以及 series_40.json，不触碰封板率/五虎成功率/出手条件/ADJS 等收盘类指标
——那些由 16:00 的 daily_update.py 负责。

用法:
  python morning_update.py            # 增量: 有新交易日就同时补算两张卡
  python morning_update.py --check    # 只检查是否有新交易日
  python morning_update.py --align    # 16:00 收盘任务调用: 竞价卡窗口对齐五虎卡
  python morning_update.py --force YYYY-MM-DD   # 调试: 用指定日期重算当天(需本地已有竞价文件)

数据源: 同花顺CLI 竞价异动(bid_volume/bid_change_ratio)、行情快照
        (market snapshot 的 open_price/prev_price) + Wind自由流通股本
"""
import sys, os, json, glob, re, shutil, statistics, subprocess, ast
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)

HTML = 'limitup_premium_trend.html'
WINDOW = 40
CLI = shutil.which('hithink-finance') or 'hithink-finance'


def log(*a):
    print('[%s]' % datetime.now(TZ).strftime('%H:%M:%S'), *a, flush=True)


def bj(ms):
    return datetime.fromtimestamp(ms / 1000, TZ).strftime('%Y-%m-%d')


def ms_of(dstr):
    y, m, d = map(int, dstr.split('-'))
    return int(datetime(y, m, d, tzinfo=TZ).timestamp() * 1000)


def md(dstr):
    return dstr[5:]


def run_cli(args, output=None):
    cmd = [CLI] + args + ['--format', 'json']
    if output:
        cmd += ['--output', output, '--file-format', 'json']
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError('CLI失败: %s | %s' % (' '.join(cmd), r.stderr[:300]))
    if output:
        return json.load(open(output, encoding='utf-8'))
    return json.loads(r.stdout)


def get_calendar():
    # 云端无本地同花顺 CLI：直接读取由纯公网页回写的 cal_probe.json
    if shutil.which('hithink-finance') is None:
        d = json.load(open('cal_probe.json', encoding='utf-8'))
        return [bj(b['date_ms']) for b in d['data']['item']]
    try:
        d = run_cli(['market', 'calendar'], output='cal_probe.json')
        return [bj(b['date_ms']) for b in d['data']['item']]
    except Exception as e:
        log('  ⚠ CLI 日历不可用(%s)，回退 cal_probe.json' % str(e)[:120])
        d = json.load(open('cal_probe.json', encoding='utf-8'))
        return [bj(b['date_ms']) for b in d['data']['item']]


def load_pool(d):
    items = []
    for f in glob.glob('pool_%s*.json' % d):
        try:
            items += json.load(open(f, encoding='utf-8'))['data']['item']
        except Exception:
            pass
    seen = set(); out = []
    for x in items:
        if x['thscode'] in seen: continue
        seen.add(x['thscode']); out.append(x)
    return out


def is_mainboard(t, name):
    if 'ST' in name.upper(): return False
    if t.startswith(('300', '301', '688', '43', '83', '87', '92')): return False
    return t.startswith(('600', '601', '603', '605', '000', '001', '002', '003'))


def load_free_share():
    """开盘啦实际流通股本(股): 实际流通市值 ÷ 当日收盘价, 替代 wind_free_share.json"""
    from _shadow_kpl_fetch import ensure_cache
    cache = ensure_cache()
    out = {}
    for obj in cache.values():
        for ticker, v in obj.get('stocks', {}).items():
            if v.get('ff_kpl'):
                code = ticker + ('.SH' if ticker[0] == '6' else '.SZ')
                out[code] = float(v['ff_kpl'])
    return out


def get_twoplus_codes(D, prev_d):
    """昨日>=2连板主板股代码(优先读 daily_twoplus_codes.txt, 否则从昨日涨停池算)"""
    codes = set()
    for line in open('daily_twoplus_codes.txt', encoding='utf-8'):
        p = line.rstrip('\n').split(' ', 2)
        if len(p) >= 3 and p[0] == md(D):
            codes = {c for c in p[2].split(',') if c}
            break
    if not codes:
        for x in load_pool(md(prev_d)):
            if is_mainboard(x['ticker'], x['name']) and (x.get('continue_day_cnt') or 0) >= 2:
                codes.add(x['thscode'])
    return sorted(codes)


def fetch_auction(D, codes):
    """拉当日竞价异动, 落盘 auction2_MM-DD_b1.json, 返回 item 列表"""
    d = md(D)
    items = []
    if not codes:
        return items
    for i in range(0, len(codes), 30):
        batch = ','.join(codes[i:i + 30])
        b = i // 30 + 1
        try:
            data = run_cli(['special', 'auction-opportunities', '--date', D,
                            '--thscodes', batch, '--size', '20'],
                           output='auction2_%s_b%d.json' % (d, b))
            items += data['data']['item']
        except Exception as e:
            log('  竞价批次%d失败: %s' % (b, str(e)[:120]))
    return items


def load_auction_cached(D):
    """读本地已缓存的当日竞价异动(所有分页), ticker -> item"""
    d = md(D)
    out = {}
    for pat in ('auction2_%s_b*.json' % d, 'auction_%s_p*.json' % d, 'auction_%s_b*.json' % d):
        for f in glob.glob(pat):
            try:
                for x in json.load(open(f, encoding='utf-8'))['data']['item']:
                    out[x['thscode']] = x
            except Exception:
                pass
    return out


def calc_day_metrics(D, prev_d, free):
    """算交易日 D 的竞价三指标 + 明细。返回 dict 或 None(数据不足)"""
    codes = get_twoplus_codes(D, prev_d)
    auct = load_auction_cached(D)
    if not auct:
        # 尝试实时/历史拉取
        auct_items = fetch_auction(D, codes)
        for x in auct_items:
            auct[x['thscode']] = x
    cand = []
    for c in codes:
        a = auct.get(c)
        if not a: continue
        sh = free.get(c)
        bv = a.get('bid_volume') or 0
        if not sh or bv <= 0: continue
        turn = bv / sh * 100
        gain = round((a.get('bid_change_ratio') or 0) * 100, 2)
        cand.append({'code': c, 'ticker': a['ticker'], 'name': a['name'],
                     'board': None, 'turn': round(turn, 2), 'gain': gain})
    if not cand:
        return None
    cand.sort(key=lambda x: -x['turn'])
    top5 = cand[:5]
    # 连板数(昨日涨停池)
    board_map = {x['thscode']: x.get('continue_day_cnt') for x in load_pool(md(prev_d))}
    for x in top5:
        x['board'] = board_map.get(x['code']) or 0
    gains = [x['gain'] for x in top5]
    spread = round(max(gains) - min(gains), 2)
    median = round(statistics.median(gains), 2)
    std = round(statistics.pstdev(gains), 2)
    detail = '、'.join('%s %s%%' % (x['name'], x['gain']) for x in top5)
    triple = [[x['name'], str(x['board']), '%.2f' % x['turn'], '%.2f' % x['gain'], ''] for x in top5]
    return {'date': md(D), 'spread': spread, 'median': median, 'std': std,
            'detail': detail, 'triple': triple}


# ---------- 网页数组读写 ----------
def get_arr(name, html=None):
    s = html if html is not None else open(HTML, encoding='utf-8').read()
    m = re.search(r'var %s = (\[[\s\S]*?\]);' % name, s, re.S)
    if not m:
        raise RuntimeError('网页找不到 %s' % name)
    return ast.literal_eval(m.group(1))  # 兼容单引号(日期数组)与双引号(JSON)


def build_mark_map():
    """从 auDetail 提取 {日期: {名字: 涨停标记}}"""
    detail = get_arr('auDetail')
    marks = {}
    for row in detail:
        date = row[0]
        mmap = {}
        for seg in row[2].split(' | '):
            mm = re.search(r'(\S+?)\(\d+板\)\s+[\d.]+%([✓✗])', seg)
            if not mm:
                mm = re.search(r'(\S+?)\s+[\d.]+%([✓✗])', seg)
            if mm:
                mmap[mm.group(1)] = mm.group(2)
        marks[date] = mmap
    return marks


def align_to_au_dates():
    """16:00 收盘更新后调用: 让竞价卡窗口与五虎卡对齐, 并回填涨停标记。
    - 窗口对齐: 若竞价卡缺某些日期(9:25未跑), 从本地竞价缓存补算
    - 涨停标记: 用最新 auDetail 的 ✓/✗ 回填 auTripleRows 第5列
    """
    au_dates = get_arr('auDates')
    spread_dates = get_arr('auSpreadDates')
    html = open(HTML, encoding='utf-8').read()
    free = load_free_share()
    cal = get_calendar()
    prev_of = {cal[i]: cal[i - 1] for i in range(1, len(cal))}

    # 1) 窗口对齐: 按 au_dates 重建竞价卡全部数组
    need = [d for d in au_dates if d not in spread_dates]
    if need or au_dates != spread_dates:
        log('竞价卡窗口对齐: 目标 %s~%s, 当前 %s~%s, 需补 %d 天' %
            (au_dates[0], au_dates[-1], spread_dates[0], spread_dates[-1], len(need)))
        # 已有数据按日期索引
        exist = {d: (get_arr('auSpread', html)[i], get_arr('auSpreadMed', html)[i],
                     get_arr('auSpreadStd', html)[i], get_arr('auSpreadDetail', html)[i],
                     get_arr('auTripleRows', html)[i])
                 for i, d in enumerate(spread_dates)}
        full_dates = [d for d in au_dates if d in cal or True]  # 保留全部
        sp_s, med_s, std_s, det_s, tri_s = [], [], [], [], []
        for d in au_dates:
            if d in exist:
                sp, me, st, de, tr = exist[d]
            else:
                full = next((x for x in cal if x[5:] == d), None)
                if not full:
                    log('  ⚠ 日历找不到 %s, 跳过' % d); continue
                prev = prev_of.get(full)
                m = calc_day_metrics(full, prev, free)
                if not m:
                    log('  ⚠ %s 竞价数据不足, 跳过' % d); continue
                sp, me, st, de, tr = m['spread'], m['median'], m['std'], m['detail'], m['triple']
            sp_s.append(sp); med_s.append(me); std_s.append(st)
            det_s.append(de); tri_s.append(tr)
        # 写入(用对齐后的日期轴)
        html = replace_arr(html, 'auSpreadDates', au_dates, quoted=True)
        html = replace_arr(html, 'auSpread', sp_s)
        html = replace_arr(html, 'auSpreadMed', med_s)
        html = replace_arr(html, 'auSpreadStd', std_s)
        html = replace_arr(html, 'auSpreadDetail', det_s)
        html = replace_arr(html, 'auTripleRows', tri_s)
        log('  窗口已对齐为 %d 日' % len(au_dates))

    # 2) 回填涨停标记
    marks = build_mark_map()
    triple = get_arr('auTripleRows', html)
    dates = get_arr('auSpreadDates', html)
    filled = 0
    for i, d in enumerate(dates):
        mmap = marks.get(d, {})
        for j, row in enumerate(triple[i]):
            name = row[0]
            if name in mmap and row[4] != mmap[name]:
                triple[i][j][4] = mmap[name]
                filled += 1
    if filled:
        html = replace_arr(html, 'auTripleRows', triple)
        log('  涨停标记已回填 %d 处' % filled)

    open(HTML, 'w', encoding='utf-8').write(html)
    sync_site()
    log('✓ 竞价卡对齐完成: 窗口 %s~%s (%d 日)' % (dates[0], dates[-1], len(dates)))
    return 0


def replace_arr(html, name, val, quoted=False):
    if quoted:
        v = '[' + ','.join("'%s'" % x for x in val) + ']'
    else:
        v = json.dumps(val, ensure_ascii=False, separators=(',', ':'))
    html, n = re.subn(r'var %s = \[[\s\S]*?\];' % name, 'var %s = %s;' % (name, v),
                      html, count=1, flags=re.S)
    if n != 1:
        raise RuntimeError('%s 替换%d次' % (name, n))
    return html


def apply_metrics(html, metrics):
    """把当天指标追加到竞价卡数组并滚动40日; 若该日已存在则跳过"""
    dates = get_arr('auSpreadDates')
    if metrics['date'] in dates:
        return html, False  # 已存在
    spread = get_arr('auSpread')
    med = get_arr('auSpreadMed')
    std = get_arr('auSpreadStd')
    detail = get_arr('auSpreadDetail')
    triple = get_arr('auTripleRows')
    dates.append(metrics['date']); spread.append(metrics['spread'])
    med.append(metrics['median']); std.append(metrics['std'])
    detail.append(metrics['detail']); triple.append(metrics['triple'])
    # 滚动
    for arr in (dates, spread, med, std, detail, triple):
        del arr[:-WINDOW]
    html = replace_arr(html, 'auSpreadDates', dates, quoted=True)
    html = replace_arr(html, 'auSpread', spread)
    html = replace_arr(html, 'auSpreadMed', med)
    html = replace_arr(html, 'auSpreadStd', std)
    html = replace_arr(html, 'auSpreadDetail', detail)
    html = replace_arr(html, 'auTripleRows', triple)
    return html, True


def is_mainboard(t, name):
    if 'ST' in name.upper(): return False
    if t.startswith(('300', '301', '688', '43', '83', '87', '92')): return False
    return t.startswith(('600', '601', '603', '605', '000', '001', '002', '003'))


def load_limitup_pool(d):
    """涨停日 d(MM-DD) 的主板涨停股(去重)"""
    items, seen = [], set()
    for f in glob.glob('pool_%s*.json' % d):
        try:
            items += json.load(open(f, encoding='utf-8'))['data']['item']
        except Exception:
            pass
    out = []
    for x in items:
        if x['thscode'] in seen: continue
        seen.add(x['thscode'])
        if is_mainboard(x['ticker'], x['name']):
            out.append(x)
    return out


def calc_premium_metrics(D, T):
    """「昨日涨停 中位数和标准差」卡片的当日点:
    前一交易日 T 涨停主板股在 D 日的开盘溢价 (open_D / close_T - 1)*100。
    9:25 后开盘价已锁定, 用 market snapshot 的 open_price/prev_price,
    口径与 recalc_core.py 的 history-batch 完全一致。
    """
    import time
    d, t = md(D), md(T)
    pool = load_limitup_pool(t)
    if not pool:
        log('  ✗ %s 主板涨停池为空' % t)
        return None
    codes = [x['thscode'] for x in pool]
    quotes = {}
    for i in range(0, len(codes), 50):
        batch = ','.join(codes[i:i + 50])
        last = None
        for attempt in range(3):
            try:
                resp = run_cli(['market', 'snapshot', '--thscodes', batch, '--limit', '100'])
                for q in resp['data']['item']:
                    quotes[q['thscode']] = q
                last = None
                break
            except Exception as e:
                last = str(e)[:120]
                log('  快照批次%d第%d次失败: %s' % (i // 50 + 1, attempt + 1, last))
                time.sleep(2)
        if last:
            log('  ✗ 快照批次%d连续失败: %s' % (i // 50 + 1, last))
            return None
    pcts = []
    mismatch = 0
    for x in pool:
        q = quotes.get(x['thscode'])
        if not q: continue
        op, prev = q.get('open_price'), q.get('prev_price')
        if not op or not prev or op <= 0 or prev <= 0: continue
        if x.get('last_price') and abs(prev - x['last_price']) > 0.02:
            mismatch += 1
        pcts.append((op / prev - 1) * 100)
    if len(pcts) < max(5, len(pool) * 0.8):
        log('  ✗ %s 开盘溢价有效样本不足 (%d/%d)' % (d, len(pcts), len(pool)))
        return None
    if mismatch:
        log('  ⚠ %d 只昨收与涨停池收盘价有差异(除权/停牌?), 请留意' % mismatch)
    return {'date': d, 'prev': t, 'median': round(statistics.median(pcts), 4),
            'std': round(statistics.pstdev(pcts), 4), 'n': len(pcts)}


def apply_premium_metrics(html, metrics):
    """把当日溢价点追加到 5 个数组并滚动 40 日; 若该日已存在则跳过"""
    dates = get_arr('premiumD', html)
    if metrics['date'] in dates:
        return html, False
    limitup = get_arr('limitupD', html)
    med = get_arr('med', html)
    std = get_arr('std', html)
    ns = get_arr('ns', html)
    dates.append(metrics['date']); limitup.append(metrics['prev'])
    med.append(metrics['median']); std.append(metrics['std']); ns.append(metrics['n'])
    for arr in (dates, limitup, med, std, ns):
        del arr[:-WINDOW]
    html = replace_arr(html, 'premiumD', dates, quoted=True)
    html = replace_arr(html, 'limitupD', limitup, quoted=True)
    html = replace_arr(html, 'med', med)
    html = replace_arr(html, 'std', std)
    html = replace_arr(html, 'ns', ns)
    return html, True


def sync_series_40(D, T, metrics):
    """同步 series_40.json, 保持与 16:00 任务重算口径一致"""
    path = 'series_40.json'
    if not os.path.exists(path):
        return
    try:
        series = json.load(open(path, encoding='utf-8'))
        if any(x.get('T1') == D for x in series):
            return
        series.append({'T': T, 'T1': D, 'n': metrics['n'],
                       'median': metrics['median'], 'pstdev': metrics['std']})
        del series[:-WINDOW]
        json.dump(series, open(path, 'w', encoding='utf-8'),
                  ensure_ascii=False, indent=2)
    except Exception as e:
        log('  ⚠ series_40.json 同步异常: %s' % str(e)[:120])


def sync_site():
    site = os.path.join(BASE, 'site', 'index.html')
    if os.path.isdir(os.path.join(BASE, 'site')):
        shutil.copy(HTML, site)
        log('已同步 site/index.html')


def recalc_latest_auction():
    """用完整自由流通股本缓存原地重算最新交易日竞价卡(不追加、不滚动)。
    用于 Wind 股本补取延迟后修复候选股名单; 涨停标记沿用现有值。
    """
    log('=== 竞价卡原地重算(完整股本缓存) ===')
    cal = get_calendar()
    D, prev_d = cal[-1], cal[-2]
    try:
        from _shadow_kpl_fetch import ensure_cache
        ensure_cache()
    except Exception as e:
        log('  ⚠ Wind 自由流通股本补取异常: %s' % str(e)[:160])
    metrics = calc_day_metrics(D, prev_d, load_free_share())
    if not metrics:
        log('✗ %s 竞价数据不足' % D)
        return 1
    target = metrics['date']
    html = open(HTML, encoding='utf-8').read()
    dates = get_arr('auSpreadDates', html)
    if target not in dates:
        log('✗ 竞价卡尚无 %s, 请先运行常规更新' % target)
        return 1
    i = dates.index(target)
    spread, med, std = (get_arr(k, html) for k in ('auSpread', 'auSpreadMed', 'auSpreadStd'))
    detail, triple = get_arr('auSpreadDetail', html), get_arr('auTripleRows', html)
    old = (spread[i], med[i], std[i], detail[i])
    spread[i], med[i], std[i], detail[i] = (metrics['spread'], metrics['median'],
                                             metrics['std'], metrics['detail'])
    old_marks = [r[4] for r in triple[i]] if triple[i] else []
    new_triple = [list(r) for r in metrics['triple']]
    if len(old_marks) == len(new_triple):
        for j, mk in enumerate(old_marks):
            if mk:
                new_triple[j][4] = mk
    triple[i] = new_triple
    log('%s: 极差 %s->%s 中位数 %s->%s 标准差 %s->%s' %
        (target, old[0], metrics['spread'], old[1], metrics['median'], old[2], metrics['std']))
    for name, val, q in (('auSpread', spread, False), ('auSpreadMed', med, False),
                         ('auSpreadStd', std, False), ('auSpreadDetail', detail, False),
                         ('auTripleRows', triple, False)):
        html = replace_arr(html, name, val, quoted=q)
    bak = HTML.replace('.html', '_bak_recalc_%s.html' % datetime.now(TZ).strftime('%Y%m%d_%H%M%S'))
    shutil.copy(HTML, bak)
    open(HTML, 'w', encoding='utf-8').write(html)
    sync_site()
    log('✓ 竞价卡 %s 已重算: 极差 %s 中位数 %s 标准差 %s (%d只)' %
        (target, metrics['spread'], metrics['median'], metrics['std'], len(new_triple)))
    return 0


def main():
    args = sys.argv[1:]
    check_only = '--check' in args
    if '--align' in args:
        log('=== 竞价卡对齐(收盘后) ===')
        return align_to_au_dates()
    if '--recalc' in args:
        return recalc_latest_auction()
    force_date = None
    if '--force' in args:
        idx = args.index('--force')
        if idx + 1 < len(args) and re.match(r'\d{4}-\d{2}-\d{2}', args[idx + 1]):
            force_date = args[idx + 1]

    log('=== 盘前更新(竞价三指标 + 昨日涨停中位数/标准差) ===')
    cal = get_calendar()
    spread_dates = get_arr('auSpreadDates')
    premium_dates = get_arr('premiumD')
    latest_cal = cal[-1]

    if force_date:
        D = force_date
        prev_d = cal[cal.index(D) - 1]
        log('强制模式: %s (前一日 %s)' % (D, prev_d))
        need_au, need_pm = True, True
    else:
        need_au = latest_cal[5:] not in spread_dates
        need_pm = latest_cal[5:] not in premium_dates
        if not need_au and not need_pm:
            log('✓ 竞价卡与溢价卡均已含 %s, 无需更新' % latest_cal[5:])
            return 0
        if check_only:
            log('检测到新交易日: %s (竞价卡停在 %s / 溢价卡停在 %s)' %
                (latest_cal[5:], spread_dates[-1], premium_dates[-1]))
            return 0
        D = latest_cal
        idx = cal.index(D)
        if idx < 1:
            log('✗ 无法确定前一交易日'); return 1
        prev_d = cal[idx - 1]

    html = open(HTML, encoding='utf-8').read()
    changed_au = changed_pm = False
    au_metrics = pm_metrics = None

    if need_au:
        # 盘前也要补齐全天候选股的自由流通股本, 避免9:26竞价卡与盘后五虎卡名单不一致
        try:
            from fetch_wind_free_share import backfill_missing
            backfill_missing(get_twoplus_codes(D, prev_d))
        except Exception as e:
            log('  ⚠ Wind 自由流通股本自动补取异常: %s' % str(e)[:160])
        free = load_free_share()
        log('计算 %s 竞价三指标(昨日>=2连板股)...' % D)
        au_metrics = calc_day_metrics(D, prev_d, free)
        if not au_metrics:
            log('✗ %s 竞价数据不足, 跳过(可能9:25未到或接口无数据)' % D)
            return 1
        log('结果: 极差 %s 中位数 %s 标准差 %s (前5: %s)' %
            (au_metrics['spread'], au_metrics['median'], au_metrics['std'], au_metrics['detail']))
        if not check_only:
            html, changed_au = apply_metrics(html, au_metrics)

    if need_pm:
        log('计算 %s 昨日涨停开盘溢价(中位数/总体标准差, 涨停日 %s)...' % (D, prev_d))
        pm_metrics = calc_premium_metrics(D, prev_d)
        if not pm_metrics:
            log('✗ %s 开盘溢价数据不足, 不写入不完整数据' % D)
            return 1
        log('结果: 中位数 %s / 总体标准差 %s / 样本 %d' %
            (pm_metrics['median'], pm_metrics['std'], pm_metrics['n']))
        if not check_only:
            html, changed_pm = apply_premium_metrics(html, pm_metrics)

    if check_only:
        return 0
    if not (changed_au or changed_pm):
        log('✓ %s 两张卡均已在网页中, 跳过写入' % md(D))
        return 0

    # 两张卡都算完才一次性落盘, 避免半截数据
    bak = HTML.replace('.html', '_bak_am_%s.html' % datetime.now(TZ).strftime('%Y%m%d_%H%M%S'))
    shutil.copy(HTML, bak)
    open(HTML, 'w', encoding='utf-8').write(html)
    if changed_pm:
        sync_series_40(D, prev_d, pm_metrics)
    sync_site()

    # 校验两张卡日期轴
    final_au = get_arr('auSpreadDates')
    final_pm = get_arr('premiumD')
    if final_au[-1] != md(D) or len(final_au) != WINDOW:
        raise RuntimeError('校验失败: 竞价卡日期轴 %s len=%d' % (final_au[-1], len(final_au)))
    if final_pm[-1] != md(D) or len(final_pm) != WINDOW:
        raise RuntimeError('校验失败: 溢价卡日期轴 %s len=%d' % (final_pm[-1], len(final_pm)))
    if changed_au:
        log('✓ 竞价三指标已更新至 %s, 窗口 %d 日' % (md(D), len(final_au)))
    if changed_pm:
        log('✓ 溢价卡(中位数/标准差)已更新至 %s, 窗口 %d 日 | 中位数 %s / 标准差 %s / 样本 %d' %
            (md(D), len(final_pm), pm_metrics['median'], pm_metrics['std'], pm_metrics['n']))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        log('✗ 更新失败: %s' % e)
        import traceback
        traceback.print_exc()
        sys.exit(1)
