# -*- coding: utf-8 -*-
"""阿里云函数计算 FC 入口（单文件自包含版）：定时更新 + HTTP 网页入口

只依赖 Python 标准库；可直接把本文件全部内容粘贴到 FC 控制台「代码」在线编辑器，
无需上传 ZIP、无需 oss_mini.py / oss2 / requirements.txt。

一个函数挂三类触发器：
  - 定时 15:35 / 16:40（北京时间）：跑 cloud_daily.py 增量更新，回写 OSS state/ 并发布 index.html
  - HTTP 匿名 GET：直接返回 OSS 上的 index.html（手机打开 fcapp.run 默认域名即可看页面）
  - HTTP GET /health：健康检查；/diag：诊断；?refresh=<REFRESH_TOKEN>：手动触发一次更新

环境变量：
  OSS_BUCKET       Bucket 名（如 wuhufupan）
  OSS_ENDPOINT     同地域内网 Endpoint（如 oss-cn-shenzhen-internal.aliyuncs.com）
  REFRESH_TOKEN    可选，设置后允许 ?refresh=<token> 触发更新
  ALIBABA_CLOUD_ACCESS_KEY_ID / SECRET  可选；不填则用函数 RAM 角色的 STS 临时凭证
"""
import base64
import email.utils
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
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
    ak = os.environ.get('ALIBABA_CLOUD_ACCESS_KEY_ID')
    sk = os.environ.get('ALIBABA_CLOUD_ACCESS_KEY_SECRET')
    if ak and sk:
        auth = Auth(ak, sk)
    else:
        cred = getattr(getattr(context, 'credentials', None), 'access_key_id', None)
        if not cred:
            raise RuntimeError('缺少 OSS 凭证：请为函数绑定 RAM 角色（含 OSS 权限）')
        auth = StsAuth(cred, context.credentials.access_key_secret,
                       context.credentials.security_token)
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


def read_index(bucket):
    """从 OSS 读取 index.html；本地代码包 site/index.html 兜底"""
    try:
        return bucket.get_object('index.html').read().decode('utf-8', 'replace')
    except Exception as e:
        log('OSS 读取 index.html 失败: %s' % str(e)[:200])
    src = os.environ.get('FC_CODE_DIR', os.path.dirname(os.path.abspath(__file__)))
    local = os.path.join(src, 'site', 'index.html')
    if os.path.isfile(local):
        return open(local, encoding='utf-8').read()
    raise RuntimeError('OSS 与代码包中均无 index.html：' + str(e)[:200])


def handle_http(event, context):
    method, path = http_method_path(event)
    query = event.get('queryParameters') or {}
    log('HTTP', method, path)

    if path in ('/health', '/healthz'):
        return resp(200, json.dumps({'ok': True, 'service': 'limitup-premium-trend',
                                     'mode': 'single-file'}),
                    'application/json; charset=utf-8')
    if path == '/diag':
        info = {'ok': True, 'bucket': os.environ.get('OSS_BUCKET'),
                'endpoint': os.environ.get('OSS_ENDPOINT'),
                'has_ak': bool(os.environ.get('ALIBABA_CLOUD_ACCESS_KEY_ID')),
                'has_sts': bool(getattr(getattr(context, 'credentials', None), 'access_key_id', None)),
                'code_dir': os.environ.get('FC_CODE_DIR', os.path.dirname(os.path.abspath(__file__))),
                'files': os.listdir(os.environ.get('FC_CODE_DIR',
                                                   os.path.dirname(os.path.abspath(__file__))))[:30]}
        try:
            b = get_bucket(context)
            info['oss_index_bytes'] = len(b.get_object('index.html').read())
            info['oss_get_ok'] = True
        except Exception as e:
            info['oss_get_ok'] = False
            info['oss_get_error'] = str(e)[:300]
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
        info['oss_ok'] = info['oss_get_ok'] and info['oss_list_ok'] and info['oss_put_ok']
        return resp(200, json.dumps(info, ensure_ascii=False), 'application/json; charset=utf-8')
    if path == '/favicon.ico':
        return resp(204, '')
    if method not in ('GET', 'HEAD'):
        return resp(405, 'Method Not Allowed', 'text/plain; charset=utf-8')

    token = os.environ.get('REFRESH_TOKEN')
    if token and query.get('refresh') == token:
        try:
            result = run_update(context)
            return resp(200, json.dumps({'ok': True, **result}, ensure_ascii=False),
                        'application/json; charset=utf-8')
        except Exception as e:
            log('refresh 失败:', repr(e))
            return resp(500, json.dumps({'ok': False, 'error': str(e)[:400]}, ensure_ascii=False),
                        'application/json; charset=utf-8')

    bucket = get_bucket(context)
    html = read_index(bucket)
    return resp(200, '' if method == 'HEAD' else html)


def run_update(context):
    bucket = get_bucket(context)
    t0 = time.time()
    src = os.environ.get('FC_CODE_DIR', os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isfile(os.path.join(WORK, 'cloud_daily.py')):
        if not os.path.isfile(os.path.join(src, 'cloud_daily.py')):
            raise RuntimeError('代码包缺少 cloud_daily.py；当前为单文件网页入口模式，'
                               '如需自动更新请上传完整 fc_bundle.zip')
        shutil.copytree(src, WORK, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('.git', '.github', 'aliyun_handler.py'))
        log('已从代码包初始化工作目录', WORK)

    # 1. 从 OSS state/ 拉取上次运行状态（覆盖代码包种子）；权限不足时仍可用代码包种子继续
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

    # 2. 执行云端每日更新（内部含校验，失败即抛异常，不上传半截数据）
    r = subprocess.run([sys.executable, 'cloud_daily.py'], cwd=WORK,
                       capture_output=True, text=True, timeout=540)
    for line in (r.stdout or '').strip().splitlines()[-12:]:
        log(line)
    if r.returncode != 0:
        raise RuntimeError('cloud_daily.py 失败，未更新 OSS: ' + (r.stderr or r.stdout)[-800:])

    # 3. 把本次变更的文件回写 OSS state/（按 mtime 筛选）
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

    # 4. 发布页面（HTTP 入口直接从 OSS 读取，不依赖 OSS 公网默认域名）
    content = open(os.path.join(WORK, 'site', 'index.html'), 'rb').read()
    bucket.put_object('index.html', content,
                      headers={'Content-Type': 'text/html; charset=utf-8',
                               'Cache-Control': 'no-cache, no-store, must-revalidate'})
    log('✓ 已发布 index.html 到 OSS, 耗时 %.1fs' % (time.time() - t0))
    return {'status': 'ok', 'synced': synced, 'seconds': round(time.time() - t0, 1)}


def handler(event, context):
    # 兼容 FC 可能以字符串形式传入 JSON 事件的情况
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
    return run_update(context)
