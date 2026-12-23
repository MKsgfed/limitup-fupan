# -*- coding: utf-8 -*-
"""云端兼容层：仅提供 update_updown_curve.py 所需的本地工具函数，不含同花顺CLI依赖。"""
import os, json, glob
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.abspath(__file__))
WINDOW = 40


def log(*a):
    print('[daily_update:cloud]', *a, flush=True)


def bj(ms):
    return datetime.fromtimestamp(ms / 1000, TZ).strftime('%Y-%m-%d')


def ms_of(dstr):
    return int(datetime.strptime(dstr, '%Y-%m-%d').replace(tzinfo=TZ).timestamp() * 1000)


def get_calendar():
    d = json.load(open(os.path.join(BASE, 'cal_probe.json'), encoding='utf-8'))
    return [bj(x['date_ms']) for x in d['data']['item']]


def load_bars():
    bars = {}
    for pat in ['mb_hist_*.json', 'mbh_new_*.json', 'mbh_add_*.json', 'k_new_*.json']:
        for f in glob.glob(os.path.join(BASE, pat)):
            try:
                d = json.load(open(f, encoding='utf-8'))
            except Exception:
                continue
            if not d.get('ok'):
                continue
            for g in d['data']['item']:
                cur = bars.setdefault(g['thscode'], {})
                for b in g['item']:
                    cur[bj(b['date_ms'])] = b
    return bars


def run_cli(*args, **kwargs):
    raise RuntimeError('云端环境不提供同花顺CLI，请检查数据文件是否完整')
