#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
国家中小学智慧教育平台 (basic.smartedu.cn) 教材 PDF 批量下载 CLI

用法 (安装为全局命令后任意目录可用: pip install -e <本目录>; 命令 smartedu-pdf, 短别名 spdf):
  smartedu-pdf                        # 交互式界面(推荐): 下载 / 设置 / 令牌 / 帮助

  以下命令行参数为脚本与 Agent 使用(与交互界面等价):
  smartedu-pdf <链接或ID> [更多...]   # 直接下载(输出到默认目录, 未设置则为当前目录)
  smartedu-pdf -f links.txt           # 从文件批量读取, 每行一个, # 为注释
  smartedu-pdf -o D:\books <链接>     # 指定输出目录(仅本次)
  smartedu-pdf -n <链接>              # 只看会下载哪个文件, 不实际下载
  smartedu-pdf --token <令牌>         # 配置登录令牌
  smartedu-pdf --logout               # 清除已保存的令牌
  smartedu-pdf --version              # 查看版本

设置 (交互界面「设置」菜单修改, 或命令行保存; 存于 ~/.smartedu_dl_settings.json):
  smartedu-pdf --set-versions {new,both,old}        # 教材版本: 仅新版(默认)/新版+旧版/仅旧版
  smartedu-pdf --set-watermark {always,never,ask}   # 水印: 总是去除(默认)/总是不去除/每次都询问
  smartedu-pdf --set-images {ask,auto,skip}         # 无原生PDF的教材: 询问(默认)/自动合成/跳过
  smartedu-pdf --set-out DIR                        # 默认输出目录
  运行级覆盖: --versions {new,both,old} / --watermark {always,never,ask} / --images / -o DIR

旧版教材说明: 平台在同一资源下保留多代文件(初代存档文件名如 pdf.pdf, 新版为 pdf_<时间戳>.pdf,
  旧版详情JSON通常已不列出, 工具会直接探测)。设置「教材版本」为 新版+旧版 或 仅旧版 即可下载,
  旧版文件名为「(旧版)」后缀(多代时依次 「(旧版2)」等)。

水印处理说明: 平台给"直接下载的原生PDF"加了页眉出版社题字与页脚提示语水印,
  默认自动移除(纯本地增量改写, 原文件字节不动); 仅对原生PDF生效, 图片合成版不受影响。

未安装时 `python smartedu_pdf.py` 的参数与上完全相同。

链接支持三种写法: 完整详情页链接 / 仅含 contentId 的链接 / 裸 UUID, 可混用, 自动去重。

登录令牌(首次需要, 之后保存在 ~/.smartedu_dl_token, 失效后重新获取即可):
  1. 浏览器打开 https://basic.smartedu.cn 并登录
  2. 按 F12 打开开发者工具, 切换到 Console(控制台)
  3. 粘贴运行下面一行, 令牌会自动复制到剪贴板:
     copy(JSON.parse(JSON.parse(localStorage[Object.keys(localStorage).find(k=>k.includes("ND_UC_AUTH")&&k.endsWith("&token"))]).value).access_token)
  4. 执行: smartedu-pdf --token 粘贴剪贴板内容

仅供个人学习备份使用, 版权归教育部及编写方所有。
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

__version__ = "1.5.1"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".smartedu_dl_token")
UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
DETAIL_TPL = ("https://s-file-{n}.ykt.cbern.com.cn/zxx/ndrv2/resources/"
              "{catalog}/details/{id}.json")
PDF_HOSTS = ["r1-ndr-private.ykt.cbern.com.cn",
             "r2-ndr-private.ykt.cbern.com.cn",
             "r3-ndr-private.ykt.cbern.com.cn"]

TOKEN_HELP = """未找到登录令牌或令牌已失效。获取方法:
  1. 浏览器打开 https://basic.smartedu.cn 并登录
  2. 按 F12 打开开发者工具, 切换到 Console(控制台)标签
  3. 粘贴并回车运行下面这行(运行后令牌自动复制到剪贴板):
     copy(JSON.parse(JSON.parse(localStorage[Object.keys(localStorage).find(k=>k.includes("ND_UC_AUTH")&&k.endsWith("&token"))]).value).access_token)
  4. 执行: smartedu-pdf --token 粘贴剪贴板内容
     (或在交互式界面「登录令牌」中直接粘贴)
     令牌保存后以后无需重复; 若日后过期(下载报401/403), 重新执行本流程"""


class AuthError(Exception):
    """令牌缺失/失效"""


def http_get(url, token=None, extra_headers=None, timeout=60):
    headers = {"User-Agent": UA, "Referer": "https://basic.smartedu.cn/"}
    if token:
        headers["X-ND-AUTH"] = token
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def load_token():
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            t = f.read().strip()
        return t or None
    except OSError:
        return None


def fetch_detail(content_id, catalog, thorough=True):
    """thorough=False 时只试 1 个节点, 用于探测非默认目录, 减少无谓 403。"""
    last_err = None
    for n in ((1, 2, 3) if thorough else (1,)):
        url = DETAIL_TPL.format(n=n, catalog=catalog, id=content_id)
        try:
            return json.loads(http_get(url, timeout=30))
        except urllib.error.HTTPError as e:
            last_err = e
        except Exception as e:  # noqa: BLE001
            last_err = e
        time.sleep(0.5)  # 连续403易触发WAF限流, 请求间稍作间隔
    raise RuntimeError("获取资源详情失败(%s): %s" % (content_id, last_err))


def get_content_type(link):
    """从链接取 contentType 参数; assets_document 是标准教材详情页的别名。"""
    m = re.search(r"[?&]contentType=([\w-]+)", link or "")
    if not m or m.group(1) in ("assets_document", "tch_material"):
        return None
    return m.group(1)


CATALOG_PART_URL = ("https://s-file-{h}.ykt.cbern.com.cn"
                    "/zxx/ndrs/resources/tch_material/{p}.json")
CATALOG_PARTS = ("part_100", "part_101", "part_102", "part_103")


def find_in_catalog(content_id):
    """详情JSON不可达/不存在时(如 contentType=thematic_course 的图片书),
    从平台全量教材目录(part_100~103.json)中查找该资源, 返回条目或 None。"""
    cache = os.path.join(tempfile.gettempdir(), "smartedu_pdf_cache")
    os.makedirs(cache, exist_ok=True)
    for part in CATALOG_PARTS:
        fp = os.path.join(cache, part + ".json")
        if not (os.path.exists(fp) and time.time() - os.path.getmtime(fp) < 86400):
            data = None
            for h in (1, 2, 3):
                for attempt in (1, 2):  # 大文件+限流退避
                    try:
                        data = http_get(CATALOG_PART_URL.format(h=h, p=part), timeout=120)
                        break
                    except Exception as e:  # noqa: BLE001
                        detail_msg = ""
                        if isinstance(e, urllib.error.HTTPError):
                            try:
                                detail_msg = " " + e.read(160).decode("utf-8", "replace")[:120]
                            except Exception:  # noqa: BLE001
                                pass
                        print("  目录 %s 节点%d 第%d次失败: %s%s" % (part, h, attempt, e, detail_msg),
                              flush=True)
                        time.sleep(2 * attempt)
                if data is not None:
                    break
            if data is None:
                continue
            with open(fp, "wb") as f:
                f.write(data)
        try:
            with open(fp, "r", encoding="utf-8") as f:
                arr = json.load(f)
        except Exception:  # noqa: BLE001
            continue
        for e in arr if isinstance(arr, list) else []:
            if (e.get("id") or "").lower() == content_id:
                return e
        time.sleep(0.3)
    return None


def pdf_candidates(detail):
    """ti_items 中全部 PDF 候选(同资源可能并存多代), 按 时间戳/大小 新→旧排序。"""
    cands = []
    for it in detail.get("ti_items") or []:
        if (it.get("ti_format") or "").lower() != "pdf":
            continue
        m = re.search(r"edu_product/(.+)$", it.get("ti_storage") or "")
        if not m:
            continue
        mts = (re.search(r"pdf_(\d+)\.pdf$", it["ti_storage"])
               or re.search(r"_(\d{13})\.pdf$", it["ti_storage"]))  # 兼容两种命名模式
        md5 = (it.get("ti_md5") or "").lower() or None
        cands.append({
            "path": m.group(0),  # 含 edu_product/ 前缀, 拼在主机名后
            "ts": int(mts.group(1)) if mts else 0,
            "size": it.get("ti_size") or 0,
            "md5": md5,
            "etag": bool(md5 and "-" in md5),  # 分片上传的ETag(如 xxx-3), 非普通MD5
        })
    cands.sort(key=lambda c: (c["ts"], c["size"]), reverse=True)
    return cands


def pick_pdf(detail):
    """当前版本 = 时间戳最大的候选。无候选返回 None。"""
    cands = pdf_candidates(detail)
    return cands[0] if cands else None


def probe_legacy_pdf(cur, token):
    """探测同目录下平台保留的初代文件 pdf.pdf.

    新版上线后, 详情JSON通常不再列出旧代条目, 但旧文件仍保留在CDN上
    (命名约定: {id}.pkg/pdf.pdf 为初代, pdf_<时间戳>.pdf 为后续版本)。
    返回候选 dict 或 None(不存在/无令牌)。
    """
    if not token:
        return None
    path = (cur.get("path") or "").replace("\\", "/")
    if not path.endswith(".pdf") or path.endswith("/pdf.pdf"):
        return None
    lp = path.rsplit("/", 1)[0] + "/pdf.pdf"
    url_path = "/".join(urllib.parse.quote(seg) for seg in lp.split("/"))
    for host in PDF_HOSTS:
        url = "https://%s/%s" % (host, url_path)
        try:
            req = urllib.request.Request(url, method="HEAD", headers={
                "User-Agent": UA,
                "Referer": "https://basic.smartedu.cn/",
                "X-ND-AUTH": token,
            })
            with urllib.request.urlopen(req, timeout=30) as r:
                size = int(r.headers.get("Content-Length") or 0)
                if r.status == 200 and size > 0:
                    return {"path": lp, "ts": 0, "size": size,
                            "md5": None, "etag": False}
        except urllib.error.HTTPError:
            continue
        except Exception:  # noqa: BLE001
            continue
    return None


def legacy_pdf_candidates(detail, cur, token):
    """旧版候选(新→旧排序): JSON 中非当前代的条目 + 探测到的初代 pdf.pdf, 去重。"""
    rest = [c for c in pdf_candidates(detail) if c["path"] != cur["path"]]
    lp = probe_legacy_pdf(cur, token)
    if lp and lp["size"] != (cur.get("size") or 0) \
            and all(c["path"] != lp["path"] for c in rest):
        rest.append(lp)
    rest.sort(key=lambda c: (c["ts"], c["size"]), reverse=True)
    return rest


def _legacy_suffix(i):
    """旧版文件后缀: 第1个(最新旧版)='（旧版）', 更早的按序编号。"""
    if i == 0:
        return LEGACY_SUFFIX
    return LEGACY_SUFFIX[:-1] + str(i + 1) + "）"


def sanitize(name):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name).strip(" .")
    return name[:120] or "untitled"


def unique_dest(out_dir, base):
    p = os.path.join(out_dir, base + ".pdf")
    i = 1
    while os.path.exists(p):
        p = os.path.join(out_dir, "%s(%d).pdf" % (base, i))
        i += 1
    return p


def file_md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, token, dest, expected_size, expected_md5):
    """带断点续传(.part)的下载, 完成后校验大小和 MD5 再落盘。"""
    part = dest + ".part"
    done = os.path.getsize(part) if os.path.exists(part) else 0
    headers = {"User-Agent": UA, "Referer": "https://basic.smartedu.cn/"}
    if token:
        headers["X-ND-AUTH"] = token
    if done:
        headers["Range"] = "bytes=%d-" % done
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=180)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise AuthError("服务器拒绝(HTTP %d): 令牌缺失或已失效" % e.code) from e
        raise
    with resp:
        code = resp.getcode()
        if done and code != 206:  # 服务器不支持续传, 从头下
            done = 0
        total = int(resp.headers.get("Content-Length") or 0)
        total = total + done if code == 206 else total
        got = done
        show = sys.stdout.isatty()
        with open(part, "ab" if done else "wb") as f:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if show and total:
                    sys.stdout.write("\r  下载中 %7.1f / %.1f MB"
                                     % (got / 1048576, total / 1048576))
                    sys.stdout.flush()
        if show:
            sys.stdout.write("\n")
    if expected_size and got != expected_size:
        # 连接中断: 保留 .part, 下次从断点续传
        raise RuntimeError("连接中断(已收 %.1f/%.1f MB, 将自动续传)"
                           % (got / 1048576, expected_size / 1048576))
    if expected_md5 and "-" not in expected_md5:
        actual = file_md5(part)
        if actual != expected_md5:
            os.remove(part)
            raise RuntimeError("MD5 不符: 得到 %s, 期望 %s" % (actual, expected_md5))
        os.replace(part, dest)
        return "MD5已校验"
    # 平台的md5字段为分片ETag(如 xxx-3)时无法直接比对, 退化为: 精确大小 + PDF头尾校验
    sz = os.path.getsize(part)
    if sz < 16:
        os.remove(part)
        raise RuntimeError("文件过小, 不是有效PDF")
    with open(part, "rb") as f:
        head = f.read(5)
        f.seek(-64, 2)
        tail = f.read()
    if head != b"%PDF-" or b"%%EOF" not in tail:
        os.remove(part)
        raise RuntimeError("PDF头尾校验失败, 文件可能损坏")
    os.replace(part, dest)
    return "大小+PDF头尾已校验"


def http_status(url, token=None):
    headers = {"User-Agent": UA, "Referer": "https://basic.smartedu.cn/"}
    if token:
        headers["X-ND-AUTH"] = token
    req = urllib.request.Request(url, headers=headers, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:  # noqa: BLE001
        return 0


def image_plan(detail):
    """定位无PDF资源的页面图目录(不带尾斜杠), 返回 (base, None) 或 None。
    优先目录条目的 preview 图, 其次详情JSON里的图片文件夹 ti_item。"""
    for v in ((detail.get("custom_properties") or {}).get("preview") or {}).values():
        if isinstance(v, str) and "/transcode/image/" in v:
            return v.split("/transcode/image/")[0] + "/transcode/image", None
    for it in detail.get("ti_items") or []:
        if (it.get("ti_format") or "").lower() != "folder":
            continue
        storages = it.get("ti_storages") or []
        storage = storages[0] if storages else (it.get("ti_storage") or "")
        if "/transcode/image" in storage:
            if storage.startswith("http"):
                return storage.rstrip("/"), None
            m = re.search(r"edu_product/(.+)$", storage.rstrip("/"))
            if m:
                return "https://r1-ndr.ykt.cbern.com.cn/" + m.group(0), None
    return None


def base_variants(base, token):
    """同一页面图目录的CDN镜像变体: 公开节点匿名优先, 私有节点带令牌兜底。"""
    outs = []
    for n in (1, 2, 3):
        outs.append((re.sub(r"//r\d-ndr(-private)?\.", "//r%d-ndr." % n, base), None))
    for n in (1, 2, 3):
        outs.append((re.sub(r"//r\d-ndr(-private)?\.", "//r%d-ndr-private." % n, base), token))
    return outs


def count_pages(base, token, cap=600):
    """逐页 HEAD 探测页面总数(页面缺失时CDN返回403)。"""
    n = 0
    while n < cap and http_status("%s/%d.jpg" % (base, n + 1), token) == 200:
        n += 1
    return n


def jpg_size(data):
    """解析JPEG的SOFn段取宽高(支持基线与渐进)。"""
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    raise ValueError("无法解析JPEG尺寸")


def images_to_pdf(files, dest):
    """把JPEG按顺序合成PDF: 每页一图, DCTDecode直接内嵌(无重压缩)。"""
    pages = []
    for p in files:
        with open(p, "rb") as f:
            data = f.read()
        w, h = jpg_size(data)
        pages.append((data, w, h))
    n = len(pages)
    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}

    def add(num, body):
        offsets[num] = len(buf)
        buf.extend(("%d 0 obj\n" % num).encode())
        buf.extend(body)
        buf.extend(b"\nendobj\n")

    add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join("%d 0 R" % (3 + i * 3) for i in range(n))
    add(2, ("<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, n)).encode())
    for i, (data, w, h) in enumerate(pages):
        pnum, cnum, inum = 3 + i * 3, 4 + i * 3, 5 + i * 3
        content = ("q %d 0 0 %d 0 0 cm /Im0 Do Q" % (w, h)).encode()
        add(pnum, ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] "
                   "/Resources << /XObject << /Im0 %d 0 R >> /ProcSet [/PDF /Image] >> "
                   "/Contents %d 0 R >>" % (w, h, inum, cnum)).encode())
        add(cnum, ("<< /Length %d >>\nstream\n" % len(content)).encode()
            + content + b"\nendstream")
        add(inum, ("<< /Type /XObject /Subtype /Image /Width %d /Height %d "
                   "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
                   "/Length %d >>\nstream\n" % (w, h, len(data))).encode()
            + data + b"\nendstream")
    xref = len(buf)
    maxnum = 2 + n * 3
    buf.extend(("xref\n0 %d\n" % (maxnum + 1)).encode())
    buf.extend(b"0000000000 65535 f \n")
    for num in range(1, maxnum + 1):
        buf.extend(("%010d 00000 n \n" % offsets[num]).encode())
    buf.extend(("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                % (maxnum + 1, xref)).encode())
    with open(dest, "wb") as f:
        f.write(bytes(buf))


def download_pages(base, count, token, workdir):
    """下载全部页面图到 workdir(支持断点续传), 返回 (文件列表, 失败页码或None)。"""
    variants = base_variants(base, token)
    files = []
    for i in range(1, count + 1):
        fp = os.path.join(workdir, "%04d.jpg" % i)
        if not (os.path.exists(fp) and os.path.getsize(fp) > 1024):
            data = None
            for vbase, vtok in variants:
                try:
                    d = http_get("%s/%d.jpg" % (vbase, i), token=vtok, timeout=60)
                except Exception:  # noqa: BLE001
                    d = None
                if d and d[:2] == b"\xff\xd8" and len(d) > 1024:
                    data = d
                    break
            if data is None:
                return None, i
            with open(fp, "wb") as f:
                f.write(data)
        files.append(fp)
        if i % 10 == 0 or i == count:
            print("  已获取 %d/%d 页" % (i, count), flush=True)
    return files, None


def process_image_book(detail, title, token, out_dir, dry_run, allow_images):
    """无原生PDF的资源: 定位页面图, 可选下载全部页面并合成PDF。"""
    plan = image_plan(detail)
    if not plan:
        return "跳过(无原生PDF): %s —— 平台端为图片渲染且未找到页面图资源" % title
    base, _ = plan
    wbase, wtok = None, None
    for vb, vt in base_variants(base, token):
        if http_status("%s/1.jpg" % vb, vt) == 200:
            wbase, wtok = vb, vt
            break
    if wbase is None:
        return "跳过(无原生PDF): %s —— 页面图不可访问" % title
    count = count_pages(wbase, wtok)
    if count == 0:
        return "跳过(无原生PDF): %s —— 未找到页面图" % title

    dest = os.path.join(out_dir, sanitize(title) + ".pdf")
    if os.path.exists(dest) and not os.path.isdir(dest + ".pages"):
        return "已存在, 跳过: %s" % os.path.basename(dest)
    if dry_run:
        return ("[dry-run] %s  <-  %d页页面图 (加 --images 下载并合成PDF)"
                % (os.path.basename(dest), count))
    if allow_images is False:
        return ("跳过(无原生PDF): %s —— 共%d页页面图可合成PDF(加 --images 执行)"
                % (title, count))
    if allow_images is None:  # 询问模式; 非交互环境降级为"跳过"
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return ("跳过(无原生PDF): %s —— 共%d页页面图可合成PDF"
                    "(设置中改为 auto 或加 --images 执行)" % (title, count))
        try:
            ans = input("  该资源无原生PDF, 下载%d页页面图并合成PDF? [y/N]: " % count)
        except (EOFError, KeyboardInterrupt):
            print()
            return "跳过(无原生PDF): %s" % title
        if ans.strip().lower() not in ("y", "yes"):
            return "跳过(无原生PDF): %s" % title

    workdir = dest + ".pages"
    os.makedirs(workdir, exist_ok=True)
    files, failed = download_pages(wbase, count, token, workdir)
    if failed:
        return "失败: 第%d页下载失败, 进度保留在 %s , 重跑同一命令可续传" % (failed, workdir)
    print("  合成PDF中...", flush=True)
    images_to_pdf(files, dest)
    shutil.rmtree(workdir, ignore_errors=True)
    return "完成: %s (%d页, 页面图合成, %.1f MB)" % (
        os.path.basename(dest), count, os.path.getsize(dest) / 1048576)


# ==================== PDF 水印移除 (纯标准库实现) ====================
# 平台在"直接下载的原生PDF"上叠加了两类水印:
#   1) 页脚提示语("仅供个人学习使用, 未经授权不得另做他用")与部分书的页眉
#      出版社题字(人民教育出版社, 由若干图片/图形拼接而成), 绘制于页面内容流
#      中的 /Artifact <</Subtype /Watermark>> ... BDC ... EMC 块内, 块内通过
#      Do 运算符引用 Form XObject 绘制;
#   2) 语文等书的页眉出版社题字另以 /Subtype /Watermark 注释(annotation)绘制,
#      外观流在 /AP.
# 移除方式: 将这些绘制对象的内容整体置换为空("q Q", 对象与资源引用保留),
# 以"增量更新"方式在文件尾部追加新对象与交叉引用节, 原文件字节保持不变。
# 交叉引用节必须与原件同格式: 平台 PDF 是 PDF-1.7 + "交叉引用流", 更新节若写成
# 经典的 xref table, 部分阅读器(WPS 等)会把对象表解析错位, 导致字体对象取到错误
# 偏移, 整页文字显示成"字形ID当ASCII"的乱码 —— 这是 1.5.0 及更早版本的已知缺陷。
# 写回前后各做一次解析校验, 任一步失败即放弃并保留原文件。
# 已验证渲染一致性: PyMuPDF / Poppler / Chrome(PDFium) 三种引擎。
#
# 注: 本引擎覆盖了这批 PDF 实际用到的特性(交叉引用流/对象流/Flate 预测器
# 等); 若解析失败会安全放弃, 不会破坏文件。

SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".smartedu_dl_settings.json")
WM_MODES = ("always", "never", "ask")
IMAGES_MODES = ("ask", "auto", "skip")
VERSIONS_MODES = ("new", "both", "old")
WM_LABELS = {"always": "总是去除", "never": "总是不去除", "ask": "每次都询问"}
IMAGES_LABELS = {"ask": "每次都询问", "auto": "自动合成", "skip": "跳过"}
VERSIONS_LABELS = {"new": "仅新版", "both": "新版+旧版", "old": "仅旧版"}
LEGACY_SUFFIX = "（旧版）"


def load_settings():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except OSError:
        return {}
    except Exception:  # noqa: BLE001
        return {}


def save_settings(d):
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def current_wm_mode(cli_mode=None):
    """水印处理模式: 命令行 > 已保存设置 > 默认 always。"""
    if cli_mode in WM_MODES:
        return cli_mode
    m = load_settings().get("watermark")
    return m if m in WM_MODES else "always"


def current_images_mode(cli_mode=None):
    """无原生PDF教材的处理策略: 命令行 > 已保存设置 > 默认 ask。"""
    if cli_mode in IMAGES_MODES:
        return cli_mode
    m = load_settings().get("images")
    return m if m in IMAGES_MODES else "ask"


def current_versions_mode(cli_mode=None):
    """教材版本策略: 命令行 > 已保存设置 > 默认 new(仅新版)。"""
    if cli_mode in VERSIONS_MODES:
        return cli_mode
    m = load_settings().get("versions")
    return m if m in VERSIONS_MODES else "new"


def current_out(cli_dir=None):
    """默认输出目录: 命令行 > 已保存设置 > 当前目录。"""
    if cli_dir:
        return cli_dir
    o = load_settings().get("out")
    return o if isinstance(o, str) and o.strip() else "."


def images_allow_value(mode):
    """images 设置 → run_download(allow_images=) 取值: ask→None(逐个询问)。"""
    return {"ask": None, "auto": True, "skip": False}.get(mode, None)


class _PDFError(Exception):
    """PDF 解析/处理错误"""


class Name:
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return "/" + self.name

    def __eq__(self, other):
        if isinstance(other, Name):
            return other.name == self.name
        return other == self.name

    def __hash__(self):
        return hash(self.name)


class Ref:
    __slots__ = ("num", "gen")

    def __init__(self, num, gen):
        self.num, self.gen = num, gen

    def __repr__(self):
        return "%d %d R" % (self.num, self.gen)


class Stream:
    __slots__ = ("dict", "raw")

    def __init__(self, d, raw):
        self.dict, self.raw = d, raw


_PDF_WS = b"\x00\t\n\x0c\r "
_PDF_DELIM = b"()<>[]{}/%"
_PDF_NAME_END = set(_PDF_WS) | set(_PDF_DELIM)
_PDF_NUM_RE = re.compile(rb"[+-]?(?:\d+\.\d*|\.\d+|\d+)")
_PDF_REF_RE = re.compile(rb"[ \t\r\n]+(\d+)[ \t\r\n]+R(?![A-Za-z0-9])")


def _pdf_skip_ws(data, i):
    n = len(data)
    while i < n:
        c = data[i]
        if c in _PDF_WS:
            i += 1
        elif c == 0x25:  # '%' 注释
            j = data.find(b"\n", i)
            i = n if j < 0 else j + 1
        else:
            break
    return i


def _pdf_read_string(data, i):
    """读取字面量字符串 ( ... ), 处理转义与嵌套括号。"""
    out = bytearray()
    depth = 1
    i += 1
    n = len(data)
    while i < n and depth:
        c = data[i]
        if c == 0x5C:  # 反斜杠
            nxt = data[i + 1:i + 2]
            if nxt in (b"n", b"r", b"t", b"b", b"f"):
                out.append({0x6E: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12}[nxt[0]])
                i += 2
            elif nxt in (b"(", b")", b"\\"):
                out.append(nxt[0])
                i += 2
            elif nxt.isdigit():
                m = re.match(rb"[0-7]{1,3}", data[i + 1:i + 4])
                out.append(int(m.group(0), 8) & 0xFF)
                i += 1 + len(m.group(0))
            elif nxt in (b"\r", b"\n"):
                i += 2
                if nxt == b"\r" and data[i:i + 1] == b"\n":
                    i += 1
            elif nxt:
                out.append(nxt[0])
                i += 2
            else:
                i += 1
        elif c == 0x28:
            depth += 1
            out.append(c)
            i += 1
        elif c == 0x29:
            depth -= 1
            if depth:
                out.append(c)
            i += 1
        else:
            out.append(c)
            i += 1
    return bytes(out), i


def _pdf_decode_name(raw):
    return re.sub(rb"#([0-9A-Fa-f]{2})",
                  lambda m: bytes([int(m.group(1), 16)]), raw).decode("latin-1")


def _pdf_parse_obj(data, i):
    """从 i 解析一个 PDF 对象, 返回 (obj, next_i)。"""
    i = _pdf_skip_ws(data, i)
    if i >= len(data):
        raise _PDFError("unexpected eof")
    ch = data[i:i + 1]
    if ch == b"<":
        if data[i:i + 2] == b"<<":
            d = {}
            i += 2
            while True:
                i = _pdf_skip_ws(data, i)
                if data[i:i + 2] == b">>":
                    return d, i + 2
                key, i2 = _pdf_parse_obj(data, i)
                if not isinstance(key, Name) or i2 == i:
                    raise _PDFError("bad dict at %d: %r" % (i, bytes(data[i:i + 30])))
                val, i = _pdf_parse_obj(data, i2)
                d[key] = val
        j = data.find(b">", i)
        if j < 0:
            raise _PDFError("bad hex string")
        h = re.sub(rb"[^0-9A-Fa-f]", b"", data[i + 1:j])
        if len(h) % 2:
            h += b"0"
        return bytes.fromhex(h.decode("ascii")), j + 1
    if ch == b"(":
        return _pdf_read_string(data, i)
    if ch == b"[":
        arr = []
        i += 1
        while True:
            i = _pdf_skip_ws(data, i)
            if data[i:i + 1] == b"]":
                return arr, i + 1
            v, i = _pdf_parse_obj(data, i)
            arr.append(v)
    if ch == b"/":
        j = i + 1
        while j < len(data) and data[j] not in _PDF_NAME_END:
            j += 1
        return Name(_pdf_decode_name(data[i + 1:j])), j
    if data[i:i + 4] == b"true":
        return True, i + 4
    if data[i:i + 5] == b"false":
        return False, i + 5
    if data[i:i + 4] == b"null":
        return None, i + 4
    m = _PDF_NUM_RE.match(data, i)
    if m:
        tok = m.group(0)
        j = m.end()
        if b"." not in tok:
            m2 = _PDF_REF_RE.match(data, j)
            if m2:
                return Ref(int(tok), int(m2.group(1))), m2.end()
            return int(tok), j
        return float(tok), j
    raise _PDFError("bad token at %d: %r" % (i, bytes(data[i:i + 24])))


def _pdf_inflate(data):
    for d0 in (data, data.lstrip(b"\r\n \t")):
        for wbits in (15, -15, 47):
            try:
                return zlib.decompress(d0, wbits)
            except zlib.error:
                continue
    for wbits in (15, -15, 47):
        try:
            d = zlib.decompressobj(wbits)
            out = d.decompress(data)
            if out:
                return out
        except zlib.error:
            continue
    raise _PDFError("inflate failed")


def _pdf_apply_predictor(data, parms):
    pred = int(parms.get("Predictor", 1) or 1)
    if pred <= 1:
        return data
    colors = int(parms.get("Colors", 1) or 1)
    bpc = int(parms.get("BitsPerComponent", 8) or 8)
    columns = int(parms.get("Columns", 1) or 1)
    rowlen = (colors * bpc * columns + 7) // 8
    bpp = max(1, (colors * bpc + 7) // 8)
    if pred == 2:  # TIFF
        out = bytearray(data)
        for r in range(0, len(out) - rowlen + 1, rowlen):
            for i in range(bpp, rowlen):
                out[r + i] = (out[r + i] + out[r + i - bpp]) & 0xFF
        return bytes(out)
    stride = rowlen + 1
    rows = len(data) // stride
    prev = bytearray(rowlen)
    out = bytearray()
    for r in range(rows):
        ft = data[r * stride]
        row = bytearray(data[r * stride + 1:(r + 1) * stride])
        if ft == 1:
            for i in range(bpp, rowlen):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ft == 2:
            for i in range(rowlen):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ft == 3:
            for i in range(rowlen):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ft == 4:
            for i in range(rowlen):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF
        out += row
        prev = row
    return bytes(out)


def _pdf_decode_stream(st, pdf):
    d = st.dict
    filt = pdf.resolve(d.get("Filter"))
    if filt is None:
        return st.raw
    if not isinstance(filt, list):
        filt = [filt]
    parms = pdf.resolve(d.get("DecodeParms"))
    if not isinstance(parms, list):
        parms = [parms] * len(filt)
    data = st.raw
    for i, f in enumerate(filt):
        fname = f.name if isinstance(f, Name) else str(f)
        pm = pdf.resolve(parms[i]) if i < len(parms) else None
        if fname in ("FlateDecode", "Fl"):
            data = _pdf_inflate(data)
            if isinstance(pm, dict):
                data = _pdf_apply_predictor(
                    data, {k.name: pdf.resolve(v) for k, v in pm.items()})
        elif fname in ("ASCIIHexDecode", "AHx"):
            h = re.sub(rb"[^0-9A-Fa-f]", b"", data.split(b">")[0])
            if len(h) % 2:
                h += b"0"
            data = bytes.fromhex(h.decode("ascii"))
        elif fname in ("ASCII85Decode", "A85"):
            import base64
            d0 = re.sub(rb"\s", b"", data)
            if d0.startswith(b"<~"):
                d0 = d0[2:]
            if d0.endswith(b"~>"):
                d0 = d0[:-2]
            data = base64.a85decode(d0, adobe=False)
        else:
            raise _PDFError("unsupported filter %s" % fname)
    return data


class PDF:
    """极简 PDF 读取器: 交叉引用链(表/流)、对象流、流解码。"""

    def __init__(self, data):
        self.data = data
        self.xref = {}
        self.trailers = []
        self._cache = {}
        self._objstm_cache = {}
        self._load_xref_chain()
        if not self.trailers:
            raise _PDFError("no trailer")
        self.size = self.trailers[0].get("Size", 0)
        nums = [n for n in self.xref]
        self.max_obj = max([self.size] + nums + [0])

    def _load_xref_chain(self):
        k = self.data.rfind(b"startxref")
        if k < 0:
            raise _PDFError("no startxref")
        m = re.search(rb"startxref\s+(\d+)", self.data[k:])
        if not m:
            raise _PDFError("bad startxref")
        off = int(m.group(1))
        seen = set()
        while off is not None and off not in seen and 0 <= off < len(self.data):
            seen.add(off)
            tr = self._load_xref_section(off)
            self.trailers.append(tr)
            prev = tr.get("Prev")
            off = int(prev) if isinstance(prev, (int, float)) else None

    def _load_xref_section(self, off):
        if self.data[off:off + 4] == b"xref":
            i = off + 4
            while True:
                i = _pdf_skip_ws(self.data, i)
                if self.data[i:i + 7] == b"trailer":
                    tr, _ = _pdf_parse_obj(self.data, i + 7)
                    xs = tr.get("XRefStm")
                    if isinstance(xs, (int, float)):
                        try:
                            self._load_xref_stream(int(xs))
                        except Exception:  # noqa: BLE001
                            pass
                    return tr
                m = re.match(rb"(\d+)\s+(\d+)", self.data[i:i + 64])
                if not m:
                    raise _PDFError("bad xref subsection at %d" % i)
                first, count = int(m.group(1)), int(m.group(2))
                j = i + m.end()
                for k in range(count):
                    j = _pdf_skip_ws(self.data, j)
                    m2 = re.match(rb"(\d{10})\s+(\d{5})\s+([nf])", self.data[j:j + 24])
                    if not m2:
                        break
                    if m2.group(3) == b"n":
                        self.xref.setdefault(first + k, ("n", int(m2.group(1))))
                    j += m2.end()
                i = j
        return self._load_xref_stream(off)

    def _load_xref_stream(self, off):
        m = re.match(rb"\s*(\d+)\s+(\d+)\s+obj", self.data[off:off + 64])
        if not m:
            raise _PDFError("no xref stream at %d" % off)
        obj, after = _pdf_parse_obj(self.data, off + m.end())
        _, raw, _ = self._read_stream_bytes(after, obj)
        data = _pdf_decode_stream(Stream(obj, raw), self)
        w = [int(self.resolve(x)) for x in obj.get("W")]
        size = int(obj.get("Size", 0))
        index = obj.get("Index")
        if index is None:
            index = [0, size]
        pairs = [(int(index[i]), int(index[i + 1])) for i in range(0, len(index), 2)]
        pos = 0
        for first, count in pairs:
            for k in range(count):
                fields = []
                for width in w:
                    if width == 0:
                        fields.append(None)
                        continue
                    fields.append(int.from_bytes(data[pos:pos + width], "big"))
                    pos += width
                ftype = fields[0] if fields[0] is not None else 1
                f2 = fields[1] or 0
                f3 = fields[2] or 0
                if ftype == 1:
                    self.xref.setdefault(first + k, ("n", f2))
                elif ftype == 2:
                    self.xref.setdefault(first + k, ("c", (f2, f3)))
        return obj

    def _read_stream_bytes(self, i, d):
        i = _pdf_skip_ws(self.data, i)
        if self.data[i:i + 6] != b"stream":
            raise _PDFError("expected stream at %d" % i)
        i += 6
        if self.data[i:i + 2] == b"\r\n":
            i += 2
        elif self.data[i:i + 1] in (b"\n", b"\r"):
            i += 1
        ln = d.get("Length")
        if isinstance(ln, (int, float)):
            end = i + int(ln)
            if self.data[end:end + 20].lstrip()[:9] == b"endstream":
                return i, self.data[i:end], end
        j = self.data.find(b"endstream", i)
        if j < 0:
            raise _PDFError("no endstream")
        raw = self.data[i:j]
        if raw.endswith(b"\r\n"):
            raw = raw[:-2]
        elif raw[-1:] in (b"\n", b"\r"):
            raw = raw[:-1]
        return i, raw, j + 9

    def _parse_indirect_at(self, off):
        m = re.match(rb"\s*(\d+)\s+(\d+)\s+obj\b", self.data[off:off + 64])
        if not m:
            raise _PDFError("obj header at %d" % off)
        obj, i = _pdf_parse_obj(self.data, off + m.end())
        i = _pdf_skip_ws(self.data, i)
        if isinstance(obj, dict) and self.data[i:i + 6] == b"stream":
            _, raw, _ = self._read_stream_bytes(i, obj)
            return Stream(obj, raw)
        return obj

    def get(self, num):
        if num in self._cache:
            return self._cache[num]
        ent = self.xref.get(num)
        if ent is None:
            return None
        kind, val = ent
        if kind == "n":
            obj = self._parse_indirect_at(val)
        else:
            obj = self._objstm_get(val[0], val[1])
        self._cache[num] = obj
        return obj

    def _objstm_get(self, stm_num, idx):
        stm = self.get(stm_num)
        if not isinstance(stm, Stream):
            raise _PDFError("not an objstm")
        if stm_num not in self._objstm_cache:
            data = _pdf_decode_stream(stm, self)
            n = int(self.resolve(stm.dict.get("N")))
            first = int(self.resolve(stm.dict.get("First")))
            pairs = [int(x) for x in re.findall(rb"\d+", data[:first])]
            self._objstm_cache[stm_num] = (data, first, pairs, n)
        data, first, pairs, n = self._objstm_cache[stm_num]
        off = first + pairs[idx * 2 + 1]
        obj, _ = _pdf_parse_obj(data, off)
        return obj

    def resolve(self, obj, depth=0):
        while isinstance(obj, Ref) and depth < 32:
            obj = self.get(obj.num)
            depth += 1
        return obj


def _pdf_collect_pages(pdf):
    root = pdf.resolve(pdf.trailers[0].get("Root")) if pdf.trailers else None
    pages = []
    seen = set()

    def walk(node, depth):
        node = pdf.resolve(node)
        if not isinstance(node, dict) or depth > 64:
            return
        t = node.get("Type")
        tn = t.name if isinstance(t, Name) else t
        if tn == "Pages":
            for k in pdf.resolve(node.get("Kids")) or []:
                key = k.num if isinstance(k, Ref) else id(k)
                if key in seen:
                    continue
                seen.add(key)
                walk(k, depth + 1)
        elif tn == "Page":
            pages.append(node)

    if isinstance(root, dict):
        walk(root.get("Pages"), 0)
    return pages


def _pdf_page_content_refs(page):
    c = page.get("Contents")
    if isinstance(c, Ref):
        return [c]
    if isinstance(c, list):
        return [x for x in c if isinstance(x, Ref)]
    return []


# ---- 水印定位 ----

_WM_BDC_RE = re.compile(
    rb"/Artifact\s*<<[^>]*?/Subtype\s*/Watermark[^>]*?>>\s*BDC\b", re.S)
_WM_TOKEN_RE = re.compile(rb"\b(BDC|BMC|EMC)\b")
_WM_DO_RE = re.compile(rb"/([A-Za-z0-9]+)\s+Do\b")
_WM_DRAW_TOKENS = {b"Tj", b"TJ", b"'", b'"', b"sh", b"BI", b"f", b"F", b"f*",
                   b"B", b"B*", b"b", b"b*", b"S", b"s"}


def _wm_skip_string(blob, i):
    depth = 1
    n = len(blob)
    i += 1
    while i < n and depth:
        c = blob[i]
        if c == 0x5C:
            i += 2
            continue
        if c == 0x28:
            depth += 1
        elif c == 0x29:
            depth -= 1
        i += 1
    return i


def _wm_spans(blob):
    """定位所有 Watermark Artifact 块, 返回 [(start, end)]; end 为匹配 EMC 之后。"""
    spans = []
    i = 0
    n = len(blob)
    while True:
        m = _WM_BDC_RE.search(blob, i)
        if not m:
            break
        depth = 1
        j = m.end()
        end = None
        while True:
            t = _WM_TOKEN_RE.search(blob, j)
            if not t:
                break
            if t.group(1) == b"EMC":
                depth -= 1
                if depth == 0:
                    end = t.end()
                    break
            else:
                depth += 1
            j = t.end()
        if end is None:
            break
        spans.append((m.start(), end))
        i = end
    return spans


def _wm_block_info(blob, s, e):
    """块内容分析: 返回 (Do 引用的资源名列表, 直接绘制操作数)。"""
    names = []
    direct = 0
    last = None
    j = s
    n = len(blob)
    e = min(e, n)
    while j < e:
        c = blob[j]
        if c in _PDF_WS:
            j += 1
            continue
        if c == 0x25:  # 注释
            k = blob.find(b"\n", j)
            j = n if k < 0 else k + 1
            continue
        if c == 0x28:  # 字符串
            j = _wm_skip_string(blob, j)
            last = None
            continue
        if c == 0x3C:  # '<'
            if blob[j:j + 2] == b"<<":
                j += 2
            else:
                k = blob.find(b">", j)
                j = n if k < 0 else k + 1
            last = None
            continue
        if c in b">]}":
            j += 1
            continue
        if c == 0x2F:  # /Name
            k = j + 1
            while k < n and blob[k] not in _PDF_NAME_END:
                k += 1
            last = _pdf_decode_name(blob[j + 1:k])
            j = k
            continue
        k = j
        while k < n and blob[k] not in _PDF_NAME_END:
            k += 1
        tok = blob[j:k]
        j = k if k > j else j + 1
        if tok == b"Do":
            if last:
                names.append(last)
            last = None
        elif tok in _WM_DRAW_TOKENS:
            direct += 1
            last = None
        elif _PDF_NUM_RE.match(tok):
            pass  # 数字不清空 last (如 "1 0 R" 等参数)
        else:
            last = None
    return names, direct


def _wm_collect_stream_refs(pdf, v, out, depth):
    if depth <= 0:
        return
    r = v
    if isinstance(r, Ref):
        o = pdf.get(r.num)
        if isinstance(o, Stream):
            out[r.num] = r
        elif isinstance(o, dict):
            for vv in o.values():
                _wm_collect_stream_refs(pdf, vv, out, depth - 1)
    elif isinstance(r, dict):
        for vv in r.values():
            _wm_collect_stream_refs(pdf, vv, out, depth - 1)


def _pdf_wm_scan(pdf):
    """全文档扫描水印。返回 dict:
    pages     页面数
    forms     待置空的水印 Form 对象 {num: Ref}
    aps       待置空的水印注释外观流对象 {num: Ref}
    n_direct  含直接绘制的水印块数(无法自动处理)
    n_annots  Watermark 注释总数
    n_shared  因与正文共用绘制对象而跳过的数量
    """
    pages = _pdf_collect_pages(pdf)
    forms = {}
    aps = {}
    normal_seed = set()
    n_direct = 0
    n_annots = 0
    for pg in pages:
        res = pdf.resolve(pg.get("Resources"))
        xo = pdf.resolve(res.get("XObject")) if isinstance(res, dict) else None
        if not isinstance(xo, dict):
            xo = {}
        blob = b""
        for r in _pdf_page_content_refs(pg):
            o = pdf.get(r.num)
            if isinstance(o, Stream):
                try:
                    blob += _pdf_decode_stream(o, pdf)
                except _PDFError:
                    continue
        spans = _wm_spans(blob) if blob else []
        if spans:
            # 块外引用 = 正文绘制
            outside = bytearray(blob)
            for s, e in spans:
                outside[s:e] = b" " * (e - s)
            for nm in _WM_DO_RE.findall(bytes(outside)):
                v = xo.get(nm)
                if isinstance(v, Ref):
                    normal_seed.add(v.num)
            # 块内引用 = 水印绘制
            for s, e in spans:
                names, direct = _wm_block_info(blob, s, e)
                n_direct += 1 if direct else 0
                for nm in names:
                    v = xo.get(nm)
                    if isinstance(v, Ref):
                        forms[v.num] = v
        # 水印注释
        annots = pdf.resolve(pg.get("Annots"))
        if isinstance(annots, list):
            for a in annots:
                o = pdf.resolve(a)
                if not isinstance(o, dict):
                    continue
                st = o.get("Subtype")
                stn = st.name if isinstance(st, Name) else str(st or "")
                if stn != "Watermark":
                    continue
                n_annots += 1
                ap = pdf.resolve(o.get("AP"))
                if isinstance(ap, dict):
                    _wm_collect_stream_refs(pdf, ap, aps, 2)
    # 正文可达对象的传递闭包(共用对象保护)
    normal = set(normal_seed)
    queue = list(normal_seed)
    visited = set()
    while queue:
        num = queue.pop()
        if num in visited:
            continue
        visited.add(num)
        o = pdf.get(num)
        if not isinstance(o, Stream):
            continue
        try:
            inner = _pdf_decode_stream(o, pdf)
        except _PDFError:
            continue
        d = o.dict
        sub = d.get("Subtype")
        subn = sub.name if isinstance(sub, Name) else str(sub or "")
        if subn == "Image":
            continue
        res = pdf.resolve(d.get("Resources"))
        ix = pdf.resolve(res.get("XObject")) if isinstance(res, dict) else None
        if not isinstance(ix, dict):
            continue
        for nm in _WM_DO_RE.findall(inner):
            v = ix.get(nm)
            if isinstance(v, Ref) and v.num not in normal:
                normal.add(v.num)
                queue.append(v.num)
    shared = set(forms) & normal
    for num in shared:
        del forms[num]
    # 注释外观流同样排除正文共用的
    for num in list(aps):
        if num in normal:
            del aps[num]
    return {
        "pages": len(pages),
        "forms": forms,
        "aps": aps,
        "n_direct": n_direct,
        "n_annots": n_annots,
        "n_shared": len(shared),
    }


def _pdf_ser_name(nm):
    raw = (nm.name if isinstance(nm, Name) else str(nm)).encode("latin-1")
    return b"/" + re.sub(
        rb"[^A-Za-z0-9]", lambda m: ("#%02X" % m.group(0)[0]).encode(), raw)


def _pdf_ser_obj(o):
    if isinstance(o, Name):
        return _pdf_ser_name(o)
    if isinstance(o, Ref):
        return b"%d %d R" % (o.num, o.gen)
    if isinstance(o, bytes):
        return b"<" + o.hex().encode() + b">"
    if isinstance(o, str):
        return ("(" + o + ")").encode("latin-1")
    if o is True:
        return b"true"
    if o is False:
        return b"false"
    if o is None:
        return b"null"
    if isinstance(o, int):
        return b"%d" % o
    if isinstance(o, float):
        return ("%.6f" % o).encode()
    if isinstance(o, list):
        return b"[" + b" ".join(_pdf_ser_obj(x) for x in o) + b"]"
    if isinstance(o, dict):
        parts = [b"<<"]
        for k, v in o.items():
            parts.append(_pdf_ser_obj(k if isinstance(k, Name) else Name(str(k))))
            parts.append(_pdf_ser_obj(v))
        parts.append(b">>")
        return b" ".join(parts)
    raise _PDFError("cannot serialize %r" % type(o))


def _wm_ident(pdf_meta):
    """用于标记"已去水印版本"的来源标识。"""
    md5 = (pdf_meta.get("md5") or "").lower()
    if md5 and "-" not in md5:
        return "md5:" + md5
    if md5:
        return "etag:" + md5
    return "size:%d" % (pdf_meta.get("size") or 0)


def _wm_marker_present(path, ident):
    """判断文件是否为本工具写过水印处理的产物。

    标记写成注释行 %SmartEduWMR (ident), 放在 startxref 之前。扫描尾部 64 KiB,
    足够覆盖 xref 区。旧版(/SmartEduWMR)不算, 它需要重下修复。
    """
    try:
        sz = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, sz - 65536))
            tail = f.read()
    except OSError:
        return False
    return (b"%SmartEduWMR (" + ident.encode("latin-1") + b")") in tail


def _wm_legacy_marker_present(path):
    """是否为 1.5.0 及更早版本写出的产物(标记记在 trailer 的 /SmartEduWMR 里)。

    那种写法把更新节写成了经典 xref table, 部分阅读器会解析错位而显示乱码,
    识别出来后应当重下替换, 而不是当作"已完成"跳过。
    """
    try:
        sz = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, sz - 65536))
            tail = f.read()
    except OSError:
        return False
    return b"/SmartEduWMR (" in tail


def _pdf_header_version(data):
    """读取 %PDF-x.y 版本号, 读不到按 1.4 处理。"""
    m = re.match(rb"%PDF-(\d+)\.(\d+)", data[:32])
    return (int(m.group(1)), int(m.group(2))) if m else (1, 4)


def _pdf_xref_at(data, off):
    """返回 off 处的交叉引用节类型: 'table' 或 'stream'。"""
    return "table" if data[off:off + 4] == b"xref" else "stream"


def _pdf_runs(nums):
    """把有序对象号切成连续区间 [(first, last)], 用作 xref 子段。"""
    subs = []
    run_start = prev = nums[0]
    for nnum in nums[1:]:
        if nnum == prev + 1:
            prev = nnum
            continue
        subs.append((run_start, prev))
        run_start = prev = nnum
    subs.append((run_start, prev))
    return subs


def _wm_blank_write(path, data, pdf, obj_nums, ident):
    """增量更新写回: 置空指定对象(改为空内容流)。返回新字节。

    平台的 PDF 多为 PDF-1.7 且使用「交叉引用流」+ 线性化布局。若更新节仍写成
    经典的 cross-reference table, 有些阅读器(WPS 等)会解析错乱, 把字体对象
    定位到错误偏移, 于是整页文字退化成"字形ID当ASCII"的乱码。所以这里按原件
    的风格写: PDF>=1.5 一律用交叉引用流(多段 /Index, 只列出被改写的对象),
    更老的文件才退回经典 table。
    """
    startxref = int(re.search(
        rb"startxref\s+(\d+)", data[data.rfind(b"startxref"):]).group(1))
    out = bytearray(data)
    if not out.endswith(b"\n"):
        out += b"\n"
    offsets = {}
    for num in sorted(obj_nums):
        o = pdf.get(num)
        if not isinstance(o, Stream):
            continue
        d = {k: v for k, v in o.dict.items()
             if not (isinstance(k, Name) and k.name in ("Length", "Filter", "DecodeParms"))}
        raw = zlib.compress(b"q Q")
        d[Name("Filter")] = Name("FlateDecode")
        d[Name("Length")] = len(raw)
        offsets[num] = len(out)
        out += b"%d 0 obj\n" % num
        out += _pdf_ser_obj(d)
        out += b"\nstream\n" + raw + b"\nendstream\nendobj\n"
    if not offsets:
        raise _PDFError("nothing to write")

    tr = pdf.trailers[0]
    size = max(int(tr.get("Size", 0) or 0), max(offsets) + 1)
    use_stream = (_pdf_header_version(data) >= (1, 5)
                  or _pdf_xref_at(data, startxref) == "stream")

    if use_stream:
        # 交叉引用流的对象号取当前最大号之后, 避免与既有对象冲突
        xnum = pdf.max_obj if pdf.xref.get(pdf.max_obj) is None else pdf.max_obj + 1
        offsets[xnum] = len(out)
        xref_off = offsets[xnum]
        index = []
        rows = bytearray()
        for ran in _pdf_runs(sorted(offsets)):
            index += [ran[0], ran[1] - ran[0] + 1]
            for nnum in range(ran[0], ran[1] + 1):
                rows += b"\x01" + offsets[nnum].to_bytes(4, "big") + b"\x00\x00"
        raw = zlib.compress(bytes(rows))
        d = {Name("Type"): Name("XRef"),
             Name("Size"): max(size, xnum + 1),
             Name("W"): [1, 4, 2],
             Name("Index"): index,
             Name("Filter"): Name("FlateDecode"),
             Name("Length"): len(raw),
             Name("Prev"): startxref}
        for key in ("Root", "Info", "ID"):
            v = tr.get(key)
            if v is not None:
                d[Name(key)] = v
        out += b"%d 0 obj\n" % xnum + _pdf_ser_obj(d)
        out += b"\nstream\n" + raw + b"\nendstream\nendobj\n"
    else:
        xref_off = len(out)
        out += b"xref\n"
        for first, last in _pdf_runs(sorted(offsets)):
            out += b"%d %d\n" % (first, last - first + 1)
            for nnum in range(first, last + 1):
                out += b"%010d %05d n \n" % (offsets[nnum], 0)
        parts = [b"<<", b"/Size", b"%d" % size, b"/Prev", b"%d" % startxref]
        for key in ("Root", "Info", "ID"):
            v = tr.get(key)
            if v is not None:
                parts += [b"/" + key.encode(), _pdf_ser_obj(v)]
        parts.append(b">>")
        out += b"trailer\n" + b" ".join(parts)

    # 产物标记: 注释行, 阅读器一律忽略; 放在 startxref 前便于尾部扫描识别
    out += b"\n%SmartEduWMR (" + ident.encode("latin-1") + b")\n"
    out += b"startxref\n%d\n%%%%EOF\n" % xref_off
    return bytes(out)


def strip_pdf_watermark(path, ident, mode):
    """按模式处理一个已下载的原生PDF的水印(就地原子替换)。

    返回结果说明字符串; 无水深/不需处理时返回 None。
    任何异常都不会破坏原文件(失败时保留原文件并在返回值中说明)。
    """
    if mode == "never":
        return None
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        return "水印处理跳过(读取失败: %s)" % e
    try:
        pdf = PDF(data)
        info = _pdf_wm_scan(pdf)
    except Exception as e:  # noqa: BLE001
        return "水印处理跳过(解析失败, 已保留原文件: %s)" % e
    targets = set(info["forms"]) | set(info["aps"])
    if not targets:
        if info["n_direct"] or info["n_shared"]:
            return "平台水印未能自动移除(%d处, 保留原样)" % (
                info["n_direct"] + info["n_shared"])
        return None  # 无水印
    # 幂等: 过滤已置空的对象(此前处理过的不重复处理)
    pending = set()
    for num in targets:
        o = pdf.get(num)
        if not isinstance(o, Stream):
            continue
        try:
            if _pdf_decode_stream(o, pdf) == b"q Q":
                continue
        except _PDFError:
            pass
        pending.add(num)
    if not pending:
        return None  # 水印已处理过
    targets = pending
    if mode == "ask":
        where = "页脚/页眉" if info["n_annots"] else "页脚"
        prompt = "  该PDF含平台水印(%s), 是否移除? [Y/n]: " % where
        if sys.stdin.isatty() and sys.stdout.isatty():
            try:
                ans = input(prompt)
            except (EOFError, KeyboardInterrupt):
                print()
                return "保留水印(已取消)"
            if ans.strip().lower() not in ("", "y", "yes"):
                return "保留水印(按选择)"
        else:
            print("  (非交互环境, 按默认设置移除水印)")
    try:
        new_data = _wm_blank_write(path, data, pdf, targets, ident)
        # 校验: 重新解析 + 关键对象内容为空
        pdf2 = PDF(new_data)
        if len(_pdf_collect_pages(pdf2)) != info["pages"]:
            raise _PDFError("页数校验失败")
        for num in targets:
            o = pdf2.get(num)
            if not isinstance(o, Stream) or _pdf_decode_stream(o, pdf2) != b"q Q":
                raise _PDFError("对象 %d 校验失败" % num)
        tmp = path + ".wmtmp"
        with open(tmp, "wb") as f:
            f.write(new_data)
        os.replace(tmp, path)
    except Exception as e:  # noqa: BLE001
        try:
            if os.path.exists(path + ".wmtmp"):
                os.remove(path + ".wmtmp")
        except OSError:
            pass
        return "水印移除失败(已保留原文件: %s)" % e
    msg = "已移除平台水印(%d处)" % len(targets)
    left = info["n_direct"] + info["n_shared"]
    if left:
        msg += "; %d处未能处理" % left
    return msg


def _process_pdf_file(cand, name_base, out_dir, token, dry_run, wm_mode,
                      title, cid):
    """单个 PDF 候选的 跳过/下载/去水印 流程; 返回结果消息。"""
    dest = os.path.join(out_dir, name_base + ".pdf")
    if os.path.exists(dest):
        is_original = (cand["size"] and os.path.getsize(dest) == cand["size"]
                       and (not cand["md5"] or cand["etag"]
                            or file_md5(dest) == cand["md5"]))
        ident = _wm_ident(cand)
        if is_original:
            if wm_mode != "never" and not dry_run:
                # 原件已存在: 按当前设置就地补水印移除
                wm_note = strip_pdf_watermark(dest, ident, wm_mode)
                if wm_note:
                    return "已存在, %s: %s" % (wm_note, os.path.basename(dest))
            return "已存在, 跳过: %s" % os.path.basename(dest)
        if _wm_marker_present(dest, ident):
            return "已存在(已去水印), 跳过: %s" % os.path.basename(dest)
        if wm_mode != "never" and _wm_legacy_marker_present(dest) and not dry_run:
            # 1.5.0 及更早版本写回的交叉引用节格式有误(部分阅读器显示乱码):
            # 删掉旧产物, 走正常下载流程重新下载并重新处理。
            try:
                os.remove(dest)
                print("  旧版去水印产物已删除, 将重新下载: %s"
                      % os.path.basename(dest), flush=True)
            except OSError:
                pass
    out_dest = unique_dest(out_dir, name_base)
    if dry_run:
        return "[dry-run] %s  <-  %s (%.1f MB)" % (
            os.path.basename(out_dest), cand["path"], cand["size"] / 1048576)
    for host in PDF_HOSTS:
        # 路径可能含中文(如 ISBN_书名_时间戳.pdf), 需百分号编码
        url = "https://%s/%s" % (host, urllib.parse.quote(cand["path"]))
        for attempt in range(3):  # 同一镜像内断点续传重试
            try:
                note = download(url, token, out_dest, cand["size"], cand["md5"])
                wm_note = strip_pdf_watermark(out_dest, _wm_ident(cand), wm_mode)
                if wm_note:
                    note += ", " + wm_note
                return "完成: %s (%.1f MB, %s)" % (
                    os.path.basename(out_dest),
                    os.path.getsize(out_dest) / 1048576, note)
            except AuthError:
                raise
            except Exception as e:  # noqa: BLE001
                print("  %s (第%d次): %s" % (host, attempt + 1, e), flush=True)
                time.sleep(1)
    return "下载失败: %s (%s)" % (title, cid)


def process_one(link, token, out_dir, dry_run, catalog, allow_images=False,
                wm_mode="always", versions_mode="new"):
    m = UUID_RE.search(link)
    if not m:
        return "跳过(无法识别链接): %s" % link[:80]
    cid = m.group(0).lower()
    ct = get_content_type(link)
    standard = ct is None  # 标准教材(含 assets_document 别名)
    detail, last_err, catalog_tried = None, None, False

    if catalog and catalog != "tch_material":  # 用户显式指定的详情目录
        try:
            detail = fetch_detail(cid, catalog, thorough=False)
        except Exception as e:  # noqa: BLE001
            last_err = e
            if standard:
                ct = catalog  # 用户指定的目录正是该资源的类型
                standard = False

    if detail is None and not standard:
        # 非标准资源类型(如 thematic_course 图片书)没有详情JSON,
        # 直接查全量教材目录, 避免先撞出一串403触发WAF限流
        catalog_tried = True
        detail = find_in_catalog(cid)

    if detail is None and standard:
        try:
            detail = fetch_detail(cid, "tch_material")
        except Exception as e:  # noqa: BLE001
            last_err = e

    if detail is None and not catalog_tried:
        time.sleep(2)  # 详情403后稍候再拉目录大文件, 避开限流窗口
        catalog_tried = True
        detail = find_in_catalog(cid)

    if detail is None and not standard:
        try:  # 最后兜底: 平台未来可能为该类型补充详情接口
            detail = fetch_detail(cid, ct, thorough=False)
        except Exception as e:  # noqa: BLE001
            last_err = e

    if detail is None:
        return ("失败: 资源 %s 无法解析(详情接口与教材目录均未命中, "
                "可能被临时限流, 稍后重试); 最后错误: %s" % (cid, last_err))
    title = (((detail.get("global_title") or {}).get("zh-CN"))
             or detail.get("title") or cid)
    cur = pick_pdf(detail)
    if not cur:
        return process_image_book(detail, title, token, out_dir, dry_run, allow_images)
    base = sanitize(title)
    # 组装任务: (文件名基础, 候选)
    jobs = []
    if versions_mode in ("new", "both"):
        jobs.append((base, cur))
    if versions_mode in ("old", "both"):
        try:
            legs = legacy_pdf_candidates(detail, cur, token)
        except Exception as e:  # noqa: BLE001
            legs = []
            print("  旧版探测失败(忽略): %s" % e, flush=True)
        if versions_mode == "old" and not legs:
            return "未找到旧版: %s (%s)" % (title, cid)
        for i, cand in enumerate(legs):
            jobs.append((base + _legacy_suffix(i), cand))
    msgs = []
    for name_base, cand in jobs:
        msgs.append(_process_pdf_file(cand, name_base, out_dir, token,
                                      dry_run, wm_mode, title, cid))
    return "\n  ".join(msgs) if len(msgs) > 1 else msgs[0]


def main():
    ap = argparse.ArgumentParser(
        description="国家中小学智慧教育平台 教材 PDF 下载工具; "
                    "不带参数运行进入交互式界面")
    ap.add_argument("--version", action="version",
                    version="smartedu-pdf " + __version__)
    ap.add_argument("links", nargs="*", help="教材详情页链接或 contentId, 可多个")
    ap.add_argument("-f", "--file", help="批量文件, 每行一个链接或 ID, # 开头为注释")
    ap.add_argument("-o", "--out", default=None,
                    help="输出目录 (仅本次; 默认使用设置中的目录, 否则当前目录)")
    ap.add_argument("-n", "--dry-run", action="store_true",
                    help="只显示将下载的文件, 不实际下载")
    ap.add_argument("--catalog", default="tch_material",
                    help="资源目录类型 (默认 tch_material)")
    ap.add_argument("--images", action="store_true",
                    help="本次强制合成: 无原生PDF时下载页面图并合成PDF")
    ap.add_argument("--watermark", choices=list(WM_MODES),
                    help="本次水印处理(覆盖设置): always/never/ask")
    ap.add_argument("--versions", choices=list(VERSIONS_MODES),
                    help="教材版本(覆盖设置): new=仅新版 / both=新版+旧版 / old=仅旧版")
    ap.add_argument("--set-watermark", choices=list(WM_MODES),
                    help="保存水印处理默认设置后退出")
    ap.add_argument("--set-images", choices=list(IMAGES_MODES),
                    help="保存无原生PDF教材的处理设置后退出: ask/auto/skip")
    ap.add_argument("--set-versions", choices=list(VERSIONS_MODES),
                    help="保存教材版本设置后退出: new/both/old")
    ap.add_argument("--set-out", metavar="DIR",
                    help="保存默认输出目录后退出")
    ap.add_argument("--token", help="配置登录令牌并保存到本地")
    ap.add_argument("--logout", action="store_true", help="清除已保存的令牌")
    args = ap.parse_args()

    # 非终端输出(管道/重定向)统一转 UTF-8, 避免中文乱码
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty():
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass

    if args.set_watermark or args.set_images or args.set_versions or args.set_out:
        cfg = load_settings()
        if args.set_watermark:
            cfg["watermark"] = args.set_watermark
            print("已保存: 水印处理 = %s" % WM_LABELS[args.set_watermark])
        if args.set_images:
            cfg["images"] = args.set_images
            print("已保存: 无原生PDF教材 = %s" % IMAGES_LABELS[args.set_images])
        if args.set_versions:
            cfg["versions"] = args.set_versions
            print("已保存: 教材版本 = %s" % VERSIONS_LABELS[args.set_versions])
        if args.set_out:
            cfg["out"] = os.path.abspath(os.path.expanduser(args.set_out))
            print("已保存: 默认输出目录 = %s" % cfg["out"])
        save_settings(cfg)
        print("(文件: %s)" % SETTINGS_FILE)
        return 0

    if args.logout:
        if os.path.exists(TOKEN_FILE):
            os.remove(TOKEN_FILE)
            print("已清除令牌: %s" % TOKEN_FILE)
        else:
            print("没有已保存的令牌")
        return 0

    if args.token:
        token = args.token.strip()
        if len(token) < 20:
            print("令牌看起来不正确, 请重新获取")
            return 2
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write(token)
        print("令牌已保存到 %s" % TOKEN_FILE)

    links = list(args.links)
    if args.file:
        with open(args.file, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    links.append(line)
    if not links:
        if sys.stdin.isatty() and sys.stdout.isatty():
            session = {}
            if args.watermark:
                session["watermark"] = args.watermark
            if args.images:
                session["images"] = "auto"
            if args.versions:
                session["versions"] = args.versions
            if args.out:
                session["out"] = args.out
            return interactive(session)
        ap.print_help()
        return 0
    im_mode = "auto" if args.images else current_images_mode()
    return run_download(links, current_out(args.out), args.dry_run, args.catalog,
                        allow_images=images_allow_value(im_mode),
                        wm_mode=current_wm_mode(args.watermark),
                        versions_mode=current_versions_mode(args.versions))


# ==================== 交互式界面 (TUI) ====================
# 方向键菜单(终端支持时); 不支持则自动降级为编号选择。
# 所有设置与命令行参数等价 —— 参数是给脚本/Agent 的备用入口。

TOKEN_JS = ('copy(JSON.parse(JSON.parse(localStorage[Object.keys(localStorage)'
            '.find(k=>k.includes("ND_UC_AUTH")&&k.endsWith("&token"))]).value)'
            '.access_token)')

HELP_LINES = [
    "下载    主菜单 →「下载教材」, 粘贴链接(每行一个), 空行开始下载",
    "        链接支持: 详情页完整链接 / 含 contentId 的链接 / 裸 UUID",
    "版本    可选下载旧版教材(存档文件名如 pdf.pdf 的初代版本)",
    "        设置「教材版本」为 新版+旧版 或 仅旧版; 旧版文件名为「(旧版)」后缀",
    "水印    平台在直接下载的原生 PDF 上有页眉/页脚水印, 默认自动移除;",
    "        该设置仅对原生 PDF 生效, 图片合成版不受影响",
    "令牌    平台需登录: 先在「登录令牌」中粘贴(获取方法见该页)",
    "命令行  脚本/Agent 用法: smartedu-pdf <链接>  (-h 查看全部参数)",
    "外部依赖 无(纯标准库); 设置文件与令牌文件见「设置」页页脚",
]


def _tui_enable_vt():
    """Windows 10+: 为控制台启用 ANSI 转义; 其他平台直接视为可用。"""
    if os.name != "nt":
        return True
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        m = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(m)):
            return bool(k.SetConsoleMode(h, m.value | 0x0004))
    except Exception:  # noqa: BLE001
        pass
    return False


def _tui_can_raw():
    """当前环境能否读取单键(方向键菜单)。"""
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return False
    except Exception:  # noqa: BLE001
        return False
    if os.name == "nt":
        try:
            import msvcrt  # noqa: F401
            return _tui_enable_vt()
        except Exception:  # noqa: BLE001
            return False
    try:
        import termios  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


class TUI:
    """极简终端菜单: 原地重绘 + 方向键; 不支持时降级为编号输入。"""

    def __init__(self):
        self.raw = _tui_can_raw()
        self._lines = 0  # 当前菜单块占用的行数

    # ---- 按键 ----
    def _read_key(self):
        """返回 up/down/left/right/enter/esc/ctrl-c/字符; 无效返回 None。"""
        if os.name == "nt":
            import msvcrt
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                ch2 = msvcrt.getwch()
                return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(ch2)
            if ch == "\r":
                return "enter"
            if ch == "\x1b":
                return "esc"
            if ch == "\x03":
                return "ctrl-c"
            return ch.lower() if ch.isprintable() else None
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            ch = sys.stdin.read(1)
            if ch == "\x1b":
                seq = sys.stdin.read(2)
                return {"[A": "up", "[B": "down",
                        "[C": "right", "[D": "left"}.get(seq, "esc")
            if ch in ("\r", "\n"):
                return "enter"
            if ch == "\x03":
                return "ctrl-c"
            return ch.lower() if ch.isprintable() else None
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    # ---- 绘制 ----
    def _draw(self, lines):
        out = []
        if self._lines:
            out.append("\x1b[%dA" % self._lines)
        out.append("\x1b[?25l")
        for ln in lines:
            out.append("\x1b[2K" + ln + "\n")
        extra = self._lines - len(lines)
        if extra > 0:
            for _ in range(extra):
                out.append("\x1b[2K\n")
            out.append("\x1b[%dA" % extra)
        out.append("\x1b[?25h")
        sys.stdout.write("".join(out))
        sys.stdout.flush()
        self._lines = len(lines)

    def erase(self):
        """清除当前菜单块, 光标回到块的起始行。"""
        if self.raw and self._lines:
            out = ["\x1b[%dA" % self._lines]
            for _ in range(self._lines):
                out.append("\x1b[2K\n")
            out.append("\x1b[%dA" % self._lines)
            out.append("\x1b[?25h")
            sys.stdout.write("".join(out))
            sys.stdout.flush()
        self._lines = 0

    # ---- 菜单 ----
    def menu(self, title, items, allow_back=True):
        """title 可含 \n; items=[(label, desc)]; 返回下标, None=返回/退出。"""
        if not self.raw:
            return self._menu_plain(title, items, allow_back)
        n = len(items)
        sel = 0
        while True:
            lines = [""]
            lines += ["  " + t for t in str(title).split("\n")]
            lines.append("")
            for i, (label, desc) in enumerate(items):
                cur = "❯" if i == sel else " "
                row = "  %s %s" % (cur, label)
                if desc:
                    row += "    " + desc
                lines.append(row)
            lines.append("")
            line_foot = "  ↑↓ 移动 · Enter 确认 · 数字直达"
            if allow_back:
                line_foot += " · q 返回"
            lines.append(line_foot)
            self._draw(lines)
            k = self._read_key()
            if not isinstance(k, str):
                continue
            if k == "up":
                sel = (sel - 1) % n
            elif k == "down":
                sel = (sel + 1) % n
            elif k == "enter":
                self.erase()
                return sel
            elif k in ("ctrl-c", "esc") or (k == "q" and allow_back):
                self.erase()
                return None
            elif k.isdigit() and 1 <= int(k) <= n:
                self.erase()
                return int(k) - 1

    def _menu_plain(self, title, items, allow_back):
        print("")
        for t in str(title).split("\n"):
            print("  " + t)
        print("")
        for i, (label, desc) in enumerate(items, 1):
            row = "   %d. %s" % (i, label)
            if desc:
                row += "    " + desc
            print(row)
        hint = "输入数字选择" + (", q 返回" if allow_back else "")
        while True:
            try:
                raw = input("\n  [%s]> " % hint).strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return None
            if raw in ("q", "b") and allow_back:
                return None
            if raw.isdigit() and 1 <= int(raw) <= len(items):
                return int(raw) - 1
            print("  输入无效, 请重试")

    def wait_key(self, msg="按任意键返回菜单"):
        if self.raw:
            sys.stdout.write("  " + msg + " ")
            sys.stdout.flush()
            try:
                self._read_key()
            except KeyboardInterrupt:
                pass
            sys.stdout.write("\r\x1b[2K")
            sys.stdout.flush()
        else:
            try:
                input("  " + msg + " (回车)")
            except (EOFError, KeyboardInterrupt):
                print()

    def prompt(self, msg, default=None):
        """文本输入; 返回字符串(可为空), None=取消(Esc/中断)。"""
        hint = (" (回车 = %s)" % default) if default else ""
        try:
            return input("  %s%s: " % (msg, hint)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None


# ---- 各屏 ----

def _tui_download(ui, session):
    out = current_out(session.get("out"))
    print("")
    print("  ── 下载教材 ──")
    print("  当前设置: 版本 %s · 水印 %s · 图片书 %s · 输出 %s" % (
        VERSIONS_LABELS[current_versions_mode(session.get("versions"))],
        WM_LABELS[current_wm_mode(session.get("watermark"))],
        IMAGES_LABELS[current_images_mode(session.get("images"))], out))
    if not load_token():
        print("")
        print("  尚未配置登录令牌, 无法下载。请先到「登录令牌」中设置。")
        ui.wait_key()
        return
    raw = ui.prompt("输出目录", out)
    if raw is None:
        return
    if raw:
        out = os.path.abspath(os.path.expanduser(raw))
    links = []
    print("")
    print("  粘贴教材链接或 contentId, 每行一个; 空行 = 开始下载; b = 返回")
    while True:
        try:
            line = input("  链接[%d]> " % (len(links) + 1)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not line:
            break
        if line.lower() in ("b", "back"):
            return
        links.append(line)
    if not links:
        print("  未输入链接")
        return
    print("")
    rc = run_download(links, out,
                      allow_images=images_allow_value(
                          current_images_mode(session.get("images"))),
                      wm_mode=current_wm_mode(session.get("watermark")),
                      versions_mode=current_versions_mode(session.get("versions")))
    ui.wait_key("完成(退出码 %d)。按任意键返回菜单" % rc)


def _tui_settings(ui, session):
    while True:
        wm = current_wm_mode(session.get("watermark"))
        im = current_images_mode(session.get("images"))
        vs = current_versions_mode(session.get("versions"))
        out = current_out(session.get("out"))
        out_show = out if len(out) <= 40 else "…" + out[-39:]
        idx = ui.menu("设置  (保存于 %s)" % SETTINGS_FILE, [
            ("教材版本", "当前: " + VERSIONS_LABELS[vs]),
            ("水印处理", "当前: " + WM_LABELS[wm]),
            ("无原生PDF教材", "当前: " + IMAGES_LABELS[im]),
            ("默认输出目录", "当前: " + out_show),
            ("返回", ""),
        ])
        if idx is None or idx == 4:
            return
        if idx == 0:
            _tui_pick_versions(ui, session)
        elif idx == 1:
            _tui_pick_watermark(ui, session)
        elif idx == 2:
            _tui_pick_images(ui, session)
        elif idx == 3:
            _tui_pick_out(ui, session)


def _tui_pick_versions(ui, session):
    order = list(VERSIONS_MODES)
    cur = current_versions_mode(session.get("versions"))
    descs = {"new": "只下载当前最新版本(默认)",
             "both": "新版 + 旧版一起下载(旧版加「(旧版)」后缀)",
             "old": "只下载旧版(档案中的初代版本)"}
    items = [(("● " if m == cur else "   ") + VERSIONS_LABELS[m], descs[m]) for m in order]
    idx = ui.menu("教材版本", items)
    if idx is None:
        return
    cfg = load_settings()
    cfg["versions"] = order[idx]
    save_settings(cfg)
    session.pop("versions", None)
    print("  ✓ 教材版本已保存: %s" % VERSIONS_LABELS[order[idx]])


def _tui_pick_watermark(ui, session):
    order = list(WM_MODES)
    cur = current_wm_mode(session.get("watermark"))
    descs = {"always": "下载后自动移除(推荐)",
             "never": "保留平台原始水印",
             "ask": "每个文件下载时询问一次"}
    items = [(("● " if m == cur else "   ") + WM_LABELS[m], descs[m]) for m in order]
    idx = ui.menu("水印处理  (仅直接下载的原生PDF生效)", items)
    if idx is None:
        return
    cfg = load_settings()
    cfg["watermark"] = order[idx]
    save_settings(cfg)
    session.pop("watermark", None)
    print("  ✓ 水印处理已保存: %s" % WM_LABELS[order[idx]])


def _tui_pick_images(ui, session):
    order = list(IMAGES_MODES)
    cur = current_images_mode(session.get("images"))
    descs = {"ask": "遇到时询问是否合成(默认)",
             "auto": "自动下载页面图并合成PDF",
             "skip": "跳过, 只提示"}
    items = [(("● " if m == cur else "   ") + IMAGES_LABELS[m], descs[m]) for m in order]
    idx = ui.menu("无原生PDF的教材  (如体育与健康, 平台端为图片渲染)", items)
    if idx is None:
        return
    cfg = load_settings()
    cfg["images"] = order[idx]
    save_settings(cfg)
    session.pop("images", None)
    print("  ✓ 图片书处理已保存: %s" % IMAGES_LABELS[order[idx]])


def _tui_pick_out(ui, session):
    cur = current_out(session.get("out"))
    raw = ui.prompt("新输出目录 (回车保留当前)", cur)
    if raw is None or not raw:
        return
    p = os.path.abspath(os.path.expanduser(raw))
    cfg = load_settings()
    cfg["out"] = p
    save_settings(cfg)
    session.pop("out", None)
    print("  ✓ 默认输出目录已保存: %s" % p)


def _tui_token(ui):
    while True:
        tok = load_token()
        status = ("已配置 (长度 %d)" % len(tok)) if tok else "未配置"
        idx = ui.menu("登录令牌 — %s" % status, [
            ("更新令牌", "从浏览器粘贴; 获取方法在下一页"),
            ("清除令牌", ""),
            ("返回", ""),
        ])
        if idx is None or idx == 2:
            return
        if idx == 0:
            ui.erase()
            print("")
            print("  获取方法: 浏览器登录 basic.smartedu.cn → F12 → Console 运行:")
            print("    " + TOKEN_JS)
            raw = ui.prompt("粘贴令牌 (空=取消)")
            if raw is None or not raw:
                continue
            tok2 = raw.strip().strip('"').strip("'")
            if len(tok2) < 20:
                print("  令牌看起来不正确(过短), 未保存")
                ui.wait_key("按任意键继续")
                continue
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                f.write(tok2)
            print("  ✓ 令牌已保存到 %s" % TOKEN_FILE)
            ui.wait_key("按任意键继续")
        elif idx == 1:
            ui.erase()
            print("")
            if os.path.exists(TOKEN_FILE):
                os.remove(TOKEN_FILE)
                print("  ✓ 已清除令牌")
            else:
                print("  没有已保存的令牌")
            ui.wait_key("按任意键继续")


def _tui_help(ui):
    print("")
    print("  帮助")
    print("")
    for t in HELP_LINES:
        print("  " + t)
    print("")
    print("  设置文件: %s" % SETTINGS_FILE)
    print("  令牌文件: %s" % TOKEN_FILE)
    print("")
    ui.wait_key()


def interactive(session=None):
    """交互式主界面(TUI)。session: 会话级覆盖(来自命令行参数)。"""
    session = dict(session or {})
    ui = TUI()
    try:
        while True:
            tok = load_token()
            wm = current_wm_mode(session.get("watermark"))
            im = current_images_mode(session.get("images"))
            vs = current_versions_mode(session.get("versions"))
            out = current_out(session.get("out"))
            out_show = out if len(out) <= 36 else "…" + out[-35:]
            title = ("smartedu-pdf %s — 国家中小学智慧教育平台 · 教材下载\n"
                     "令牌 %s · 版本 %s · 水印 %s · 图片书 %s · 输出 %s" % (
                         __version__,
                         "已配置" if tok else "未配置(需先设置)",
                         VERSIONS_LABELS[vs], WM_LABELS[wm],
                         IMAGES_LABELS[im], out_show))
            idx = ui.menu(title, [
                ("下载教材", "粘贴链接并批量下载"),
                ("设置", "教材版本 / 水印 / 图片书合成 / 输出目录"),
                ("登录令牌", "已配置" if tok else "未配置 — 下载前需设置"),
                ("帮助", "使用说明"),
                ("退出", ""),
            ])
            if idx is None or idx == 4:
                ui.erase()
                print("  已退出。")
                return 0
            if idx == 0:
                _tui_download(ui, session)
            elif idx == 1:
                _tui_settings(ui, session)
            elif idx == 2:
                _tui_token(ui)
            elif idx == 3:
                _tui_help(ui)
    except KeyboardInterrupt:
        ui.erase()
        print()
        return 0


def run_download(links, out_dir, dry_run=False, catalog="tch_material",
                 allow_images=False, wm_mode="always", versions_mode="new"):
    """批量下载主流程, 返回退出码。
    allow_images: True强制合成 / False跳过 / None逐个询问。
    wm_mode: 直接下载PDF的水印处理 always/never/ask。
    versions_mode: 教材版本 new=仅新版 / both=新版+旧版 / old=仅旧版。"""
    token = load_token()
    if not token and not dry_run:
        print(TOKEN_HELP)
        return 2
    os.makedirs(out_dir, exist_ok=True)

    # 按 contentId 去重, 保持顺序
    seen, uniq = set(), []
    for l in links:
        m = UUID_RE.search(l)
        key = m.group(0).lower() if m else l
        if key not in seen:
            seen.add(key)
            uniq.append(l)

    ok = fail = 0
    for i, link in enumerate(uniq, 1):
        print("[%d/%d] %s" % (i, len(uniq), link[:100]), flush=True)
        try:
            msg = process_one(link, token, out_dir, dry_run, catalog,
                              allow_images, wm_mode, versions_mode)
            print("  " + msg, flush=True)
            if msg.startswith(("完成", "已存在", "[dry-run", "跳过")):
                ok += 1
            else:
                fail += 1
        except AuthError as e:
            print("  %s\n%s" % (e, TOKEN_HELP), flush=True)
            return 2
        except Exception as e:  # noqa: BLE001
            print("  失败: %s" % e, flush=True)
            fail += 1
        if i < len(uniq):
            time.sleep(1)  # 对公共服务保持礼貌
    print("总结: 成功/跳过 %d, 失败 %d" % (ok, fail))
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
