#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ============================================================================
#  pack.py —— 把 Windows 版打成可以拷走的一个 zip
#
#  做四件事：
#    1. 把 README.md 转成单文件 README.html（拷给别人时双击就能看，比 .md 友好）
#    2. 把该进包的文件收进 dist/wb-browser-proxy-win/
#    3. 打 zip（包内路径全 ASCII —— 压缩包里的中文文件名在老解压工具上会乱码）
#    4. 算 sha256，写 PACKAGE-INFO.txt
#
#  用法：python3 tools/pack.py
# ============================================================================

import hashlib
import html
import os
import re
import shutil
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DIST = os.path.join(ROOT, "dist")
STAGE = os.path.join(DIST, "wb-browser-proxy-win")
SHOTS = os.path.join(ROOT, "tools", "verify-run", "shots")
STAMP = time.strftime("%Y%m%d")


def app_version():
    """从主脚本里读 VERSION，避免打包时版本号漂移（手抄一定会漏改）。"""
    try:
        with open(os.path.join(ROOT, "wb-proxy-win.py"), "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VERSION"):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return "0.0"


# ------------------------------------------------------------ Markdown → HTML

def md_to_html(md, title):
    """只支持 README 用到的那些语法，够用就好，不引第三方库。"""
    out = []
    lines = md.split("\n")
    i = 0

    def inline(t):
        t = html.escape(t, quote=False)
        t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
        t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
        return t

    while i < len(lines):
        ln = lines[i]
        # 代码块
        if ln.strip().startswith("```"):
            i += 1
            buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            out.append("<pre>" + html.escape("\n".join(buf)) + "</pre>")
            continue
        # 表格
        if ln.strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            head = [c.strip() for c in ln.strip().strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            t = ["<table><thead><tr>"] + ["<th>" + inline(c) + "</th>" for c in head] + ["</tr></thead><tbody>"]
            for r in rows:
                t.append("<tr>" + "".join("<td>" + inline(c) + "</td>" for c in r) + "</tr>")
            t.append("</tbody></table>")
            out.append("".join(t))
            continue
        # 标题
        m = re.match(r"^(#{1,4})\s+(.*)$", ln)
        if m:
            lv = len(m.group(1))
            out.append("<h%d>%s</h%d>" % (lv, inline(m.group(2)), lv))
            i += 1
            continue
        # 分隔线
        if ln.strip() in ("---", "***"):
            out.append("<hr>")
            i += 1
            continue
        # 引用
        if ln.strip().startswith(">"):
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append("<blockquote>" + inline(" ".join(buf)) + "</blockquote>")
            continue
        # 列表
        if re.match(r"^\s*([-*]|\d+\.)\s+", ln):
            ordered = bool(re.match(r"^\s*\d+\.\s+", ln))
            tag = "ol" if ordered else "ul"
            buf = []
            while i < len(lines) and re.match(r"^\s*([-*]|\d+\.)\s+", lines[i]):
                item = re.sub(r"^\s*([-*]|\d+\.)\s+", "", lines[i])
                buf.append("<li>" + inline(item) + "</li>")
                i += 1
            out.append("<%s>%s</%s>" % (tag, "".join(buf), tag))
            continue
        if not ln.strip():
            i += 1
            continue
        out.append("<p>" + inline(ln) + "</p>")
        i += 1

    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%s</title><style>
:root{--fg:#1f2329;--sub:#697386;--line:#e4e7eb;--accent:#2563eb;--code:#f7f8fa;--chip:#eef1f6}
@media (prefers-color-scheme:dark){:root{--fg:#e9ebee;--sub:#9aa2ad;--line:#2e323b;
--accent:#5b8cff;--code:#191b21;--chip:#262a33}}
body{margin:0;background:transparent;color:var(--fg);padding:26px 16px 60px;
font:15px/1.75 -apple-system,"Microsoft YaHei","Noto Sans CJK SC",system-ui,sans-serif}
.w{max-width:860px;margin:0 auto}
h1{font-size:25px;margin:0 0 18px;padding-bottom:12px;border-bottom:2px solid var(--line)}
h2{font-size:19px;margin:34px 0 12px;padding-left:10px;border-left:4px solid var(--accent)}
h3{font-size:16px;margin:24px 0 10px}
h4{font-size:15px;margin:20px 0 8px;color:var(--sub)}
p{margin:10px 0}
code{background:var(--code);border:1px solid var(--line);border-radius:5px;
padding:1px 5px;font-family:ui-monospace,Consolas,monospace;font-size:13px}
pre{background:var(--code);border:1px solid var(--line);border-radius:9px;padding:13px;
overflow:auto;font-size:13px;line-height:1.6}
pre code{background:none;border:0;padding:0}
table{width:100%%;border-collapse:collapse;font-size:14px;margin:14px 0}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--sub);font-weight:600;background:var(--chip)}
blockquote{margin:14px 0;padding:11px 14px;border-left:4px solid var(--accent);
background:var(--chip);border-radius:0 8px 8px 0;color:var(--sub)}
hr{border:0;border-top:1px solid var(--line);margin:26px 0}
ul,ol{margin:10px 0;padding-left:24px}
li{margin:5px 0}
</style></head><body><div class="w">
%s
</div></body></html>
""" % (html.escape(title), "\n".join(out))


# ------------------------------------------------------------ 打包

def copy(src, dst_rel, keep_mode=False):
    dst = os.path.join(STAGE, dst_rel)
    d = os.path.dirname(dst)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    if not os.path.isfile(src):
        return False
    if not keep_mode:
        with open(src, "rb") as a:
            data = a.read()
        with open(dst, "wb") as b:
            b.write(data)
    else:
        shutil.copy2(src, dst)
    return True


def main():
    if os.path.isdir(DIST):
        shutil.rmtree(DIST, ignore_errors=True)
    os.makedirs(STAGE, exist_ok=True)

    print("▶ 1/5 生成 README.html")
    md = open(os.path.join(ROOT, "README.md"), "r", encoding="utf-8").read()
    htm = md_to_html(md, "浏览器代理开关 · Windows 版 · 使用说明")
    with open(os.path.join(STAGE, "README.html"), "w", encoding="utf-8") as f:
        f.write(htm)
    print("   ✔ README.html  %.1f KB" % (len(htm.encode("utf-8")) / 1024.0))

    print("▶ 2/5 收文件进暂存目录")
    got, miss = [], []
    for f in ["wb-proxy-win.py", "README.md", "start.bat", "stop.bat",
              "install.bat", "uninstall.bat", "selfcheck.bat", "_run.bat"]:
        (got if copy(os.path.join(ROOT, f), f) else miss).append(f)
        if f.endswith(".bat"):
            p = os.path.join(STAGE, f)
            if os.path.isfile(p):
                os.chmod(p, 0o755)
    for f in ["verify-win-ui.cjs", "verify-win-ui.sh", "test-all.py"]:
        src = os.path.join(ROOT, "tools", f)
        (got if copy(src, os.path.join("tools", f)) else miss).append("tools/" + f)
    # 界面截图（ASCII 文件名：压缩包里的中文名在部分解压工具上会乱码）
    # ★ 踩过的坑：这里原本写成 screenshots/1-状态页.png，虽然 zipfile 会带 UTF-8
    #   标记、现代解压工具也认，但"包里全 ASCII"更省心，一律改掉。
    shots = [("win-界面-状态.png", "screenshots/1-status.png"),
             ("win-界面-备份.png", "screenshots/2-backups.png"),
             ("win-界面-窄屏.png", "screenshots/3-narrow.png")]
    for s, d in shots:
        (got if copy(os.path.join(SHOTS, s), d) else miss).append(d)
    print("   ✔ %d 个文件" % len(got))
    if miss:
        print("   ! 缺：%s" % miss)

    # ---- 硬性检查：别让编码问题悄悄溜进包里 ----
    print("▶ 3/5 检查编码（包内路径全 ASCII、.bat 全 ASCII）")
    problems = []
    for r, ds, fs in os.walk(STAGE):
        for f in fs:
            p = os.path.join(r, f)
            rel = os.path.relpath(p, STAGE).replace(os.sep, "/")
            try:
                rel.encode("ascii")
            except UnicodeEncodeError:
                problems.append("路径含非 ASCII：%s" % rel)
            if f.lower().endswith(".bat"):
                data = open(p, "rb").read()
                if any(b > 127 for b in data):
                    bad = [b for b in data if b > 127][:5]
                    problems.append(".bat 含非 ASCII 字节（cmd 在 GBK 下会乱码）：%s %r" % (rel, bad))
    if problems:
        print("")
        for x in problems:
            print("   ✘ %s" % x)
        print("\n   ⛔ 打包中止 —— 先修掉上面这些再打。")
        return 1
    print("   ✔ 全部通过（%d 个 .bat 均为纯 ASCII）" % len([1 for f in got if f.endswith(".bat")]))

    print("▶ 4/5 写 PACKAGE-INFO.txt")
    info = []
    info.append("浏览器代理开关 · Windows 版")
    info.append("打包时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    info.append("")
    info.append("【怎么用】")
    info.append("  1. 解压到任意目录")
    info.append("  2. 双击 install.bat   —— 装到本机 + 桌面上多两个图标")
    info.append("  3. 双击桌面的「浏览器代理开关」—— 界面会自己在浏览器里打开")
    info.append("")
    info.append("  只想试一下不想装：直接双击 start.bat 就行。")
    info.append("")
    info.append("【需要什么】只需要 Python 3（3.6 以上）。没装的话去 python.org 装，")
    info.append("  安装时勾上 Add python.exe to PATH。没有第三方依赖，不联网。")
    info.append("")
    info.append("【特别提醒】改完策略必须把所有 Chrome / Edge 窗口【完全退出再重开】。")
    info.append("  Windows 上还有个坑：Chrome 默认关窗口后仍在后台跑，要去任务管理器")
    info.append("  确认 chrome.exe 一个不剩。核对：地址栏输 chrome://policy。")
    info.append("")
    info.append("【为什么不用管理员】策略写在用户级 HKCU\\Software\\Policies\\ 下，")
    info.append("  用户级就生效，所以不会弹 UAC。")
    info.append("")
    info.append("打包内容：")
    for r, d, fs in os.walk(STAGE):
        for f in sorted(fs):
            p = os.path.join(r, f)
            rel = os.path.relpath(p, STAGE)
            info.append("  %-34s %8d 字节" % (rel.replace(os.sep, "/"), os.path.getsize(p)))
    txt = "\n".join(info) + "\n"
    with open(os.path.join(STAGE, "PACKAGE-INFO.txt"), "w", encoding="utf-8-sig") as f:
        f.write(txt)
    print("   ✔ PACKAGE-INFO.txt")

    print("▶ 5/5 打 zip")
    zipname = "wb-browser-proxy-win-v%s-%s.zip" % (app_version(), STAMP)
    zippath = os.path.join(DIST, zipname)
    n = 0
    with zipfile.ZipFile(zippath, "w", zipfile.ZIP_DEFLATED) as z:
        for r, ds, fs in os.walk(STAGE):
            for f in sorted(fs):
                p = os.path.join(r, f)
                rel = os.path.relpath(p, DIST)          # 含顶层目录名
                z.write(p, rel.replace(os.sep, "/"))
                n += 1
    size = os.path.getsize(zippath)
    h = hashlib.sha256(open(zippath, "rb").read()).hexdigest()
    print("   ✔ %s（%d 个文件，%.1f KB）" % (zipname, n, size / 1024.0))
    print("   sha256 = %s" % h)
    print("")
    print("   包内顶层目录：wb-browser-proxy-win/")
    print("   位置：%s" % zippath)
    return 0


if __name__ == "__main__":
    sys.exit(main())
