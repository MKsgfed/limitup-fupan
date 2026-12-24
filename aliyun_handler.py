# -*- coding: utf-8 -*-
"""阿里云函数计算 FC 入口：定时取数 + 直传 Cloudflare Pages

网页固定地址：https://limitup-fupan.pages.dev（不经 GitHub、不经阿里云默认域名）。
OSS 仅用于保存每日状态（state/），另存一份 index.html 备份。

触发器：
  - Timer 9:26 / 15:35（北京时间）：cloud_daily.py 收盘/全量更新
  - Timer 9:28 / 16:40（北京时间）：cloud_morning.py 竞价兜底 / 收盘兜底
  - HTTP GET /health、/diag；?refresh=<REFRESH_TOKEN>&mode=daily|morning 手动触发

环境变量：
  OSS_BUCKET / OSS_ENDPOINT         OSS 状态存储（用 RAM 角色 STS，勿填无效 AK/SK）
  CLOUDFLARE_ACCOUNT_ID             Cloudflare 账户 ID
  CLOUDFLARE_API_TOKEN              Cloudflare Pages: Edit 权限令牌
  CLOUDFLARE_PROJECT_NAME           默认 limitup-fupan
  REFRESH_TOKEN                     可选，HTTP 手动触发口令
  ALIBABA_CLOUD_ACCESS_KEY_ID / SECRET  可选；留空则用函数 RAM 角色 STS
"""
import base64
import email.utils
import hashlib
import hmac
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

WORK = '/tmp/limitup_work'

# ---------------------------------------------------------------------------
# 内嵌纯标准库 OSS V1 客户端（兼容 oss2 的 Bucket/Auth/StsAuth/ObjectIterator）
# ---------------------------------------------------------------------------
class _Credentials:
    def __init__(self, ak, sk, token=None):
        self.ak, self.sk, self.token = ak, sk, token


def Auth(ak, sk):
    return _Credentials(ak, sk, None)


def StsAuth(ak, sk, token):
    return _Credentials(ak, sk, token)


class _ObjectResult:
    def __init__(self, data):
        self._data = data

    def read(self):
        return self._data


class _Obj:
    def __init__(self, key):
        self.key = key


_SUBRESOURCES = frozenset([
    'acl', 'uploads', 'location', 'cors', 'logging', 'website', 'referer',
    'lifecycle', 'delete', 'append', 'position', 'security-token', 'qos',
    'stat', 'bucketInfo', 'objectInfo', 'objectMeta', 'restore', 'comp',
    'status', 'symlink', 'callback', 'callback-var', 'tagging', 'encryption',
    'versions', 'versioning', 'versionId', 'policy', 'requestPayment',
    'x-oss-process', 'response-content-type', 'response-content-language',
    'response-cache-control', 'response-expires', 'response-content-disposition',
    'response-content-encoding', 'uploadId', 'partNumber', 'group', 'link',
    'live', 'vod', 'startTime', 'endTime', 'style', 'styleName',
    'continuation-token', 'inventory', 'inventoryId', 'worm', 'wormId',
    'replication', 'cname', 'metaQuery', 'resourceGroup',
])


class Bucket:
    def __init__(self, auth, endpoint, bucket_name, secure=False):
        self.cred = auth
        self.bucket = bucket_name
        ep = endpoint.strip().rstrip('/')
        if '://' in ep:
            secure = ep.startswith('https://')
            ep = ep.split('://', 1)[1]
        self.host = '%s.%s' % (bucket_name, ep)
        self.scheme = 'https' if secure else 'http'

    def _sign(self, method, key, headers, params=None):
        h = {k.lower(): str(v) for k, v in (headers or {}).items()}
        if self.cred.token:
            h['x-oss-security-token'] = self.cred.token
        date = h.get('x-oss-date') or h.get('date') or email.utils.formatdate(usegmt=True)
        h['date'] = date
        canon_headers = ''.join('%s:%s\n' % (k, h[k])
                                for k in sorted(h) if k.startswith('x-oss-'))
        resource = '/%s/%s' % (self.bucket, key)
        if params:
            sub = sorted((k, v) for k, v in params.items()
                         if v is not None and k in _SUBRESOURCES)
            if sub:
                resource += '?' + '&'.join(k + ('=' + str(v) if v else '') for k, v in sub)
        string_to_sign = '\n'.join([
            method, h.get('content-md5', ''), h.get('content-type', ''),
            date, canon_headers + resource])
        sig = base64.b64encode(hmac.new(self.cred.sk.encode('utf-8'),
                                        string_to_sign.encode('utf-8'),
                                        hashlib.sha1).digest()).decode('ascii')
        h['authorization'] = 'OSS %s:%s' % (self.cred.ak, sig)
        return h

    def _request(self, method, key, data=None, headers=None, params=None, timeout=25):
        path = '/' + urllib.parse.quote(key, safe='/-_.~')
        url = '%s://%s%s' % (self.scheme, self.host, path)
        if params:
            url += '?' + urllib.parse.urlencode(params)
        h = self._sign(method, key, headers, params)
        if isinstance(data, str):
            data = data.encode('utf-8')
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = ''
            try:
                body = e.read().decode('utf-8', 'replace')[:600]
            except Exception:
                pass
            code = msg = ''
            try:
                root = ET.fromstring(body)
                code = root.findtext('Code') or ''
                msg = root.findtext('Message') or ''
            except Exception:
                pass
            raise RuntimeError('OSS HTTP %s %s (%s %s) Code=%s Message=%s'
                               % (e.code, e.reason, method, path, code, msg or body[:200]))

    def get_object(self, key):
        r = self._request('GET', key)
        return _ObjectResult(r.read())

    def get_object_to_file(self, key, dst):
        with open(dst, 'wb') as f:
            f.write(self.get_object(key).read())

    def put_object(self, key, content, headers=None):
        h = dict(headers or {})
        h.setdefault('Content-Type', 'application/octet-stream')
        return self._request('PUT', key, data=content, headers=h)

    def put_object_from_file(self, key, path):
        return self.put_object(key, open(path, 'rb').read())


def ObjectIterator(bucket, prefix='', max_keys=1000):
    marker = ''
    while True:
        params = {'prefix': prefix, 'max-keys': max_keys}
        if marker:
            params['marker'] = marker
        root = ET.fromstring(bucket._request('GET', '', params=params).read())
        ns = ''
        if root.tag.startswith('{'):
            ns = root.tag.split('}')[0] + '}'
        items = root.findall(ns + 'Contents')
        for it in items:
            k = it.findtext(ns + 'Key')
            if k:
                yield _Obj(k)
        if root.findtext(ns + 'IsTruncated') != 'true':
            break
        marker = root.findtext(ns + 'NextMarker') or (items[-1].findtext(ns + 'Key') if items else '')
        if not marker:
            break


oss2 = sys.modules[__name__]  # 使 run_update 中的 oss2.* 指向本文件内嵌实现
# ---------------------------------------------------------------------------


def log(*a):
    print('[aliyun_fc]', *a, flush=True)


def get_bucket(context):
    bucket_name = os.environ['OSS_BUCKET']
    endpoint = os.environ['OSS_ENDPOINT']
    # 优先用函数 RAM 角色的 STS 临时凭证；环境变量 AK/SK 仅作兜底
    cred = getattr(context, 'credentials', None)
    if cred and getattr(cred, 'access_key_id', None):
        auth = StsAuth(cred.access_key_id, cred.access_key_secret,
                       getattr(cred, 'security_token', None))
    else:
        ak = os.environ.get('ALIBABA_CLOUD_ACCESS_KEY_ID')
        sk = os.environ.get('ALIBABA_CLOUD_ACCESS_KEY_SECRET')
        if not (ak and sk):
            raise RuntimeError('缺少 OSS 凭证：请为函数绑定 RAM 角色（含 OSS 权限）')
        auth = Auth(ak, sk)
    return Bucket(auth, endpoint, bucket_name)


def resp(status, body, content_type='text/html; charset=utf-8'):
    h = {'Content-Type': content_type,
         'Cache-Control': 'no-cache, no-store, must-revalidate'}
    return {'statusCode': status, 'headers': h, 'isBase64Encoded': False, 'body': body}


def is_http_event(event):
    return isinstance(event, dict) and ('httpMethod' in event or 'requestContext' in event
                                        or 'rawPath' in event)


def http_method_path(event):
    """兼容 FC 3.0 内置运行时（requestContext.http）与 2.0（顶层字段）"""
    rc = event.get('requestContext') or {}
    h = rc.get('http') if isinstance(rc, dict) else None
    h = h or {}
    method = (event.get('httpMethod') or h.get('method') or 'GET').upper()
    path = (h.get('path') or event.get('rawPath') or event.get('path') or '/')
    return method, path


def handle_http(event, context):
    method, path = http_method_path(event)
    query = event.get('queryParameters') or {}
    log('HTTP', method, path)

    if path in ('/health', '/healthz'):
        return resp(200, json.dumps({'ok': True, 'service': 'limitup-updater',
                                     'page': 'https://limitup-fupan.pages.dev',
                                     'cf_token': bool(os.environ.get('CLOUDFLARE_API_TOKEN'))}),
                    'application/json; charset=utf-8')
    if path == '/diag':
        info = {'ok': True, 'bucket': os.environ.get('OSS_BUCKET'),
                'endpoint': os.environ.get('OSS_ENDPOINT'),
                'has_ak': bool(os.environ.get('ALIBABA_CLOUD_ACCESS_KEY_ID')),
                'has_sts': bool(getattr(getattr(context, 'credentials', None), 'access_key_id', None)),
                'cf_account': bool(os.environ.get('CLOUDFLARE_ACCOUNT_ID')),
                'cf_token': bool(os.environ.get('CLOUDFLARE_API_TOKEN')),
                'cf_project': os.environ.get('CLOUDFLARE_PROJECT_NAME', 'limitup-fupan'),
                'code_dir': os.environ.get('FC_CODE_DIR', os.path.dirname(os.path.abspath(__file__)))}
        try:
            b = get_bucket(context)
            info['oss_list_count'] = len(list(ObjectIterator(b, prefix='state/')))
            info['oss_list_ok'] = True
        except Exception as e:
            info['oss_list_ok'] = False
            info['oss_list_error'] = str(e)[:300]
        try:
            b = get_bucket(context)
            b.put_object('state/.diag_probe', b'ok')
            info['oss_put_ok'] = True
        except Exception as e:
            info['oss_put_ok'] = False
            info['oss_put_error'] = str(e)[:300]
        info['oss_ok'] = info['oss_list_ok'] and info['oss_put_ok']
        return resp(200, json.dumps(info, ensure_ascii=False), 'application/json; charset=utf-8')
    if path == '/favicon.ico':
        return resp(204, '')
    if method not in ('GET', 'HEAD'):
        return resp(405, 'Method Not Allowed', 'text/plain; charset=utf-8')

    token = os.environ.get('REFRESH_TOKEN')
    if token and query.get('refresh') == token:
        try:
            mode = 'morning' if query.get('mode') == 'morning' else 'daily'
            result = run_update(context, mode)
            return resp(200, json.dumps({'ok': True, **result}, ensure_ascii=False),
                        'application/json; charset=utf-8')
        except Exception as e:
            log('refresh 失败:', repr(e))
            return resp(500, json.dumps({'ok': False, 'error': str(e)[:400]}, ensure_ascii=False),
                        'application/json; charset=utf-8')

    return resp(200, 'Cloudflare Pages: https://limitup-fupan.pages.dev\n',
                'text/plain; charset=utf-8')


# ---------------------------------------------------------------------------
# Cloudflare Pages Direct Upload（纯标准库，无需 blake3 / wrangler）
# ---------------------------------------------------------------------------
CF_API = 'https://api.cloudflare.com/client/v4'


def _cf_api(method, path, token, payload=None, raw=None, content_type=None):
    data = raw if raw is not None else (
        json.dumps(payload).encode('utf-8') if payload is not None else None)
    headers = {'Authorization': 'Bearer ' + token, 'User-Agent': 'limitup-fc-pages/1.0'}
    if content_type:
        headers['Content-Type'] = content_type
    elif raw is None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(CF_API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            body = r.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError('Cloudflare %s %s -> HTTP %s: %s'
                           % (method, path, e.code, e.read().decode('utf-8', 'replace')[:600]))


def _cf_multipart(fields, files):
    boundary = '----limitup' + uuid.uuid4().hex
    out = bytearray()
    for name, value in fields.items():
        out += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                % (boundary, name, value)).encode('utf-8')
    for name, filename, ctype, data in files:
        out += ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
                % (boundary, name, filename)).encode('utf-8')
        out += ('Content-Type: %s\r\n\r\n' % ctype).encode('utf-8')
        out += data + b'\r\n'
    out += ('--%s--\r\n' % boundary).encode('ascii')
    return bytes(out), 'multipart/form-data; boundary=' + boundary


def deploy_cloudflare(site_dir):
    account = os.environ['CLOUDFLARE_ACCOUNT_ID'].strip()
    token = os.environ['CLOUDFLARE_API_TOKEN'].strip()
    project = os.environ.get('CLOUDFLARE_PROJECT_NAME', 'limitup-fupan').strip()
    assets = {}
    for root, dirs, files in os.walk(site_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
        for fn in sorted(files):
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, site_dir).replace('\\', '/')
            raw = open(p, 'rb').read()
            ext = os.path.splitext(fn)[1].lstrip('.').lower()
            try:
                import blake3
                h = blake3.blake3(base64.b64encode(raw) + ext.encode('utf-8')).hexdigest()
            except ImportError:
                h = hashlib.sha256(base64.b64encode(raw) + ext.encode('utf-8')).hexdigest()
            assets[rel] = {
                'key': h[:32], 'raw': raw,
                'contentType': mimetypes.guess_type(fn)[0] or 'application/octet-stream',
            }
    if 'index.html' not in assets:
        raise RuntimeError('site/index.html 不存在，拒绝部署')
    manifest = {'/' + rel: a['key'] for rel, a in assets.items()}
    keys = sorted(set(manifest.values()))
    jwt = _cf_api('GET', '/accounts/%s/pages/projects/%s/upload-token' % (account, project),
                  token)['result']['jwt']
    missing = []
    for i in range(0, len(keys), 50):
        missing.extend(_cf_api('POST', '/pages/assets/check-missing', jwt,
                               {'hashes': keys[i:i + 50]}).get('result') or [])
    by_key = {}
    for a in assets.values():
        by_key.setdefault(a['key'], a)
    batch, batch_bytes = [], 0
    for key in sorted(set(missing)):
        a = by_key[key]
        item = {'base64': True, 'key': key,
                'metadata': {'contentType': a['contentType']},
                'value': base64.b64encode(a['raw']).decode('ascii')}
        if batch and batch_bytes + len(a['raw']) > 3 * 1024 * 1024:
            j = _cf_api('POST', '/pages/assets/upload', jwt, batch)
            if (j.get('result') or {}).get('unsuccessful_keys'):
                raise RuntimeError('CF 资产上传失败: %s' % j['result']['unsuccessful_keys'])
            batch, batch_bytes = [], 0
        batch.append(item)
        batch_bytes += len(a['raw'])
    if batch:
        j = _cf_api('POST', '/pages/assets/upload', jwt, batch)
        if (j.get('result') or {}).get('unsuccessful_keys'):
            raise RuntimeError('CF 资产上传失败: %s' % j['result']['unsuccessful_keys'])
    body, ctype = _cf_multipart(
        {'manifest': json.dumps(manifest, separators=(',', ':'))},
        [('_headers', '_headers', 'text/plain',
          b'/*\n  Cache-Control: no-cache, no-store, must-revalidate, max-age=0\n')])
    result = _cf_api('POST', '/accounts/%s/pages/projects/%s/deployments' % (account, project),
                     token, raw=body, content_type=ctype)['result']
    url = result.get('url')
    log('✓ 已发布 Cloudflare Pages:', url)
    return url


def run_update(context, mode='daily'):
    bucket = get_bucket(context)
    t0 = time.time()
    src = os.environ.get('FC_CODE_DIR', os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isfile(os.path.join(src, 'cloud_daily.py')):
        raise RuntimeError('代码包缺少 cloud_daily.py，请上传完整 fc_bundle.zip')
    os.makedirs(WORK, exist_ok=True)
    # 首次启动：从代码包整包初始化（含所有 .json/.csv/.html/site 种子），随后由 OSS state/ 覆盖
    if not os.path.isfile(os.path.join(WORK, 'limitup_premium_trend.html')):
        shutil.copytree(src, WORK, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('.git', '.github', '__pycache__',
                                                      '*.zip', 'aliyun_handler.py'))
        log('已从代码包初始化工作目录', WORK)
    # 每次用代码包覆盖 .py 脚本；缺失的 .json/.csv/.html 种子从代码包补齐（不覆盖已有状态）
    for fn in os.listdir(src):
        sp = os.path.join(src, fn)
        dp = os.path.join(WORK, fn)
        if not os.path.isfile(sp):
            continue
        if fn.endswith('.py') and fn != 'aliyun_handler.py':
            shutil.copy2(sp, dp)
        elif fn.endswith(('.json', '.csv', '.html')) and not os.path.exists(dp):
            shutil.copy2(sp, dp)
    log('工作目录就绪', WORK, 'mode=', mode)

    # 1. 从 OSS state/ 拉取上次运行状态（覆盖代码包种子）
    restored = 0
    try:
        for obj in ObjectIterator(bucket, prefix='state/'):
            rel = obj.key[len('state/'):]
            if not rel:
                continue
            dst = os.path.join(WORK, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            bucket.get_object_to_file(obj.key, dst)
            restored += 1
        log('从 OSS 恢复状态文件', restored, '个')
    except Exception as e:
        log('⚠ 从 OSS 恢复 state/ 失败，改用代码包种子继续:', str(e)[:300])

    # 2. 执行更新（内部含校验，失败即抛异常，不上传半截数据）
    script = 'cloud_morning.py' if mode == 'morning' else 'cloud_daily.py'
    r = subprocess.run([sys.executable, script], cwd=WORK,
                       capture_output=True, text=True, timeout=540)
    for line in (r.stdout or '').strip().splitlines()[-12:]:
        log(line)
    if r.returncode != 0:
        raise RuntimeError('%s 失败，未发布: %s' % (script, (r.stderr or r.stdout)[-800:]))

    # 3. 回写变更文件到 OSS state/
    synced = 0
    for root, dirs, files in os.walk(WORK):
        dirs[:] = [d for d in dirs if d not in ('.git', '.github', '__pycache__', 'site')]
        for fn in files:
            p = os.path.join(root, fn)
            if os.path.getmtime(p) < t0 - 2:
                continue
            rel = os.path.relpath(p, WORK).replace('\\', '/')
            bucket.put_object_from_file('state/' + rel, p)
            synced += 1
    log('回写 OSS state/ 文件', synced, '个')

    # 4. 直传 Cloudflare Pages（最终唯一网页入口）
    content = open(os.path.join(WORK, 'site', 'index.html'), 'rb').read()
    try:
        bucket.put_object('index.html', content,
                          headers={'Content-Type': 'text/html; charset=utf-8',
                                   'Cache-Control': 'no-cache, no-store, must-revalidate'})
    except Exception as e:
        log('⚠ OSS 备份 index.html 失败（不影响 CF 发布）:', str(e)[:200])
    page_url = deploy_cloudflare(os.path.join(WORK, 'site'))
    return {'status': 'ok', 'mode': mode, 'synced': synced,
            'page_url': page_url, 'seconds': round(time.time() - t0, 1)}


def handler(event, context):
    if isinstance(event, (str, bytes)):
        try:
            event = json.loads(event.decode('utf-8') if isinstance(event, bytes) else event)
        except Exception:
            pass
    if is_http_event(event):
        try:
            return handle_http(event, context)
        except Exception as e:
            log('HTTP 处理异常:', repr(e))
            return resp(500, json.dumps(
                {'ok': False, 'error': str(e)[:600],
                 'event_keys': list(event.keys()) if isinstance(event, dict) else str(type(event))},
                ensure_ascii=False), 'application/json; charset=utf-8')
    # 按北京时间判定模式：12 点前只跑竞价晨更，12 点后跑收盘全量
    bj_hour = (time.gmtime(time.time() + 8 * 3600)).tm_hour
    mode = 'morning' if bj_hour < 12 else 'daily'
    return run_update(context, mode)
