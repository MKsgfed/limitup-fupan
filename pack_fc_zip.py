# -*- coding: utf-8 -*-
"""把 cloud_repo 打包成阿里云 FC 可直接上传的 zip（排除版本控制与开发脚本）"""
import os, zipfile

SRC = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(SRC, 'fc_bundle.zip')
EXCLUDE_DIRS = {'.git', '.github', '__pycache__', '_cloud_test', '_bak_kpl_switch', '_whl', '_vendor'}
EXCLUDE_FILES = {'pack_fc_zip.py', 'fc_bundle.zip', 'aliyun_handler_oss2_bak.py',
                 'aliyun_handler_multifile_bak.py', 'deploy_github_pages.py',
                 'deploy_cloudflare.py', '_test_fc3.py', 'template.yml',
                 'github_pages_bundle.zip'}

n = 0
with zipfile.ZipFile(OUT, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    for root, dirs, files in os.walk(SRC):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for fn in files:
            if fn in EXCLUDE_FILES or fn.endswith('.pyc'):
                continue
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, SRC).replace('\\', '/')
            z.write(p, rel)
            n += 1
print('已打包 %d 个文件 -> %s (%.2f MB)' % (n, OUT, os.path.getsize(OUT) / 1024 / 1024))
