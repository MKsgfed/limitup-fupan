# -*- coding: utf-8 -*-
"""云端盘前 9:25 增量更新（纯公网，无任何本地依赖）

9:25 集合竞价结束后，开盘价即锁定，可提前定值两张卡片：
  1) 竞价三指标（昨日>=2连板主板/全部候选股按实际换手率取前5的竞价涨幅极差/中位数/标准差）
  2) 昨日涨停 中位数/标准差（前一日涨停主板股当日开盘溢价）

数据源：开盘啦 GetStockTrend 首笔 9:25 竞价价/量 + 东财涨停池 + 开盘啦实际流通市值缓存。
不触碰五虎成功率/封板率/晋级率/ADJS 等收盘类指标。
任何一步取数不足立即退出（非 0），不写半截数据。
"""
import os, sys, json, glob, re, ast, statistics, shutil
from datetime import datetime, timezone, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
TZ = timezone(timedelta(hours=8))
WINDOW = 40
HTML = os.path.join(BASE, 'limitup_premium_trend.html')

import cloud_fetch as cf
import morning_update as mu


def log(*a):
    print('[cloud_morning]', *a, flush=True)


def get_arr(name, html=None):
    s = html if html is not None else open(HTML, encoding='utf-8').read()
    m = re.search(r'var %s = (\[[\s\S]*?\]);' % name, s, re.S)
    if not m:
        raise RuntimeError('网页找不到 %s' % name)
    return ast.literal_eval(m.group(1))


def twoplus_codes(D, T):
    """与 cloud_fetch.fetch_day 一致的昨日>=2连板非ST候选股"""
    codes = set()
    for f in glob.glob(os.path.join(BASE, 'pool_%s*.json' % T[5:])):
        for x in json.load(open(f, encoding='utf-8'))['data']['item']:
            if x.get('continue_day_cnt', 0) >= 2 and not x.get('is_st'):
                codes.add(x['thscode'])
    return sorted(codes)


def premium_metrics(D, T):
    """昨日涨停主板股在 D 日的开盘溢价（9:25 竞价价 / 昨收 - 1）"""
    pool, seen = [], set()
    for f in glob.glob(os.path.join(BASE, 'pool_%s*.json' % T[5:])):
        for x in json.load(open(f, encoding='utf-8'))['data']['item']:
            if x['thscode'] in seen:
                continue
            seen.add(x['thscode'])
            if mu.is_mainboard(x['ticker'], x['name']):
                pool.append(x)
    if not pool:
        log('✗ %s 主板涨停池为空' % T)
        return None
    # 首选开盘啦 9:25 首笔价（免登录 POST w35，与本地同口径）；不足时腾讯兜底
    pcts = []
    for x in pool:
        res = cf.kpl_auction(x['ticker'])
        op = res[1] if res else None
        prev = x.get('last_price')
        if op and prev and op > 0 and prev > 0:
            pcts.append((op / prev - 1) * 100)
    if len(pcts) < max(5, len(pool) * 0.8):
        log('  开盘啦溢价样本不足 (%d/%d)，改用腾讯分时首笔兜底' % (len(pcts), len(pool)))
        qmap = cf.tencent_auction_batch([x['ticker'] for x in pool], D)
        pcts = []
        for x in pool:
            r = qmap.get(x['ticker'])
            op = r[1] if r else None
            prev = x.get('last_price')
            if op and prev and op > 0 and prev > 0:
                pcts.append((op / prev - 1) * 100)
    if len(pcts) < max(5, len(pool) * 0.8):
        log('✗ %s 开盘溢价有效样本不足 (%d/%d)，拒绝写入' % (D, len(pcts), len(pool)))
        return None
    log('开盘溢价 %s: 样本 %d/%d 中位数 %.4f 标准差 %.4f' %
        (D, len(pcts), len(pool), statistics.median(pcts), statistics.pstdev(pcts)))
    return {'date': D[5:], 'prev': T[5:],
            'median': round(statistics.median(pcts), 4),
            'std': round(statistics.pstdev(pcts), 4), 'n': len(pcts)}


def main():
    now = datetime.now(TZ)
    D = now.strftime('%Y-%m-%d')
    if now.hour * 60 + now.minute < 9 * 60 + 25:
        log('未到 9:25，跳过 (%s)' % now.strftime('%H:%M'))
        return 0
    cal = cf.load_cal()
    T = next((d for d in reversed(cal) if d < D), None)
    if not T:
        raise RuntimeError('日历中找不到 %s 的前一交易日' % D)
    if now.weekday() >= 5:
        log('周末，跳过')
        return 0

    s = open(HTML, encoding='utf-8').read()
    au_dates, pm_dates = get_arr('auSpreadDates', s), get_arr('premiumD', s)
    if D[5:] in au_dates and D[5:] in pm_dates:
        log('✓ %s 两张盘前卡均已更新，跳过' % D[5:])
        return 0
    log('=== 盘前 9:25 更新开始：%s（前一交易日 %s）===' % (D, T))

    # 1) 9:25 竞价异动文件（与本地同花顺 auction2 字段兼容）
    # 首选开盘啦 POST w35 分时首笔「09:30」= 9:25 集合竞价（免登录、与本地同口径）；
    # 备用腾讯分时首笔（全天可查）与新浪实时行情（仅 9:25~9:30 窗口）。
    now_m = now.hour * 60 + now.minute
    codes = twoplus_codes(D, T)
    fallbacks = [lambda: cf.write_auction_file_tencent(D, T, codes)]
    if 9 * 60 + 25 <= now_m < 9 * 60 + 30:
        fallbacks.append(lambda: cf.write_auction_file_sina(D, T, codes))
    try:
        cf.write_auction_file(D, T, codes)
    except Exception as e:
        log('  ⚠ 开盘啦竞价失败(%s)，尝试备用源' % str(e)[:100])
        for fb in fallbacks:
            try:
                fb()
                break
            except Exception as e2:
                log('  ⚠ 备用源失败(%s)' % str(e2)[:100])
        else:
            raise RuntimeError('%s 全部竞价数据源均取数不足，停止更新以免产生半截数据' % D)

    # 2) 竞价三指标（复用本地同口径计算函数）
    from _shadow_kpl_fetch import ensure_cache
    try:
        ensure_cache()
    except Exception as e:
        log('  ⚠ 开盘啦实际流通市值缓存补充异常: %s' % str(e)[:120])
    free = mu.load_free_share()
    au = mu.calc_day_metrics(D, T, free)
    if not au:
        raise RuntimeError('%s 竞价三指标样本不足，停止更新以免产生半截数据' % D)
    log('竞价三指标 %s: 极差 %s 中位数 %s 标准差 %s (%s)' %
        (D[5:], au['spread'], au['median'], au['std'], au['detail']))

    # 3) 昨日涨停开盘溢价
    pm = premium_metrics(D, T)
    if not pm:
        raise RuntimeError('%s 开盘溢价样本不足，停止更新以免产生半截数据' % D)

    # 4) 两张卡都算完才一次性落盘
    html, chg_au = mu.apply_metrics(s, au)
    html, chg_pm = mu.apply_premium_metrics(html, pm)
    if not (chg_au or chg_pm):
        log('✓ 无需写入')
        return 0
    open(HTML, 'w', encoding='utf-8').write(html)
    mu.sync_series_40(D, T, pm)
    mu.sync_site()

    f_au, f_pm = get_arr('auSpreadDates'), get_arr('premiumD')
    if len(f_au) != WINDOW or f_au[-1] != D[5:] or len(f_pm) != WINDOW or f_pm[-1] != D[5:]:
        raise RuntimeError('盘前校验失败: auSpreadDates=%s premiumD=%s' % (f_au[-1], f_pm[-1]))
    log('✓ 盘前更新完成：竞价卡与溢价卡均已领先至 %s（%d 日）' % (D[5:], WINDOW))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        log('✗ 失败: %s' % e)
        import traceback
        traceback.print_exc()
        sys.exit(1)
