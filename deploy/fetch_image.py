"""不用 Docker，把 ghcr.io 上的镜像（指定架构）下载成 `docker load` 能导入的 tar。

用法：python fetch_image.py <owner/repo> <tag> <输出.tar> [--arch arm64] [--name 本地镜像名:tag]
代理：读 HTTPS_PROXY 环境变量（本机走 Clash 127.0.0.1:7890）。
"""
import argparse
import hashlib
import io
import json
import os
import sys
import tarfile
import urllib.request

REG = "https://ghcr.io"
ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])


def opener():
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    handlers = [urllib.request.ProxyHandler({"https": proxy} if proxy else {})]
    return urllib.request.build_opener(*handlers)


OP = opener()


def get(url, token, accept=None):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    if accept:
        req.add_header("Accept", accept)
    return OP.open(req, timeout=60)


def download_blob(url, token, path, size, hexd, i, tries=8):
    """断了就从断点续传（Range），下完校验 sha256。"""
    attempt = 0
    while True:
        have = os.path.getsize(path) if os.path.exists(path) else 0
        if have < size:
            attempt += 1
            if attempt > tries * 10:
                sys.exit(f"第 {i} 层下载失败")
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
            if have:
                req.add_header("Range", f"bytes={have}-")
            try:
                with OP.open(req, timeout=60) as r, open(path, "ab" if have else "wb") as f:
                    if have and r.status != 206:  # 服务器不认续传，从头来
                        f.seek(0)
                        f.truncate()
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
            except Exception as e:  # noqa: BLE001  网络断了就重试
                print(f"第 {i} 层第 {attempt} 次中断：{e}", flush=True)
            continue  # 没下完（含连接被提前关掉）就接着续传
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() == hexd:
            return
        os.remove(path)
        sys.exit(f"第 {i} 层校验不对（内容损坏）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("tag")
    ap.add_argument("out")
    ap.add_argument("--arch", default="arm64")
    ap.add_argument("--name", default=None)
    a = ap.parse_args()
    repo = a.repo.lower()

    tok_url = f"{REG}/token?scope=repository:{repo}:pull"
    token = json.load(OP.open(tok_url, timeout=30))["token"]

    idx = json.load(get(f"{REG}/v2/{repo}/manifests/{a.tag}", token, ACCEPT))
    if "manifests" in idx:
        ms = [m for m in idx["manifests"]
              if m.get("platform", {}).get("architecture") == a.arch
              and m.get("platform", {}).get("os") == "linux"]
        if not ms:
            sys.exit(f"镜像没有 {a.arch} 版本")
        man = json.load(get(f"{REG}/v2/{repo}/manifests/{ms[0]['digest']}", token, ACCEPT))
    else:
        man = idx

    cfg_digest = man["config"]["digest"]
    cfg = get(f"{REG}/v2/{repo}/blobs/{cfg_digest}", token).read()
    if hashlib.sha256(cfg).hexdigest() != cfg_digest.split(":")[1]:
        sys.exit("配置文件校验失败")
    cfg_name = cfg_digest.split(":")[1] + ".json"

    tmp = a.out + ".part"
    layer_names = []
    with tarfile.open(tmp, "w") as tar:
        def add_bytes(name, data):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))

        add_bytes(cfg_name, cfg)
        total = len(man["layers"])
        for i, layer in enumerate(man["layers"], 1):
            d = layer["digest"]
            hexd = d.split(":")[1]
            name = f"{hexd}/layer.tar"
            path = a.out + f".{hexd[:12]}.blob"
            download_blob(f"{REG}/v2/{repo}/blobs/{d}", token, path, layer["size"], hexd, i)
            tar.add(path, arcname=name)
            os.remove(path)
            layer_names.append(name)
            print(f"层 {i}/{total} 完成，{layer['size'] / 1e6:.1f} MB", flush=True)

        tag = a.name or f"ghcr.io/{repo}:{a.tag}"
        add_bytes("manifest.json", json.dumps(
            [{"Config": cfg_name, "RepoTags": [tag], "Layers": layer_names}]).encode())
    os.replace(tmp, a.out)
    print(f"已保存 {a.out}（{tag}）")


if __name__ == "__main__":
    main()
