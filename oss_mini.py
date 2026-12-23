# -*- coding: utf-8 -*-
"""纯标准库 OSS 最小客户端（V1 签名），兼容 aliyun_handler.py 用到的 oss2 接口。

仅依赖 Python 标准库，避免 FC 内置运行时未安装 requirements.txt 导致 502。
支持 AK/SK 与 STS 临时凭证（x-oss-security-token），支持内网 Endpoint。
"""
import base64
import email.utils
import hashlib
import hmac
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


class _Credentials:
    def __init__(self, ak, sk, token=None):
        self.ak = ak
        self.sk = sk
        self.token = token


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
        return urllib.request.urlopen(req, timeout=timeout)

    def get_object(self, key):
        r = self._request('GET', key)
        return _ObjectResult(r.read())

    def get_object_to_file(self, key, dst):
        data = self.get_object(key).read()
        with open(dst, 'wb') as f:
            f.write(data)

    def put_object(self, key, content, headers=None):
        h = dict(headers or {})
        h.setdefault('Content-Type', 'application/octet-stream')
        return self._request('PUT', key, data=content, headers=h)

    def put_object_from_file(self, key, path):
        return self.put_object(key, open(path, 'rb').read())


def ObjectIterator(bucket, prefix='', max_keys=1000):
    """兼容 oss2.ObjectIterator，按 prefix 列举对象，返回带 .key 的迭代器。"""
    marker = ''
    while True:
        params = {'prefix': prefix, 'max-keys': max_keys}
        if marker:
            params['marker'] = marker
        r = bucket._request('GET', '', params=params)
        root = ET.fromstring(r.read())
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
