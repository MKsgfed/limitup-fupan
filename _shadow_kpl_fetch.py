# -*- coding: utf-8 -*-
"""开盘啦历史涨停明细(HisLimitResumption/GetPlateInfo_w38)缓存与股本反推

s[15] = 实际流通市值(元); s[14] = 实际换手率%
实际流通股本(股) = s[15] / 当日收盘价(同花顺涨停池 last_price)
作为五虎卡分母，替代 wind_free_share.json 本地种子。
"""
import urllib.request, urllib.parse, json, os, glob, time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, 'kpl_daily_cache.json')
UA = 'Dalvik/2.1.0 (Linux; U; Android 12; ALN-AL00 Build/W528JS)'
Q = {'c': 'HisLimitResumption', 'a': 'GetPlateInfo_w38', 'st': '100',
     'PhoneOSNew': '2', 'DeviceType': '2', 'VerSion': '5.11.0.1',
     'apiv': 'w33', 'Token': '0', 'UserID': '0'}


def dates_needed():
    ds = set()
    for line in open(os.path.join(BASE, 'daily_twoplus_codes.txt'), encoding='utf-8'):
        p = line.split()
        if len(p) >= 2:
            ds.add(p[0]); ds.add(p[1])
    return sorted(ds)


def fetch(date_mmdd):
    year = datetime.now().year
    q = dict(Q); q['Date'] = f'{year}-{date_mmdd}'
    u = 'https://apphis.longhuvip.com/w1/api/index.php?' + urllib.parse.urlencode(q)
    for attempt in range(3):
        try:
            r = urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': UA}), timeout=20)
            j = json.loads(r.read().decode('utf-8', 'replace'))
            if j.get('list'):
                return j
        except Exception as e:
            if attempt == 2:
                print('  ⚠ 开盘啦抓取失败', date_mmdd, str(e)[:100])
        time.sleep(0.4)
    return None


def local_price(date_mmdd):
    """同花顺涨停池 last_price, ticker -> price"""
    out = {}
    for f in glob.glob(os.path.join(BASE, f'pool_{date_mmdd}*.json')):
        try:
            for x in json.load(open(f, encoding='utf-8'))['data']['item']:
                out[x['ticker']] = x['last_price']
        except Exception:
            pass
    return out


def parse_day(j, date_mmdd):
    prices = local_price(date_mmdd)
    stocks = {}
    for g in j.get('list', []):
        for s in g.get('StockList', []):
            try:
                code, name = s[0], s[1]
                acv = float(s[15])       # 实际流通市值(元)
                turn = float(s[14])      # 实际换手率%
                board = int(s[10]) if isinstance(s[10], (int, float)) else None
                price = prices.get(code)
                ff = acv / price if price and price > 0 else None
            except Exception:
                continue
            stocks[code] = {'name': name, 'acv': acv, 'kpl_turn': turn,
                            'board': board, 'desc': s[9] if len(s) > 9 else '',
                            'price': price, 'ff_kpl': ff}
    return {'nums': j.get('nums'), 'stocks': stocks}


def ensure_cache(dates=None):
    """补齐缓存中缺失的交易日，返回 cache dict"""
    ds = sorted(set(dates_needed() if dates is None else dates))
    cache = json.load(open(CACHE, encoding='utf-8')) if os.path.exists(CACHE) else {}
    for D in ds:
        if D in cache and cache[D].get('stocks'):
            continue
        j = fetch(D)
        if j:
            cache[D] = parse_day(j, D)
            print(f'  开盘啦补齐 {D}: {len(cache[D]["stocks"])} 只')
    json.dump(cache, open(CACHE, 'w', encoding='utf-8'), ensure_ascii=False)
    return cache


def ff_asof(cache, ticker, D):
    """取 <= D 最近一个交易日的实际流通股本(股)"""
    arr = []
    for dt, obj in cache.items():
        v = obj.get('stocks', {}).get(ticker)
        if v and v.get('ff_kpl'):
            arr.append((dt, v['ff_kpl']))
    arr.sort()
    prev = [x for x in arr if x[0] <= D]
    return prev[-1][1] if prev else None


if __name__ == '__main__':
    c = ensure_cache()
    print('完成, 共', len(c), '日, 落盘', CACHE)
