# -*- coding: utf-8 -*-
"""云端纯公网取数层：东财 + 新浪 + 腾讯 + 开盘啦，输出与本地同花顺CLI完全兼容的JSON。

无本地种子依赖，无连接器依赖，仅需 Python 3 标准库。
被 cloud_daily.py 调用；也可单独运行 --date YYYY-MM-DD 验证单日取数。
"""
import urllib.request, urllib.parse, json, os, glob, re, time, sys
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP

BASE = os.path.dirname(os.path.abspath(__file__))
TZ = timezone(timedelta(hours=8))
H = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36',
     'Referer': 'https://quote.eastmoney.com/'}
KPL_UA = 'Mozilla/5.0 (Linux; Android 10)'


def log(*a):
    print('[cloud_fetch]', *a, flush=True)


def http_json(url, headers=None, timeout=20, retry=3):
    for i in range(retry):
        try:
            req = urllib.request.Request(url, headers=headers or H)
            return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode('utf-8', 'replace'))
        except Exception as e:
            if i == retry - 1:
                log('请求失败', url[:100], str(e)[:120])
                return None
            time.sleep(0.5 * (i + 1))
    return None


def r2(x):
    return float(Decimal(str(x)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def date_ms(dstr):
    return int(datetime.strptime(dstr, '%Y-%m-%d').replace(tzinfo=TZ).timestamp() * 1000)


def bj(ms):
    return datetime.fromtimestamp(ms / 1000, TZ).strftime('%Y-%m-%d')


def thscode(code):
    if code.startswith('6'):
        return code + '.SH'
    if code.startswith(('0', '3')):
        return code + '.SZ'
    return code + '.BJ'


def sym(code):
    return ('sh' if code.startswith('6') else 'sz' if code.startswith(('0', '3')) else 'bj') + code


# ---------- 1. 东财涨停/炸板/跌停池 ----------
def em_pool(kind, date8):
    api = {'ZT': 'getTopicZTPool', 'ZB': 'getTopicZBPool', 'DT': 'getTopicDTPool'}[kind]
    sort = 'fund:asc' if kind == 'DT' else 'fbt:asc'
    u = ('https://push2ex.eastmoney.com/%s?ut=7eea3edcaed734bea9cbfc24409ed989'
         '&dpt=wz.ztzt&Pageindex=0&pagesize=1000&sort=%s&date=%s' % (api, sort, date8))
    j = http_json(u)
    d = (j or {}).get('data') or {}
    return (d.get('pool') or [], d.get('tc') or 0, str(d.get('qdate') or ''))


def fmt_time(v):
    s = str(v or '').zfill(6)
    if len(s) < 6 or not s.isdigit():
        return ''
    return s[:2] + ':' + s[2:4]


def write_pool_files(D):
    """D=YYYY-MM-DD -> pool/break/down_MM-DD.json"""
    d = D[5:]
    date8 = D.replace('-', '')
    zt, tc, qdate = em_pool('ZT', date8)
    if not tc:
        raise RuntimeError('东财 %s 涨停池为空（非交易日或数据尚未生成）' % D)
    if qdate and qdate != date8:
        raise RuntimeError('东财实际交易日 %s != 目标 %s（当日未收盘或非交易日，拒绝写入）' % (qdate, date8))
    zb, _, _ = em_pool('ZB', date8)
    dt, _, _ = em_pool('DT', date8)
    log('东财池 %s: 涨停%d 炸板%d 跌停%d' % (D, len(zt), len(zb), len(dt)))

    pool = [{'thscode': thscode(x['c']), 'ticker': x['c'], 'name': x['n'],
             'is_st': 'ST' in x['n'].upper(), 'is_new': False,
             'last_price': r2(float(x['p']) / 1000),
             'price_change_ratio_pct': round(float(x.get('zdp') or 0), 4),
             'limit_up_time': fmt_time(x.get('fbt')),
             'continue_day_text': ('首板' if x.get('lbc') == 1 else '%d连板' % x.get('lbc')),
             'continue_day_cnt': int(x.get('lbc') or 1),
             'open_times': int(x.get('zbc') or 0)} for x in zt]
    brk = [{'thscode': thscode(x['c']), 'ticker': x['c'], 'name': x['n'],
            'last_price': r2(float(x['p']) / 1000),
            'price_change_ratio_pct': round(float(x.get('zdp') or 0), 4),
            'first_seal_time': fmt_time(x.get('fbt')),
            'open_times': int(x.get('zbc') or 0)} for x in zb]
    dwn = [{'thscode': thscode(x['c']), 'ticker': x['c'], 'name': x['n'],
            'last_price': r2(float(x['p']) / 1000),
            'price_change_ratio_pct': round(float(x.get('zdp') or 0), 4)} for x in dt]
    for prefix, items in (('pool', pool), ('break', brk), ('down', dwn)):
        # 清理旧分页文件，避免重复计数
        for f in glob.glob(os.path.join(BASE, '%s_%s*.json' % (prefix, d))):
            os.remove(f)
        json.dump({'data': {'item': items}}, open(os.path.join(BASE, '%s_%s.json' % (prefix, d)), 'w', encoding='utf-8'),
                  ensure_ascii=False)
    return pool


# ---------- 2. 开盘啦 9:25 竞价量/涨幅 + 实际流通市值 ----------
KPL_IOS_UA = 'lhb/5.21.5 (com.kaipanla.www; build:0; iOS 18.6.2) Alamofire/4.9.1'


def kpl_auction(code, date_str=None):
    """开盘啦 GetStockTrend 首笔「09:30」= 9:25 集合竞价；返回 (bid_volume股, bid_price, raw_first)
    免登录；必须用 POST 表单 + iOS w35 参数（GET w38 会恒返空 list:[]）。
    """
    u = 'https://apphq.longhuvip.com/w1/api/index.php'
    body = ('c=StockL2Data&a=GetStockTrend&StockID=%s&apiv=w35&PhoneOSNew=1' % code).encode('ascii')
    h = {'User-Agent': KPL_IOS_UA, 'X-Requested-With': 'X_Requested_With',
         'Content-Type': 'application/x-www-form-urlencoded'}
    try:
        req = urllib.request.Request(u, data=body, headers=h)
        j = json.loads(urllib.request.urlopen(req, timeout=15).read().decode('utf-8', 'replace'))
    except Exception:
        return None
    L = (j or {}).get('trend') or []
    if not L:
        return None
    first = L[0]
    try:
        # 分时首笔: [时间, 价格, 均价, 成交量(手), ...]（已验证精确到手）
        if str(first[0]) != '09:30':
            return None
        vol_hand = float(first[3])
        price = float(first[1])
        if vol_hand <= 0 or price <= 0:
            return None
        return (vol_hand * 100, price, first)
    except Exception:
        return None


def write_auction_file(D, prev_d, two_codes):
    """用开盘啦 9:25 首笔生成 auction2_MM-DD_b1.json（与同花顺竞价异动字段兼容）"""
    d = D[5:]
    # 昨日涨停池: 取前收盘价与名称（避免跨日错配）
    prev_map = {}
    for f in glob.glob(os.path.join(BASE, 'pool_%s*.json' % prev_d[5:])):
        try:
            for x in json.load(open(f, encoding='utf-8'))['data']['item']:
                if x.get('price_change_ratio_pct') is not None:
                    prev_map[x['thscode']] = (x['name'],
                                              x['last_price'] / (1 + x['price_change_ratio_pct'] / 100))
        except Exception:
            pass
    items = []
    for i, code_full in enumerate(sorted(two_codes)):
        code = code_full.split('.')[0]
        res = kpl_auction(code)
        if not res:
            continue
        bv, price, raw = res
        name, prev_close = prev_map.get(code_full, ('', None))
        if not prev_close:
            continue
        ratio = price / prev_close - 1
        items.append({'thscode': code_full, 'ticker': code, 'name': name, 'warn_type': '', 'warn_name': '竞价异动',
                      'bid_price': r2(price), 'bid_change_ratio': round(ratio, 6),
                      'bid_volume': int(round(bv)), 'bid_amount': r2(bv * price)})
        if i == 0:
            log('竞价首笔样本', code, raw)
        if (i + 1) % 10 == 0:
            time.sleep(0.1)
    if len(items) < len(two_codes) * 0.8:
        raise RuntimeError('开盘啦 9:25 竞价量取数不足 (%d/%d)，停止更新以免产生半截数据' % (len(items), len(two_codes)))
    for f in glob.glob(os.path.join(BASE, 'auction2_%s_b*.json' % d)):
        os.remove(f)
    json.dump({'data': {'item': items}}, open(os.path.join(BASE, 'auction2_%s_b1.json' % d), 'w', encoding='utf-8'),
              ensure_ascii=False)
    log('竞价 %s: %d / %d 只' % (D, len(items), len(two_codes)))
    return items


def tencent_auction_batch(codes, date_str):
    """腾讯分时首笔「0930」= 9:25 集合竞价定格价/量（全天可查，不依赖执行时刻）。
    返回 {code6: (vol股, price, date8)}；仅接受 date_str 当日数据。
    """
    want = date_str.replace('-', '')
    out = {}
    for code in sorted(set(codes)):
        sym = ('sh' if code.startswith(('6', '9')) else 'sz') + code
        u = 'https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=' + sym
        try:
            j = http_json(u, headers={'User-Agent': 'Mozilla/5.0'}, timeout=15, retry=2)
            d = ((j or {}).get('data') or {}).get(sym) or {}
            dd = d.get('data') or {}
            rows = dd.get('data') or []
            if not rows or dd.get('date', '') != want:
                continue
            f = rows[0].split()
            if len(f) < 3 or f[0] != '0930':
                continue
            price, vol_hand = float(f[1]), float(f[2])
            if price <= 0 or vol_hand <= 0:
                continue
            out[code] = (vol_hand * 100, price, dd['date'])
        except Exception:
            continue
        time.sleep(0.02)
    return out


def write_auction_file_tencent(D, prev_d, two_codes):
    """用腾讯分时首笔生成 auction2_MM-DD_b1.json（精确 9:25 竞价量，全天可用）"""
    d = D[5:]
    prev_map = {}
    for f in glob.glob(os.path.join(BASE, 'pool_%s*.json' % prev_d[5:])):
        try:
            for x in json.load(open(f, encoding='utf-8'))['data']['item']:
                if x.get('price_change_ratio_pct') is not None:
                    prev_map[x['thscode']] = (x['name'],
                                              x['last_price'] / (1 + x['price_change_ratio_pct'] / 100))
        except Exception:
            pass
    q = tencent_auction_batch([c.split('.')[0] for c in two_codes], D)
    items = []
    for code_full in sorted(two_codes):
        code = code_full.split('.')[0]
        r = q.get(code)
        if not r:
            continue
        bv, price, _ = r
        name, prev_close = prev_map.get(code_full, ('', None))
        if not prev_close:
            continue
        ratio = price / prev_close - 1
        items.append({'thscode': code_full, 'ticker': code, 'name': name, 'warn_type': '', 'warn_name': '竞价异动',
                      'bid_price': r2(price), 'bid_change_ratio': round(ratio, 6),
                      'bid_volume': int(round(bv)), 'bid_amount': r2(bv * price)})
    if len(items) < len(two_codes) * 0.8:
        raise RuntimeError('腾讯 9:25 竞价取数不足 (%d/%d)，停止更新以免产生半截数据' % (len(items), len(two_codes)))
    for f in glob.glob(os.path.join(BASE, 'auction2_%s_b*.json' % d)):
        os.remove(f)
    json.dump({'data': {'item': items}}, open(os.path.join(BASE, 'auction2_%s_b1.json' % d), 'w', encoding='utf-8'),
              ensure_ascii=False)
    log('腾讯竞价 %s: %d / %d 只' % (D, len(items), len(two_codes)))
    return items


def sina_auction_batch(codes, date_str):
    """9:25~9:30 新浪实时行情：今开=9:25竞价价、累计成交量(股)=9:25竞价量。
    返回 {code6: (vol股, open价, 昨收)}；仅接受 date_str 当日数据。
    """
    syms = [('sh' if c.startswith(('6', '9')) else 'sz') + c for c in sorted(set(codes))]
    out = {}
    want = date_str.replace('-', '')
    for i in range(0, len(syms), 60):
        u = 'https://hq.sinajs.cn/list=' + ','.join(syms[i:i + 60])
        try:
            req = urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0',
                                                     'Referer': 'https://finance.sina.com.cn/'})
            txt = urllib.request.urlopen(req, timeout=15).read().decode('gbk', 'replace')
        except Exception as e:
            log('新浪行情请求失败: %s' % str(e)[:120])
            continue
        for line in txt.splitlines():
            m = re.match(r'var hq_str_(s[hz]\d{6})="([^"]*)"', line.strip())
            if not m:
                continue
            f = m.group(2).split(',')
            if len(f) < 31:
                continue
            try:
                op, prev, vol = float(f[1]), float(f[2]), float(f[8])
            except Exception:
                continue
            if op <= 0 or vol <= 0 or f[30].replace('-', '') != want:
                continue
            out[m.group(1)[2:]] = (vol, op, prev)
    return out


def write_auction_file_sina(D, prev_d, two_codes):
    """9:25~9:30 窗口内用新浪实时行情生成 auction2_MM-DD_b1.json（秒级可用，不依赖开盘啦分时）"""
    d = D[5:]
    prev_map = {}
    for f in glob.glob(os.path.join(BASE, 'pool_%s*.json' % prev_d[5:])):
        try:
            for x in json.load(open(f, encoding='utf-8'))['data']['item']:
                if x.get('price_change_ratio_pct') is not None:
                    prev_map[x['thscode']] = (x['name'],
                                              x['last_price'] / (1 + x['price_change_ratio_pct'] / 100))
        except Exception:
            pass
    q = sina_auction_batch([c.split('.')[0] for c in two_codes], D)
    items = []
    for code_full in sorted(two_codes):
        code = code_full.split('.')[0]
        r = q.get(code)
        if not r:
            continue
        bv, price, _ = r
        name, prev_close = prev_map.get(code_full, ('', None))
        if not prev_close:
            continue
        ratio = price / prev_close - 1
        items.append({'thscode': code_full, 'ticker': code, 'name': name, 'warn_type': '', 'warn_name': '竞价异动',
                      'bid_price': r2(price), 'bid_change_ratio': round(ratio, 6),
                      'bid_volume': int(round(bv)), 'bid_amount': r2(bv * price)})
    if len(items) < len(two_codes) * 0.8:
        raise RuntimeError('新浪 9:25 竞价取数不足 (%d/%d)，停止更新以免产生半截数据' % (len(items), len(two_codes)))
    for f in glob.glob(os.path.join(BASE, 'auction2_%s_b*.json' % d)):
        os.remove(f)
    json.dump({'data': {'item': items}}, open(os.path.join(BASE, 'auction2_%s_b1.json' % d), 'w', encoding='utf-8'),
              ensure_ascii=False)
    log('新浪竞价 %s: %d / %d 只' % (D, len(items), len(two_codes)))
    return items


# ---------- 3. 腾讯不复权日K ----------
def kline_tencent(code, beg, end):
    s = sym(code)
    u = 'https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param=%s,day,%s,%s,200' % (s, beg, end)
    j = http_json(u, headers={'User-Agent': 'Mozilla/5.0'})
    rows = (j or {}).get('data', {}).get(s, {}).get('day') or []
    return {r[0]: [float(r[1]), float(r[2]), float(r[3]), float(r[4])] for r in rows}


def write_bars(D, codes, cal):
    """写 k_new_MM-DD_1.json，供 recalc_core.load_bars() 读取"""
    d = D[5:]
    idx = cal.index(D) if D in cal else len(cal) - 1
    start = cal[max(0, idx - 45)]
    items = []
    for c in sorted(codes):
        b = kline_tencent(c, start, D)
        if not b:
            continue
        bars = [{'date_ms': date_ms(dt), 'open_price': v[0], 'close_price': v[1],
                 'high_price': v[2], 'low_price': v[3]} for dt, v in sorted(b.items())]
        items.append({'thscode': thscode(c), 'item': bars})
    for f in glob.glob(os.path.join(BASE, 'k_new_%s_*.json' % d)):
        os.remove(f)
    json.dump({'ok': True, 'data': {'item': items}},
              open(os.path.join(BASE, 'k_new_%s_1.json' % d), 'w', encoding='utf-8'), ensure_ascii=False)
    log('日K %s: %d 只' % (D, len(items)))
    return items


# ---------- 4. 新浪全市场快照 -> ADJS ----------
def sina_all():
    out = []
    for node in ['sh_a', 'sz_a', 'bj_a']:
        for page in range(1, 70):
            u = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                 'Market_Center.getHQNodeData?page=%d&num=100&sort=symbol&asc=1&node=%s&symbol=&_s_r_a=init' % (page, node))
            for a in range(3):
                try:
                    req = urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'})
                    rows = json.loads(urllib.request.urlopen(req, timeout=15).read().decode('gbk', 'replace'))
                    break
                except Exception:
                    rows = None
                    time.sleep(0.4 * (a + 1))
            if not rows:
                break
            out += rows
            if len(rows) < 100:
                break
            time.sleep(0.1)
    return out


def write_adjs_latest(D):
    rows = sina_all()
    up = dn = 0
    sh_pct = None
    for x in rows:
        if x.get('symbol') == 'sh000001':
            try:
                sh_pct = round((float(x['trade']) / float(x['settlement']) - 1) * 100, 4)
            except Exception:
                pass
        if not x.get('symbol', '').startswith('sh') or not x.get('code', '').isdigit():
            continue
        try:
            cur, pre = float(x['trade']), float(x['settlement'])
        except Exception:
            continue
        if pre <= 0 or cur <= 0:
            continue
        if cur > pre:
            up += 1
        elif cur < pre:
            dn += 1
    if sh_pct is None:
        # 新浪指数行情：现价,涨跌额,涨跌幅 -> 用涨跌额/昨收还原到 4 位小数
        try:
            req = urllib.request.Request('https://hq.sinajs.cn/list=s_sh000001',
                                         headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'})
            t = urllib.request.urlopen(req, timeout=12).read().decode('gbk', 'replace')
            parts = t.split('"')[1].split(',')
            sh_pct = round(float(parts[2]) / (float(parts[1]) - float(parts[2])) * 100, 4)
        except Exception:
            sh_pct = 0.0
    rec = [{'日期': D, '沪深两市_上涨': '', '沪深两市_平盘': '', '沪深两市_下跌': '',
            '沪市_上涨': str(up), '沪市_平盘': '', '沪市_下跌': str(dn),
            '沪市_上综指涨跌幅(%)': str(sh_pct), '沪市_收盘点位': '',
            '深市_上涨': '', '深市_平盘': '', '深市_下跌': '',
            '深市_深成指涨跌幅(%)': '', '深市_收盘点位': '',
            '深成指涨跌幅(%)': '', '创业板_上涨': '', '创业板_平盘': '',
            '创业板_创业板指数涨跌幅(%)': ''}]
    json.dump(rec, open(os.path.join(BASE, 'adjs_latest.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    log('ADJS %s: 沪市涨%d 跌%d = %d | 上证 %.4f%%' % (D, up, dn, up - dn, sh_pct))
    return rec


# ---------- 5. 腾讯纳指日K ----------
def write_nasdaq():
    """合并腾讯 usIXIC 到 nasdaq_raw.json：保留已有历史(Wind)，只追加缺失日期"""
    u = 'https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=usIXIC,day,,,60,qfq'
    j = http_json(u, headers={'User-Agent': 'Mozilla/5.0'})
    rows = (j or {}).get('data', {}).get('usIXIC', {}).get('day') or []
    p = os.path.join(BASE, 'nasdaq_raw.json')
    existing = json.load(open(p, encoding='utf-8')).get('rows', []) if os.path.exists(p) else []
    have = {str(r[0])[:10] for r in existing}
    for r in rows:
        if r[0] not in have:
            existing.append([r[0] + 'T00:00:00.000-05:00', r[1], r[2], r[3], r[4], '', '', '', ''])
            have.add(r[0])
    existing.sort(key=lambda r: str(r[0])[:10])
    out = {'rows': existing}
    json.dump(out, open(p, 'w', encoding='utf-8'), ensure_ascii=False)
    log('纳指日K: 合并后 %d 条, 末 %s' % (len(existing), existing[-1][0][:10] if existing else '-'))
    return out


# ---------- 6. 开盘啦涨停明细缓存（反推实际流通股本） ----------
def update_kpl_cache(D):
    from _shadow_kpl_fetch import ensure_cache
    return ensure_cache([D[5:]])


# ---------- 7. 交易日历 ----------
def load_cal():
    p = os.path.join(BASE, 'cal_probe.json')
    if not os.path.exists(p):
        raise RuntimeError('缺少 cal_probe.json 种子')
    d = json.load(open(p, encoding='utf-8'))
    return [bj(x['date_ms']) for x in d['data']['item']]


def append_calendar(cal):
    """按工作日试探东财涨停池，把新交易日追加到 cal_probe.json"""
    last = datetime.strptime(cal[-1], '%Y-%m-%d')
    cur = last + timedelta(days=1)
    today = datetime.now(TZ).date()
    added = []
    while cur.date() <= today:
        ds = cur.strftime('%Y-%m-%d')
        if cur.weekday() < 5:
            _, tc, qdate = em_pool('ZT', ds.replace('-', ''))
            # 东财忽略 date 参数、只返回最近一个交易日；必须用 qdate 校验，避免把未收盘日或节假日误加进日历
            if tc and qdate == ds.replace('-', '') and datetime.now(TZ).strftime('%Y-%m-%d') >= ds:
                added.append(ds)
                cal.append(ds)
        cur += timedelta(days=1)
    if added:
        json.dump({'data': {'item': [{'date_ms': date_ms(x), 'date': x.replace('-', '')} for x in cal]}},
                  open(os.path.join(BASE, 'cal_probe.json'), 'w', encoding='utf-8'), ensure_ascii=False)
        log('日历新增', len(added), added)
    return cal


# ---------- 单日拉取总入口 ----------
def fetch_day(D, prev_d, cal, two_codes=None):
    pool = write_pool_files(D)
    if two_codes is None:
        prev_pool = glob.glob(os.path.join(BASE, 'pool_%s*.json' % prev_d[5:]))
        two_codes = set()
        for f in prev_pool:
            for x in json.load(open(f, encoding='utf-8'))['data']['item']:
                if x.get('continue_day_cnt', 0) >= 2 and not x.get('is_st'):
                    two_codes.add(x['thscode'])
    write_auction_file(D, prev_d, two_codes)
    codes = {x['ticker'] for x in pool}
    for f in glob.glob(os.path.join(BASE, 'pool_%s*.json' % prev_d[5:])):
        codes |= {x['ticker'] for x in json.load(open(f, encoding='utf-8'))['data']['item']}
    write_bars(D, codes, cal)
    update_kpl_cache(D)

    # 更新 daily_twoplus_codes.txt
    d = D[5:]
    lines = [l.rstrip('\n') for l in open(os.path.join(BASE, 'daily_twoplus_codes.txt'), encoding='utf-8') if l.strip()]
    lines = [l for l in lines if not l.startswith(d + ' ')]
    lines.append('%s %s %s' % (d, prev_d[5:], ','.join(sorted(two_codes))))
    lines.sort(key=lambda l: l.split(' ')[0])
    open(os.path.join(BASE, 'daily_twoplus_codes.txt'), 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
    return pool


if __name__ == '__main__':
    D = sys.argv[sys.argv.index('--date') + 1] if '--date' in sys.argv else datetime.now(TZ).strftime('%Y-%m-%d')
    cal = load_cal()
    write_adjs_latest(D)
    write_nasdaq()
    i = cal.index(D) if D in cal else len(cal) - 1
    fetch_day(D, cal[i - 1], cal)
    log('完成', D)
