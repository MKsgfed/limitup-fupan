# -*- coding: utf-8 -*-
"""把 site/ 发布到 Cloudflare Pages（Direct Upload，纯 REST API，无需 Wrangler）。

本地：
  CLOUDFLARE_API_TOKEN=... CLOUDFLARE_ACCOUNT_ID=... python deploy_cloudflare.py
GitHub Actions：同名 secrets 注入后直接运行。
"""
import base64
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.request
import uuid

API = "https://api.cloudflare.com/client/v4"
ROOT = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(ROOT, "site")


def api(method, path, token, payload=None, raw=None, content_type=None):
    url = API + path
    data = raw if raw is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
    headers = {"Authorization": "Bearer " + token, "User-Agent": "limitup-pages-deployer/1.0"}
    if content_type:
        headers["Content-Type"] = content_type
    elif raw is None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            body = r.read()
            return r.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(body)
        except Exception:
            err = {"raw": body[:500]}
        raise RuntimeError("Cloudflare %s %s -> HTTP %s: %s" % (method, path, e.code, json.dumps(err, ensure_ascii=False)[:800]))


def ensure_project(account, token, name):
    path = "/accounts/%s/pages/projects/%s" % (account, name)
    try:
        _, j = api("GET", path, token)
        print("[CF] 项目已存在：%s" % j["result"]["subdomain"])
        return j["result"]
    except RuntimeError as e:
        if "HTTP 404" not in str(e):
            raise
    _, j = api("POST", "/accounts/%s/pages/projects" % account, token,
               {"name": name, "production_branch": "main"})
    r = j["result"]
    print("[CF] 已创建项目：%s" % r["subdomain"])
    return r


def asset_key(raw, ext):
    # Cloudflare/Wrangler 推荐：blake3(base64(bytes)+extension) 的前 32 个十六进制字符
    try:
        import blake3
        h = blake3.blake3(base64.b64encode(raw) + ext.encode("utf-8")).hexdigest()
    except ImportError:
        # 仅用于同一部署内的去重；key 与上传值一致即可被 Pages 接受
        import hashlib
        h = hashlib.sha256(base64.b64encode(raw) + ext.encode("utf-8")).hexdigest()
        print("[CF] 未安装 blake3，本次用 sha256 key（安装 blake3 可与 Wrangler 去重）")
    return h[:32]


def multipart(fields, files):
    boundary = "----limitup" + uuid.uuid4().hex
    out = bytearray()
    for name, value in fields.items():
        out += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" %
                (boundary, name, value)).encode("utf-8")
    for name, filename, content_type, data in files:
        out += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n" %
                (boundary, name, filename)).encode("utf-8")
        out += ("Content-Type: %s\r\n\r\n" % content_type).encode("utf-8")
        out += data + b"\r\n"
    out += ("--%s--\r\n" % boundary).encode("ascii")
    return bytes(out), "multipart/form-data; boundary=" + boundary


def deploy(account, token, project):
    if not os.path.isfile(os.path.join(SITE, "index.html")):
        raise SystemExit("site/index.html 不存在")
    assets = {}
    for root, dirs, files in os.walk(SITE):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fn in sorted(files):
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, SITE).replace(os.sep, "/")
            raw = open(p, "rb").read()
            ext = os.path.splitext(fn)[1].lstrip(".").lower()
            key = asset_key(raw, ext)
            assets[rel] = {
                "key": key,
                "raw": raw,
                "contentType": mimetypes.guess_type(fn)[0] or "application/octet-stream",
            }
    manifest = {"/" + rel: a["key"] for rel, a in assets.items()}
    keys = sorted(set(manifest.values()))
    print("[CF] 待部署 %d 个文件，%d 个唯一资产" % (len(assets), len(keys)))

    # 1. 获取短时资产上传 JWT
    _, j = api("GET", "/accounts/%s/pages/projects/%s/upload-token" % (account, project), token)
    upload_token = j["result"]["jwt"]

    # 2. 检查缺失资产
    missing = []
    for i in range(0, len(keys), 50):
        _, j = api("POST", "/pages/assets/check-missing", upload_token,
                   {"hashes": keys[i:i + 50]})
        missing.extend(j.get("result") or [])
    missing_set = set(missing)
    print("[CF] 缺失资产 %d 个" % len(missing_set))

    # 3. 上传缺失资产（按字节数组分批，控制请求体）
    by_key = {}
    for a in assets.values():
        by_key.setdefault(a["key"], a)
    batch, batch_bytes = [], 0
    for key in sorted(missing_set):
        a = by_key[key]
        item = {
            "base64": True,
            "key": key,
            "metadata": {"contentType": a["contentType"]},
            "value": base64.b64encode(a["raw"]).decode("ascii"),
        }
        if batch and batch_bytes + len(a["raw"]) > 3 * 1024 * 1024:
            _, j = api("POST", "/pages/assets/upload", upload_token, batch)
            if (j.get("result") or {}).get("unsuccessful_keys"):
                raise RuntimeError("资产上传失败：%s" % j["result"]["unsuccessful_keys"])
            batch, batch_bytes = [], 0
        batch.append(item)
        batch_bytes += len(a["raw"])
    if batch:
        _, j = api("POST", "/pages/assets/upload", upload_token, batch)
        if (j.get("result") or {}).get("unsuccessful_keys"):
            raise RuntimeError("资产上传失败：%s" % j["result"]["unsuccessful_keys"])
    print("[CF] 资产上传完成")

    # 4. 创建生产部署；index.html 不缓存，确保更新后立刻可见
    headers_data = b"/*\n  Cache-Control: no-cache, no-store, must-revalidate, max-age=0\n"
    body, ctype = multipart(
        {"manifest": json.dumps(manifest, separators=(",", ":"))},
        [("_headers", "_headers", "text/plain", headers_data)],
    )
    _, j = api("POST", "/accounts/%s/pages/projects/%s/deployments" % (account, project),
               token, raw=body, content_type=ctype)
    result = j["result"]
    url = result.get("url")
    print("[CF] 部署成功：%s" % url)
    return url


def main():
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    project = os.environ.get("CLOUDFLARE_PROJECT_NAME", "limitup-fupan").strip()
    if not account or not token:
        raise SystemExit("缺少 CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN 环境变量")
    ensure_project(account, token, project)
    url = deploy(account, token, project)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("page_url=%s\n" % url)


if __name__ == "__main__":
    main()
