# -*- coding: utf-8 -*-
"""云端每日更新主流程（GitHub Actions / 任意 Linux 定时任务均可运行）

纯公网取数 -> 复用本地重算脚本 -> 生成 site/index.html。
任何一步失败立即退出，不部署半截数据。
"""
import os, sys, json, re, glob, shutil, subprocess
from datetime import datetime, timezone, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
TZ = timezone(timedelta(hours=8))
WINDOW = 40
HTML = os.path.join(BASE, 'limitup_premium_trend.html')
SITE = os.path.join(BASE, 'site')

import cloud_fetch as cf


def log(*a):
    print('[cloud_daily]', *a, flush=True)


def run_script(name, *args):
    r = subprocess.run([sys.executable, name] + list(args), capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError('%s 失败: %s' % (name, (r.stderr or r.stdout)[-600:]))
    out = (r.stdout or '').strip().splitlines()
    log(name, out[-1] if out else 'OK')
    return r.stdout


def html_latest_full(cal):
    s = open(HTML, encoding='utf-8').read()
    m = re.search(r'var auDates = (\[.*?\]);', s, re.S)
    if not m:
        raise RuntimeError('页面中找不到 auDates')
    md = json.loads(m.group(1))[-1]
    matches = [d for d in cal[-80:] if d[5:] == md]
    if not matches:
        raise RuntimeError('日历中找不到网页日期 %s' % md)
    return matches[-1]


def main():
    log('=== 云端每日更新开始 ===')
    cal = cf.append_calendar(cf.load_cal())
    latest = cal[-1]
    prev_html = html_latest_full(cal)
    log('最新交易日 %s | 网页当前 %s' % (latest, prev_html))

    new_days = [d for d in cal if d > prev_html]
    if new_days:
        idx = {d: i for i, d in enumerate(cal)}
        for D in new_days:
            cf.fetch_day(D, cal[idx[D] - 1], cal)
            log('已落盘 %s 原始数据' % D)
    else:
        log('无新交易日，仅刷新 ADJS / 纳指 / 出手条件')

    cf.write_adjs_latest(latest)
    cf.write_nasdaq()

    # 滚动窗口
    axis = cal[-WINDOW:]
    prev_of = {cal[i + 1]: cal[i] for i in range(len(cal) - 1)}
    limitup_days = [prev_of[a] for a in axis]
    json.dump({'axis': axis, 'limitup_days': limitup_days},
              open(os.path.join(BASE, '_window.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    log('窗口 %s ~ %s' % (axis[0], axis[-1]))

    # 重算 + 写页面
    run_script('recalc_core.py')
    run_script('calc_auction_top5_wind.py')
    run_script('update_html_core.py')
    run_script('update_html_wind.py')
    run_script('morning_update.py', '--align')
    run_script('update_adjs_shoot.py', '--ingest', 'adjs_latest.json')
    run_script('update_updown_curve.py')

    # 完整性校验：不通过则报错，阻止部署
    run_script('verify_daily.py')

    s = open(HTML, encoding='utf-8').read()
    m = re.search(r'var auDates = (\[.*?\]);', s, re.S)
    final_latest = json.loads(m.group(1))[-1]
    if final_latest != latest[5:]:
        raise RuntimeError('网页末日 %s != 日历 %s' % (final_latest, latest[5:]))

    os.makedirs(SITE, exist_ok=True)
    shutil.copy(HTML, os.path.join(SITE, 'index.html'))
    log('✓ 完成，已生成 site/index.html（%s）' % latest)


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        log('✗ 失败: %s' % e)
        import traceback
        traceback.print_exc()
        sys.exit(1)
