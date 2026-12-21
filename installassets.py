#!/usr/bin/env python3
"""
installassets.py - скачивает ресурсы Black Russia (com.br.top 16.122.0, build 1635)
с CDN так же, как лаунчер, без Android-эмулятора.

Формат (по реальному patch_index.json):
  URL файла = <cdn>/<file.link>/<file.path>
  где link - папка вида files_<commit>_<ts> (у "express"-файлов своя папка),
  path - путь внутри каталога ресурсов (textures/..., mesh/..., audio/...).
  Проверка: размер (filesize). Хэш crc_xxhashct воспроизвести не удалось,
  поэтому по умолчанию он не проверяется.

Результат кладётся в --out, что соответствует
  /sdcard/Android/data/com.br.top/files/
Залить:  adb push <out>/. /sdcard/Android/data/com.br.top/files/

Группы файлов (rule_file) - лаунчер сам выбирает нужные под устройство:
  base, loader.video            - всегда
  astc | etc2                   - формат текстур (--tex), у современных GPU astc
  nologo.<tex> / with.logo.<tex>, nologo / with.logo - вариант с логотипами (--logo)
  android.site                  - сам launcher.apk, по умолчанию пропускается
"""
import argparse
import concurrent.futures as cf
import json
import os
import sys
import time
import urllib.error
import urllib.request

UA = "Dalvik/2.1.0 (Linux; U; Android 13; Pixel 6 Build/TQ3A.230901.001)"
CDNS = {
    "cis": ["https://dl.blackcdn.me/", "https://rsv.br-dl.com/"],
    "world": ["https://dl.black-russia.com/"],
}


def join(*parts):
    return "/".join(p.strip("/") for p in parts if p)


def get(url, timeout=60, retries=3, headers=None):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa
            last = e
            time.sleep(1 + i)
    raise RuntimeError(f"{url}: {last}")


def load_index(cdns, index_url):
    for cdn in cdns:
        try:
            if index_url:
                return json.loads(get(index_url).decode("utf-8-sig"))
            routing = json.loads(get(join(cdn, "app_routing.json")).decode("utf-8-sig"))
            line = str(routing.get("site_line", next(iter(routing["lines"]))))
            ref = routing["lines"][line]["index"]
            return json.loads(get(join(cdn, ref)).decode("utf-8-sig"))
        except Exception as e:  # noqa
            print(f"[!] {cdn}: {e}", file=sys.stderr)
    raise SystemExit("patch_index.json получить не удалось (--cdn / --index-url / --index-file)")


def pick_rules(a):
    if a.all:
        return None
    tex, logo = a.tex, a.logo
    return {"base", "loader.video", tex, f"{logo}.{tex}", logo} | (
        {"android.site"} if a.with_apk else set())


def download(cdns, link, rel, dest, size, resume=True):
    if os.path.isfile(dest) and os.path.getsize(dest) == size:
        return "skip"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    last = None
    for cdn in cdns:
        url = join(cdn, link, rel)
        for attempt in range(3):
            try:
                have = os.path.getsize(part) if os.path.exists(part) else 0
                if have > size:
                    os.remove(part)
                    have = 0
                hdr = {"User-Agent": UA}
                if have and resume:
                    hdr["Range"] = f"bytes={have}-"
                with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60) as r:
                    mode = "ab" if (have and r.status == 206) else "wb"
                    with open(part, mode) as f:
                        while chunk := r.read(1 << 20):
                            f.write(chunk)
                if os.path.getsize(part) == size:
                    os.replace(part, dest)
                    return "ok"
                last = f"size {os.path.getsize(part)} != {size}"
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code} {url}"
                if e.code == 416 and os.path.exists(part):
                    os.remove(part)
                if e.code in (403, 404):
                    break
            except Exception as e:  # noqa
                last = f"{e} {url}"
            time.sleep(1 + attempt)
    return f"FAIL ({last})"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", choices=CDNS, default="cis")
    ap.add_argument("--out", default="./com.br.top/files")
    ap.add_argument("--cdn", help="переопределить CDN (можно несколько через запятую)")
    ap.add_argument("--index-url", help="прямой URL patch_index.json")
    ap.add_argument("--index-file", help="локальный patch_index.json")
    ap.add_argument("--tex", choices=["astc", "etc2"], default="astc")
    ap.add_argument("--logo", choices=["nologo", "with.logo"], default="nologo")
    ap.add_argument("--all", action="store_true", help="качать вообще все файлы индекса")
    ap.add_argument("--with-apk", action="store_true", help="включить launcher.apk")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--list", action="store_true", help="показать группы и размеры, ничего не качать")
    ap.add_argument("--only", help="качать только пути, начинающиеся с этого префикса (напр. textures/)")
    a = ap.parse_args()

    cdns = [c for c in a.cdn.split(",") if c] if a.cdn else CDNS[a.region]
    if a.index_file:
        index = json.load(open(a.index_file, encoding="utf-8-sig"))
    else:
        index = load_index(cdns, a.index_url)
    files = index["files"]
    print(f"[*] build {index.get('android_version')}  commit {index.get('hash_commit')}  файлов в индексе: {len(files)}")

    if a.list:
        g = {}
        for f in files:
            n, s = g.get(f["rule_file"], (0, 0))
            g[f["rule_file"]] = (n + 1, s + f["filesize"])
        for r, (n, s) in sorted(g.items(), key=lambda t: -t[1][1]):
            print(f"{r:16} {n:4} files {s / 2**20:10.1f} MiB")
        return

    rules = pick_rules(a)
    sel = [f for f in files if (rules is None or f["rule_file"] in rules)
           and (not a.only or f["path"].startswith(a.only))]
    total = sum(f["filesize"] for f in sel)
    print(f"[*] выбрано {len(sel)} файлов, {total / 2**30:.2f} GiB  (tex={a.tex}, logo={a.logo})")

    out = os.path.abspath(a.out)
    ok = fail = 0
    with cf.ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(download, cdns, f["link"], f["path"], os.path.join(out, f["path"]), f["filesize"]): f
                for f in sel}
        for i, fu in enumerate(cf.as_completed(futs), 1):
            res, f = fu.result(), futs[fu]
            if res.startswith("FAIL"):
                fail += 1
                print(f"[{i}/{len(sel)}] {f['path']}: {res}")
            else:
                ok += 1
                if res == "ok":
                    print(f"[{i}/{len(sel)}] {f['path']}")
    print(f"[+] готово: {ok} ок, {fail} ошибок -> {out}")
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
