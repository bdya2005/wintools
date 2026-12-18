#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ============================================================================
#  wb-proxy-win.py —— Windows 版「浏览器代理开关」
#
#  从统信 UOS 版 browser-proxy.sh + wb-proxy-gui.py 移植而来。
#
#  为什么 Windows 上要另写一层：
#    UOS 上 Chromium 系浏览器读 /etc/browser/policies/managed/*.json（要 root）；
#    Windows 上它读的是【注册表策略】：
#        HKCU\Software\Policies\Google\Chrome      ProxyMode / ProxyPacUrl / ...
#        HKCU\Software\Policies\Microsoft\Edge     同上
#        HKCU\Software\Policies\Chromium           同上
#    用户级 HKCU 就生效 ⇒ 本工具【不需要管理员权限、不弹 UAC】。
#    策略优先级高于浏览器设置界面里的「代理设置」，用户改不动，这正是我们要的。
#
#  用法（命令行）：
#     python wb-proxy-win.py status            # 只看状态（默认）
#     python wb-proxy-win.py on                # 按当前配置「启动代理」
#     python wb-proxy-win.py off               # 浏览器改成「纯直连」
#     python wb-proxy-win.py list              # 列出历史备份
#     python wb-proxy-win.py restore <目录名|original>
#     python wb-proxy-win.py start             # 起图形界面（挑端口→开浏览器）
#     python wb-proxy-win.py stop              # 关掉图形界面服务
#     python wb-proxy-win.py install           # 装到本机 + 建桌面图标
#     python wb-proxy-win.py uninstall         # 按安装清单回退
#     python wb-proxy-win.py selfcheck         # 环境自检
#
#  重要（跟 UOS 版一样的两条）：
#     · 改完必须把 Chrome / Edge 【完全退出再重开】—— 策略只在启动时读一次。
#       注意 Windows 特有陷阱：Chrome 默认「关闭窗口后继续运行后台应用」，
#       光关窗口不算退出，要么进设置关掉它，要么在任务管理器里确认
#       chrome.exe / msedge.exe 一个都不剩。
#     · 改完可以在浏览器地址栏打开 chrome://policy 或 edge://policy 亲眼核对，
#       比猜可靠得多。
# ============================================================================

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP = "wb-proxy-win"
VERSION = "1.1"
IS_WINDOWS = (os.name == "nt")

# ---------------------------------------------------------------- 路径定位

SELF = os.path.abspath(__file__)
HERE = os.path.dirname(SELF)


def data_dir():
    """数据目录：设置、日志、备份都放这里。可用 WB_DATA 覆盖（测试/便携用）。"""
    env = os.environ.get("WB_DATA")
    if env:
        d = env
    elif IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
        d = os.path.join(base, "wb-browser-proxy")
    else:
        d = os.path.join(os.path.expanduser("~"), ".local", "share", "wb-browser-proxy")
    try:
        if not os.path.isdir(d):
            os.makedirs(d)
        return d
    except Exception:
        alt = os.path.join(os.path.expanduser("~"), ".wb-browser-proxy")
        try:
            os.makedirs(alt, exist_ok=True)
        except Exception:
            pass
        return alt


DATA = data_dir()
SETTINGS_F = os.path.join(DATA, "settings.json")
PORTFILE_F = os.path.join(DATA, "port.txt")
LOG_F = os.path.join(DATA, "gui.log")
MANIFEST_F = os.path.join(DATA, "installed.manifest")
FAKEREG_F = os.path.join(DATA, "fakereg.json")   # 仅非 Windows 演练用

# 备份根目录：可用 WB_BKROOT 覆盖（离线演练用）
BKROOT = os.environ.get("WB_BKROOT") or os.path.join(DATA, "backup", "browser-policy")

DEFAULT_SETTINGS = {
    "version": VERSION,
    "pmode": "pac_script",                        # pac_script | fixed_servers
    "pac_url": "http://127.0.0.1:8089/proxy.pac",
    "fixed_proxy": "socks5://127.0.0.1:40000",
    "scope": "User",                               # User = HKCU 免管理员 | Machine = HKLM 需管理员
    "doh_off": False,                              # 是否顺带关掉浏览器自带 DoH
    "targets": ["chrome", "edge", "chromium"],
}

TARGETS = {
    "chrome":   {"label": "Google Chrome", "sub": r"Software\Policies\Google\Chrome"},
    "edge":     {"label": "Microsoft Edge", "sub": r"Software\Policies\Microsoft\Edge"},
    "chromium": {"label": "Chromium",       "sub": r"Software\Policies\Chromium"},
}

BYPASS_LIST = "localhost;127.0.0.1;*.local;<local>"


VALID_MODES = ("pac_script", "fixed_servers")
VALID_SCOPES = ("User", "Machine")


def clean_update(upd):
    """从一份"用户/界面给来的乱七八糟字段"里挑出合法的。返回 (干净字段, 被拒字段名)。

    ★ 校验放在这一层，不能只放在 HTTP 接口里 —— 因为 settings.json 是**允许手改的**
      （使用说明里就是这么写的）。手改一个 "pmode": "pac" 进去，界面点「启动代理」
      就会往注册表写 ProxyMode=pac，Chrome 直接无视，人还找不到原因。
      所以凡是进配置的值，不管从哪儿来，都得过这一关。
    """
    good, rejected = {}, []
    upd = upd or {}
    if not isinstance(upd, dict):
        return good, ["(不是键值对)"]
    if "pmode" in upd:
        if upd["pmode"] in VALID_MODES:
            good["pmode"] = upd["pmode"]
        else:
            rejected.append("pmode")
    for k in ("pac_url", "fixed_proxy"):
        if k in upd:
            v = upd[k]
            if isinstance(v, str) and v.strip():
                good[k] = v.strip()
            else:
                rejected.append(k)
    if "scope" in upd:
        if upd["scope"] in VALID_SCOPES:
            good["scope"] = upd["scope"]
        else:
            rejected.append("scope")
    if "doh_off" in upd:
        good["doh_off"] = bool(upd["doh_off"])
    if "targets" in upd:
        ts = upd["targets"]
        if isinstance(ts, list):
            keep = [t for t in ts if t in TARGETS]
            if keep:
                good["targets"] = keep
            else:
                rejected.append("targets")
        else:
            rejected.append("targets")
    return good, rejected


def sanitize_settings(raw):
    """把一份完整配置校验成合法的（不合法的字段退回默认值）。读盘时用。"""
    s = dict(DEFAULT_SETTINGS)
    good, _ = clean_update(raw)
    s.update(good)
    return s


def load_settings():
    if not os.path.isfile(SETTINGS_F):
        # 第一次跑就把默认配置落盘，方便用户直接拿记事本改
        s = dict(DEFAULT_SETTINGS)
        try:
            with open(SETTINGS_F, "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return s
    try:
        with open(SETTINGS_F, "r", encoding="utf-8") as f:
            got = json.load(f)
    except Exception:
        got = {}
    # ★ 校验在读的时候也要做一遍：文件可能被人手改坏了
    return sanitize_settings(got)


def save_settings(upd):
    """只把合法字段并进配置。返回 (ok, 错误, 被拒字段名列表)。"""
    good, rejected = clean_update(upd)
    s = load_settings()
    s.update(good)
    s["version"] = VERSION
    try:
        with open(SETTINGS_F, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=2)
        return True, "", rejected
    except Exception as e:
        return False, str(e), rejected


# ---------------------------------------------------------------- 终端输出

_COLOR = {"B": "", "G": "", "R": "", "Y": "", "D": "", "N": ""}


def _init_console():
    # 输出重定向时，Windows 会按本地编码（GBK）编码，✔ ▶ 这类符号不在 GBK 里会直接抛
    # UnicodeEncodeError 把程序打断。errors='replace' 只是把不支持的字符换成 ?，
    # 比整个崩掉强。控制台里跑时 .bat 已经 chcp 65001，中文正常。
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(errors="replace")
        except Exception:
            pass


def _init_color():
    if not IS_WINDOWS:
        if sys.stdout.isatty():
            _COLOR.update(B="\033[1m", G="\033[32m", R="\033[31m", Y="\033[33m", D="\033[2m", N="\033[0m")
        return
    # Windows 10+ 控制台要显式打开 VT 转义
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, mode.value | 0x0004)
            _COLOR.update(B="\033[1m", G="\033[32m", R="\033[31m", Y="\033[33m", D="\033[2m", N="\033[0m")
    except Exception:
        pass


def say(t):
    print("\n%s▶ %s%s" % (_COLOR["B"], t, _COLOR["N"]))


def ok(t):
    print("   %s✔%s %s" % (_COLOR["G"], _COLOR["N"], t))


def no(t):
    print("   %s✘%s %s" % (_COLOR["R"], _COLOR["N"], t))


def warn(t):
    print("   %s!%s %s" % (_COLOR["Y"], _COLOR["N"], t))


def hint(t):
    print("     %s%s%s" % (_COLOR["D"], t, _COLOR["N"]))


# ---------------------------------------------------------------- 注册表层
#
#  两种后端：
#    WinReg  —— 真 Windows，走 winreg
#    FakeReg —— 非 Windows（本机演练/自动化测试），落到一个 JSON 文件里
#  两者的方法签名完全一致，上层代码不区分。

class WinReg(object):
    def __init__(self, scope):
        import winreg
        self.winreg = winreg
        self.root = winreg.HKEY_CURRENT_USER if scope == "User" else winreg.HKEY_LOCAL_MACHINE
        self.scope = scope

    def _open(self, sub, write=False):
        w = self.winreg
        try:
            if write:
                return w.CreateKeyEx(self.root, sub, 0, w.KEY_ALL_ACCESS)
            return w.OpenKey(self.root, sub, 0, w.KEY_READ)
        except OSError:
            return None

    def _open_rw(self, sub):
        """只打开已存在的键来改（**不创建**）。

        ★ 为什么 delete 不能用 CreateKeyEx：那会在"本来没有这个键"的机器上
          凭空建出一个空的 Policies 键，于是"恢复原始"就不再是原样了。
        """
        w = self.winreg
        try:
            return w.OpenKey(self.root, sub, 0, w.KEY_SET_VALUE)
        except OSError:
            return None

    def get(self, sub, name):
        """返回 (存在?, 值)。键不存在或值不存在都返回 (False, None)。"""
        w = self.winreg
        h = self._open(sub, write=False)
        if h is None:
            return (False, None)
        try:
            v, _t = w.QueryValueEx(h, name)
            return (True, v)
        except OSError:
            return (False, None)
        finally:
            try:
                w.CloseKey(h)
            except Exception:
                pass

    def set(self, sub, name, value):
        w = self.winreg
        h = self._open(sub, write=True)
        if h is None:
            raise RuntimeError("打不开注册表键：%s\\%s" % (self.scope, sub))
        try:
            w.SetValueEx(h, name, 0, w.REG_SZ, str(value))
        finally:
            try:
                w.CloseKey(h)
            except Exception:
                pass

    def delete(self, sub, name):
        w = self.winreg
        h = self._open_rw(sub)
        if h is None:
            return False
        try:
            w.DeleteValue(h, name)
            return True
        except OSError:
            return False
        finally:
            try:
                w.CloseKey(h)
            except Exception:
                pass

    def key_exists(self, sub):
        return self._open(sub, write=False) is not None

    def key_is_empty(self, sub):
        """键里既没有值也没有子键（键不存在也算空）。"""
        w = self.winreg
        h = self._open(sub, write=False)
        if h is None:
            return True
        try:
            nsub, nval, _t = w.QueryInfoKey(h)
            return (nsub == 0 and nval == 0)
        except Exception:
            return False
        finally:
            try:
                w.CloseKey(h)
            except Exception:
                pass

    def delete_key(self, sub):
        """删键。只在确认键是空的时候才允许删 —— 别把用户别的策略值一起带走。"""
        w = self.winreg
        if not self.key_is_empty(sub):
            return False
        try:
            w.DeleteKey(self.root, sub)
            return True
        except OSError:
            return False


class FakeReg(object):
    """把注册表塞进一个 JSON 文件，用于在非 Windows 上跑通全流程。"""

    def __init__(self, scope):
        self.scope = scope
        self.path = FAKEREG_F
        self._lock = threading.Lock()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _store(self, d):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _keypath(self, sub):
        return "%s\\%s" % (self.scope, sub)

    def get(self, sub, name):
        with self._lock:
            d = self._load()
        k = d.get(self._keypath(sub)) or {}
        if name in k:
            return (True, k[name])
        return (False, None)

    def set(self, sub, name, value):
        with self._lock:
            d = self._load()
            kp = self._keypath(sub)
            k = d.get(kp) or {}
            k[name] = str(value)
            d[kp] = k
            self._store(d)

    def delete(self, sub, name):
        with self._lock:
            d = self._load()
            kp = self._keypath(sub)
            k = d.get(kp) or {}
            if name in k:
                del k[name]
                d[kp] = k
                self._store(d)
                return True
            return False

    def key_exists(self, sub):
        with self._lock:
            d = self._load()
        return self._keypath(sub) in d

    def key_is_empty(self, sub):
        with self._lock:
            d = self._load()
        k = d.get(self._keypath(sub))
        return (k is None) or (len(k) == 0)

    def delete_key(self, sub):
        """删键。只在键确实是空的时候删，别的值一个都不能带走。"""
        with self._lock:
            d = self._load()
        kp = self._keypath(sub)
        if kp not in d:
            return False
        if d[kp]:
            return False
        del d[kp]
        with self._lock:
            self._store(d)
        return True


def reg_for(scope):
    if IS_WINDOWS and not os.environ.get("WB_FORCE_FAKEREG"):
        return WinReg(scope)
    return FakeReg(scope)


def other_scope(scope):
    return "Machine" if scope == "User" else "User"


# ---------------------------------------------------------------- 策略读写

def policy_names(pmode, s):
    """按模式给出要写的键值对 + 要清掉的键名。"""
    if pmode == "pac_script":
        return ({"ProxyMode": "pac_script", "ProxyPacUrl": s["pac_url"]}, ["ProxyServer"])
    if pmode == "fixed_servers":
        return ({"ProxyMode": "fixed_servers", "ProxyServer": s["fixed_proxy"],
                 "ProxyBypassList": BYPASS_LIST}, ["ProxyPacUrl"])
    return ({"ProxyMode": "direct"}, ["ProxyPacUrl", "ProxyServer"])


def read_mode(scope=None):
    """读当前生效模式：从第一个能被读到的目标键里取 ProxyMode。"""
    s = load_settings()
    scope = scope or s["scope"]
    r = reg_for(scope)
    for key in s["targets"]:
        t = TARGETS.get(key)
        if not t:
            continue
        exists, v = r.get(t["sub"], "ProxyMode")
        if exists and v:
            return str(v)
    return "缺失"


def read_doh(scope=None):
    s = load_settings()
    scope = scope or s["scope"]
    r = reg_for(scope)
    for key in s["targets"]:
        t = TARGETS.get(key)
        if not t:
            continue
        exists, v = r.get(t["sub"], "DnsOverHttpsMode")
        if exists and v:
            return str(v)
    return "未设置"


def target_states():
    """每个浏览器当前的 ProxyMode，供界面展示。"""
    s = load_settings()
    r = reg_for(s["scope"])
    out = []
    for key in s["targets"]:
        t = TARGETS.get(key)
        if not t:
            continue
        exists, v = r.get(t["sub"], "ProxyMode")
        out.append({
            "key": key,
            "label": t["label"],
            "path": "%s\\%s" % (("HKCU" if s["scope"] == "User" else "HKLM"), t["sub"]),
            "mode": str(v) if (exists and v) else "未设置",
        })
    return out


def hklm_override():
    """机器级（HKLM）里是否也有 ProxyMode —— 有的话它会盖掉用户级设置。"""
    try:
        r = reg_for("Machine")
    except Exception:
        return False
    s = load_settings()
    for key in s["targets"]:
        t = TARGETS.get(key)
        if not t:
            continue
        exists, v = r.get(t["sub"], "ProxyMode")
        if exists and v:
            return True
    return False


def apply_mode(pmode, scope=None):
    """写策略。返回 (ok, 说明, 明细行[])。"""
    s = load_settings()
    scope = scope or s["scope"]
    r = reg_for(scope)
    vals, dels = policy_names(pmode, s)
    lines = []
    if s.get("doh_off"):
        vals = dict(vals)
        vals["DnsOverHttpsMode"] = "off"
        lines.append("顺带把浏览器自带 DoH 关掉（DnsOverHttpsMode=off）")
    for key in s["targets"]:
        t = TARGETS.get(key)
        if not t:
            continue
        try:
            for n, v in vals.items():
                r.set(t["sub"], n, v)
            for n in dels:
                r.delete(t["sub"], n)
            lines.append("%-16s → %s" % (t["label"], ", ".join("%s=%s" % (k, v) for k, v in vals.items())))
        except Exception as e:
            return (False, "写 %s 失败：%s" % (t["label"], e), lines)
    return (True, "", lines)


def snapshot():
    """把当前注册表里相关键值抓成一份快照（dict）。

    ★ 除了每个「值」存不存在，还要记下每个「键」存不存在 ——
      否则恢复时只能把值删掉，留下一个空的 Policies 键，
      那就不叫"回到原样"了（实测踩过）。
    """
    s = load_settings()
    r = reg_for(s["scope"])
    entries = []
    keys = []
    for key in s["targets"]:
        t = TARGETS.get(key)
        if not t:
            continue
        keys.append({"target": key, "sub": t["sub"], "exists": bool(r.key_exists(t["sub"]))})
        for n in ["ProxyMode", "ProxyPacUrl", "ProxyServer", "ProxyBypassList", "DnsOverHttpsMode"]:
            exists, v = r.get(t["sub"], n)
            entries.append({"target": key, "sub": t["sub"], "name": n,
                            "exists": bool(exists), "value": v})
    return {"ts": time.strftime("%Y%m%d-%H%M%S"), "scope": s["scope"],
            "entries": entries, "keys": keys}


def restore_snapshot(snap):
    r = reg_for(snap.get("scope") or load_settings()["scope"])
    done, fail, dropped = 0, 0, 0
    for e in snap.get("entries") or []:
        try:
            if e.get("exists"):
                r.set(e["sub"], e["name"], e["value"])
            else:
                r.delete(e["sub"], e["name"])
            done += 1
        except Exception:
            fail += 1
    # 处理"本来就没有这个键"的情况：值都清掉之后，键若变空就把它删掉
    for k in snap.get("keys") or []:
        if k.get("exists"):
            continue
        try:
            if r.key_exists(k["sub"]) and r.key_is_empty(k["sub"]) and r.delete_key(k["sub"]):
                dropped += 1
        except Exception:
            pass
    return done, fail, dropped


# ---------------------------------------------------------------- 备份

def backup_once():
    """固定位置只写一次留底，再另存一份时间戳快照。"""
    try:
        os.makedirs(BKROOT, exist_ok=True)
    except Exception as e:
        no("建不了备份目录：%s（%s）" % (BKROOT, e))
        return False
    made = []
    orig = os.path.join(BKROOT, "original.json")
    if not os.path.isfile(orig):
        snap = snapshot()
        snap["note"] = "第一次改动之前的原始状态（最可靠的恢复源）"
        try:
            with open(orig, "w", encoding="utf-8") as f:
                json.dump(snap, f, ensure_ascii=False, indent=2)
            made.append("已留底原始状态 → %s" % orig)
        except Exception as e:
            no("留底失败：%s" % e)
            return False
    snap = snapshot()
    ts = snap["ts"]
    d = os.path.join(BKROOT, ts)
    try:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "state.json"), "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=2)
        with open(os.path.join(d, "mode.txt"), "w", encoding="utf-8") as f:
            f.write(read_mode() + "\n")
        made.append("本次快照 → %s" % d)
    except Exception as e:
        no("存快照失败：%s" % e)
        return False
    for m in made:
        ok(m)
    return True


def list_backups():
    items = []
    has_orig = False
    try:
        if os.path.isdir(BKROOT):
            orig = os.path.join(BKROOT, "original.json")
            has_orig = os.path.isfile(orig)
            for name in sorted(os.listdir(BKROOT), reverse=True):
                d = os.path.join(BKROOT, name)
                if not os.path.isdir(d):
                    continue
                mode, tm = "—", "—"
                try:
                    with open(os.path.join(d, "mode.txt"), "r", encoding="utf-8") as f:
                        mode = f.read().strip() or "—"
                except Exception:
                    pass
                try:
                    st = os.path.getmtime(d)
                    tm = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st))
                except Exception:
                    pass
                items.append({"name": name, "mode": mode, "time": tm})
    except Exception:
        pass
    return {"dir": BKROOT, "items": items, "has_original": has_orig}


def restore_from_backup(target):
    """核心：从备份文件恢复注册表。返回 (ok, 错误, 明细行[])。"""
    if target == "original":
        p = os.path.join(BKROOT, "original.json")
    else:
        p = os.path.join(BKROOT, target, "state.json")
    if not os.path.isfile(p):
        return (False, "找不到备份：%s" % p, [])
    try:
        with open(p, "r", encoding="utf-8") as f:
            snap = json.load(f)
    except Exception as e:
        return (False, "备份文件读不了：%s" % e, [])
    done, fail, dropped = restore_snapshot(snap)
    lines = ["已用备份 %s 覆盖注册表（%d 项写入，%d 项失败）" % (target, done, fail)]
    if dropped:
        lines.append("顺带删掉了 %d 个「本来就空着、原本也不存在」的策略键（回到原样）" % dropped)
    lines.append("现在 ProxyMode = %s" % read_mode())
    return (True, "", lines)


# ---------------------------------------------------------------- PAC 探测

def pac_code(url=None, timeout=4):
    s = load_settings()
    url = url or s["pac_url"]
    if not url:
        return "无地址"
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, headers={"User-Agent": APP})
        with op.open(req, timeout=timeout) as r:
            return str(getattr(r, "status", None) or r.getcode() or "?")
    except urllib.error.HTTPError as e:
        return str(e.code)
    except Exception:
        return "000"


# ---------------------------------------------------------------- 状态

def policy_target_desc():
    s = load_settings()
    ent = "用户级（HKCU，免管理员）" if s["scope"] == "User" else "机器级（HKLM，需管理员）"
    first = TARGETS.get(s["targets"][0]) if s["targets"] else None
    path = ("HKCU" if s["scope"] == "User" else "HKLM") + "\\" + (first["sub"] if first else "Software\\Policies\\...")
    return ent, path


def perm_state():
    s = load_settings()
    if s["scope"] == "User":
        return {"needed": False, "label": "免管理员（写用户级注册表）",
                "reason": "点按钮直接生效，不会弹 UAC 授权框"}
    return {"needed": True, "label": "需要管理员（写机器级注册表）",
            "reason": "当前作用域是 Machine，会弹 UAC 授权框"}


def detail_status():
    s = load_settings()
    m = read_mode()
    L = []
    ent, path = policy_target_desc()
    L.append("▶ 0/4 环境")
    L.append("   ✔ Python %s（%s）" % (sys.version.split()[0], "Windows" if IS_WINDOWS else "非 Windows 演练模式"))
    L.append("   ✔ 数据目录：%s" % DATA)
    L.append("   ✔ 策略作用域：%s" % ent)
    L.append("   　 注册表位置：%s" % path)

    L.append("")
    L.append("▶ 1/4 浏览器现在走哪条路（★这段才是浏览器的真实取决）")
    if m == "pac_script":
        L.append("   ✔ 【走 PAC 分流】：国内直连、清单内墙外域名走隧道")
        L.append("     PAC 地址：%s" % s["pac_url"])
        code = pac_code()
        if code == "200":
            L.append("   ✔ PAC 服务有响应（%s）" % code)
        else:
            L.append("   ✘ PAC 服务没响应（%s）—— 墙外站点会退回直连从而打不开" % code)
            L.append("     PAC 由谁提供要看你自己那套（本工具只负责把浏览器指过去）")
    elif m == "fixed_servers":
        L.append("   ✔ 【走固定代理】：所有站点都走 %s" % s["fixed_proxy"])
    elif m == "direct":
        L.append("   ! 【纯直连】：墙外站点（Google / YouTube / GitHub）将打不开")
        L.append("     恢复：python wb-proxy-win.py on")
    else:
        L.append("   ! 注册表里没有策略 —— 浏览器会回到它自己的「代理设置」")

    L.append("")
    L.append("▶ 2/4 每个浏览器分别读到什么")
    for t in target_states():
        flag = "✔" if t["mode"] not in ("未设置",) else "　"
        L.append("   %s %-16s %s" % (flag, t["label"], t["mode"]))
    doh = read_doh()
    if doh == "off":
        L.append("   ✔ 浏览器自带 DoH 已关（DnsOverHttpsMode=off）")
    else:
        L.append("   　浏览器自带 DoH：%s（开着可能绕过分流 DNS）" % doh)

    if hklm_override():
        L.append("")
        L.append("   ✘ 注意：机器级（HKLM）里也有 ProxyMode —— 它会盖掉这里写的用户级设置，")
        L.append("     要改得用管理员权限（界面里勾「写机器级策略」）。")

    L.append("")
    L.append("▶ 3/4 生效方式（★必须做，否则浏览器还在用旧策略）")
    L.append("   1) 把所有 Chrome / Edge 窗口关掉")
    L.append("   2) Windows 特有坑：Chrome 默认「关闭窗口后继续运行后台应用」——")
    L.append("      光关窗口不算退出，去任务管理器确认 chrome.exe / msedge.exe 一个不剩，")
    L.append("      或在 Chrome 设置 → 系统 → 关掉「继续运行后台应用」")
    L.append("   3) 再打开浏览器，地址栏输入 chrome://policy（Edge 是 edge://policy）核对")

    L.append("")
    L.append("▶ 4/4 备份")
    b = list_backups()
    if b["items"] or b["has_original"]:
        L.append("   ✔ 备份目录：%s（%d 份快照%s）" % (b["dir"], len(b["items"]),
                                                    "，含原始留底" if b["has_original"] else ""))
    else:
        L.append("   　还没有备份（第一次执行 on/off 时会自动留一份原始状态）")
    return "\n".join(L)


def state():
    s = load_settings()
    b = list_backups()
    ent, path = policy_target_desc()
    m = read_mode()
    code = pac_code() if m == "pac_script" else "—"
    return {
        "version": VERSION,
        "platform": "windows" if IS_WINDOWS else "non-windows(dry-run)",
        "mode": m,
        "scope": s["scope"],
        "reg_desc": path,
        "reg_scope_label": ent,
        "hklm_override": hklm_override(),
        "pac_url": s["pac_url"],
        "pac_code": code,
        "fixed_proxy": s["fixed_proxy"],
        "doh_off": bool(s.get("doh_off")),
        "doh_state": read_doh(),
        "targets": target_states(),
        "settings": {"pmode": s["pmode"], "pac_url": s["pac_url"],
                     "fixed_proxy": s["fixed_proxy"], "scope": s["scope"],
                     "doh_off": bool(s.get("doh_off"))},
        "backups": b,
        "perm": perm_state(),
        "script": SELF,
        "data_dir": DATA,
    }


# ---------------------------------------------------------------- 动作

def do_on():
    s = load_settings()
    say("1/4 备份")
    if not backup_once():
        return 1
    pmode = s.get("pmode") or "pac_script"
    say("2/4 写入「%s」策略" % ("PAC 分流" if pmode == "pac_script" else "固定代理"))
    good, msg, lines = apply_mode(pmode)
    if not good:
        no(msg)
        hint("如果是 Machine 作用域，请用【管理员身份】重开终端再试")
        return 1
    for l in lines:
        ok(l)
    say("3/4 回读校验 + 服务检查")
    now = read_mode()
    want = "pac_script" if pmode == "pac_script" else "fixed_servers"
    if now == want:
        ok("回读确认：ProxyMode = %s" % now)
    else:
        no("回读是 %s，写入没生效" % now)
        return 1
    if pmode == "pac_script":
        code = pac_code()
        if code == "200":
            ok("PAC 服务正常（%s）" % code)
        else:
            warn("PAC 服务没响应（%s）—— 浏览器会退回直连，墙外站点打不开" % code)
    else:
        ok("固定代理：%s" % s["fixed_proxy"])
    say("4/4 生效方式")
    warn("请把所有 Chrome / Edge 窗口【完全退出】再重新打开")
    hint("Windows 特有坑：Chrome 默认关窗口后仍在后台跑，去任务管理器确认没剩 chrome.exe")
    hint("核对：地址栏输入 chrome://policy（Edge 用 edge://policy）")
    if hklm_override():
        warn("机器级 HKLM 里也有策略，会盖掉本次写入 —— 需要管理员权限改那边")
    print("")
    return 0


def do_off():
    say("1/4 备份")
    if not backup_once():
        return 1
    say("2/4 写入「纯直连」策略")
    good, msg, lines = apply_mode("direct")
    if not good:
        no(msg)
        return 1
    for l in lines:
        ok(l)
    say("3/4 回读校验")
    now = read_mode()
    if now == "direct":
        ok("回读确认：ProxyMode = direct")
    else:
        no("回读是 %s，写入没生效" % now)
        return 1
    say("4/4 生效方式")
    warn("请把所有浏览器窗口【完全退出】再重新打开")
    hint("此时预期：国内站点正常；Google / YouTube / GitHub 打不开（这就是「直连」）")
    hint("恢复分流：python wb-proxy-win.py on")
    print("")
    return 0


def do_status():
    print(detail_status())
    print("")
    return 0


def do_list():
    b = list_backups()
    say("备份列表（%s）" % b["dir"])
    if b["has_original"]:
        ok("original.json = 第一次改动前的原始状态（推荐恢复源）")
    if b["items"]:
        for it in b["items"]:
            print("     %s   当时模式=%s   %s" % (it["name"], it["mode"], it["time"]))
    else:
        hint("（还没有时间戳快照）")
    print("")
    return 0


def do_restore(target):
    say("恢复备份")
    if target == "original":
        hint("用原始留底恢复 ≈ 回到第一次改动之前的状态")
    good, msg, lines = restore_from_backup(target)
    if not good:
        no(msg)
        hint("先跑 python wb-proxy-win.py list 看有哪些")
        return 1
    for l in lines:
        ok(l)
    warn("记得完全退出浏览器再重开")
    print("")
    return 0


def do_selfcheck():
    say("环境自检")
    ok("Python %s" % sys.version.split()[0])
    ok("脚本位置：%s" % SELF)
    if IS_WINDOWS and not os.environ.get("WB_FORCE_FAKEREG"):
        ok("注册表后端：真注册表（winreg）")
    else:
        warn("注册表后端：演练模式（结果写进 %s，不会碰真注册表）" % FAKEREG_F)
        hint("这是给非 Windows 或自动化测试用的；在 Windows 上正常跑不会走这条路")
    w = "可写" if os.access(DATA, os.W_OK) else "不可写"
    print("   %s数据目录：%s（%s）%s" % (_COLOR["G"] if w == "可写" else _COLOR["R"], DATA, w, _COLOR["N"]))
    try:
        os.makedirs(BKROOT, exist_ok=True)
        bw = "可写" if os.access(BKROOT, os.W_OK) else "不可写"
    except Exception:
        bw = "建不了"
    print("     备份目录：%s（%s）" % (BKROOT, bw))

    say("注册表读写实测（真写一次再删掉）")
    good = True
    try:
        r = reg_for(load_settings()["scope"])
        t = TARGETS[load_settings()["targets"][0]]
        marker = "wb-probe-%d" % int(time.time())
        r.set(t["sub"], "WbProxyProbe", marker)
        ex, v = r.get(t["sub"], "WbProxyProbe")
        r.delete(t["sub"], "WbProxyProbe")
        if ex and str(v) == marker:
            ok("写入 / 回读 / 删除 三步都通过（探测键已清理）")
        else:
            no("回读不符：拿到 %r" % (v,))
            good = False
    except Exception as e:
        no("注册表不可写：%s" % e)
        if load_settings()["scope"] == "Machine":
            hint("Machine 作用域必须用【管理员身份】运行")
        good = False

    say("浏览器与工具")
    t = TARGETS[load_settings()["targets"][0]]
    print("     当前策略：%s" % read_mode())
    print("     PAC %s → %s" % (load_settings()["pac_url"], pac_code()))
    if IS_WINDOWS:
        found = []
        for p in [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                  r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]:
            if os.path.isfile(p):
                found.append(p)
        if found:
            for f in found:
                ok("找到 %s" % f)
        else:
            warn("常见路径下没找到 Chrome / Edge（装在别处也不影响，策略照样生效）")
    print("")
    print("   自检结论：%s" % ("全部通过 ✔" if good else "有问题 ✘，看上面红字"))
    print("")
    return 0 if good else 1


# ---------------------------------------------------------------- 页面

HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>浏览器代理开关 · Windows</title>
<style>
*{box-sizing:border-box}
:root{--bg:#f4f5f7;--card:#fff;--fg:#1f2329;--sub:#697386;--line:#e4e7eb;
--accent:#2563eb;--accentfg:#fff;--ok:#0f7b52;--warn:#b45309;--err:#c0392b;
--chip:#eef1f6;--chipfg:#465063;--code:#f7f8fa}
@media (prefers-color-scheme:dark){:root{--bg:#15171c;--card:#1e2128;--fg:#e9ebee;
--sub:#9aa2ad;--line:#2e323b;--accent:#5b8cff;--accentfg:#0b1220;--ok:#4ade80;
--warn:#fbbf24;--err:#f87171;--chip:#262a33;--chipfg:#b9c0cb;--code:#191b21}}
html,body{margin:0;padding:0}
body{background:var(--bg);color:var(--fg);padding:22px 14px 44px;
font:14px/1.62 -apple-system,"Noto Sans CJK SC","Source Han Sans SC","Microsoft YaHei",system-ui,sans-serif;
-webkit-font-smoothing:antialiased}
.wrap{max-width:880px;margin:0 auto}
h1{font-size:21px;margin:0 0 4px}
.sub{color:var(--sub);font-size:13px;margin-bottom:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:16px 18px;margin-bottom:14px}
h2{font-size:14px;margin:0 0 12px;color:var(--sub);font-weight:600;letter-spacing:.02em}
.hero{display:flex;gap:22px;align-items:center;flex-wrap:wrap}
.hero-left{flex:1 1 260px;min-width:220px}
.hero-label{font-size:12px;color:var(--sub);margin-bottom:2px}
.hero-value{font-size:26px;font-weight:700;line-height:1.25}
.hero-value.ok{color:var(--ok)}.hero-value.warn{color:var(--warn)}
.hero-value.muted{color:var(--sub)}
.hero-hint{color:var(--sub);font-size:12.5px;margin-top:6px}
.hero-right{flex:1 1 300px;min-width:260px;display:flex;flex-direction:column;gap:7px}
.kv{display:flex;gap:10px;font-size:12.5px;align-items:baseline}
.kv>span{color:var(--sub);flex:0 0 74px}
.kv>b{font-weight:500;overflow-wrap:anywhere}
.kv-ok{color:var(--ok)}.kv-warn{color:var(--warn)}.kv-bad{color:var(--err)}
.mono{font-family:ui-monospace,"Noto Sans Mono CJK SC",Menlo,Consolas,monospace;font-size:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(196px,1fr));gap:10px}
.btn{display:flex;flex-direction:column;align-items:flex-start;gap:2px;cursor:pointer;
border:1px solid var(--line);border-radius:10px;padding:11px 13px;background:var(--card);
color:var(--fg);font:inherit;text-align:left;transition:.12s}
.btn:hover{border-color:var(--accent);transform:translateY(-1px)}
.btn:disabled{opacity:.5;cursor:progress;transform:none}
.btn b{font-size:14px;font-weight:600}
.btn small{color:var(--sub);font-size:12px;line-height:1.4}
.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--accentfg)}
.btn.primary small{color:var(--accentfg);opacity:.82}
.btn.danger b{color:var(--err)}
.banner{display:flex;gap:10px;align-items:flex-start;border-radius:10px;padding:11px 13px;
font-size:12.5px;background:var(--chip);color:var(--chipfg);margin-bottom:14px;line-height:1.55}
.banner b{color:inherit}
pre{background:var(--code);border:1px solid var(--line);border-radius:8px;padding:12px;
overflow:auto;font-size:12px;line-height:1.5;max-height:380px;margin:0;
font-family:ui-monospace,"Noto Sans Mono CJK SC",Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-all}
.tag{display:inline-block;font-size:11px;padding:1px 7px;border-radius:20px;background:var(--chip);
color:var(--chipfg);margin-left:6px;vertical-align:middle}
.tag.ok{color:var(--ok)}.tag.bad{color:var(--err)}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:middle}
th{color:var(--sub);font-weight:500;font-size:12px}
tr:last-child td{border-bottom:0}
td.act{text-align:right;white-space:nowrap}
.btn.mini{flex-direction:row;align-items:center;padding:4px 10px;border-radius:7px;font-size:12px;display:inline-flex}
.empty{color:var(--sub);font-size:12.5px;padding:6px 0}
.foot{color:var(--sub);font-size:12px;text-align:center;margin-top:20px;line-height:1.8}
.foot a{color:var(--accent);cursor:pointer;text-decoration:none}
.hidden{display:none}
.spin{display:inline-block;width:11px;height:11px;border:2px solid currentColor;
border-right-color:transparent;border-radius:50%;animation:sp .7s linear infinite;
vertical-align:-1px;margin-right:6px}
@keyframes sp{to{transform:rotate(360deg)}}
.opt{display:flex;gap:9px;align-items:center;flex-wrap:wrap;margin-bottom:9px;font-size:13px}
.opt>label{display:flex;gap:6px;align-items:center;flex:0 0 108px;cursor:pointer}
.inp{flex:1 1 260px;min-width:200px;font:inherit;font-size:12.5px;padding:6px 9px;
border:1px solid var(--line);border-radius:8px;background:var(--code);color:var(--fg)}
.inp:focus{outline:none;border-color:var(--accent)}
.opt .note{color:var(--sub);font-size:12px}
.cfgrow{display:flex;gap:10px;align-items:center;margin-top:12px;flex-wrap:wrap}
</style>
</head>
<body>
<div class="wrap">
  <h1>浏览器代理开关 <span class="tag">Windows</span></h1>
  <div class="sub">用注册表策略强制这台机器上的 Chrome / Edge 走「PAC 分流」还是「纯直连」。
  策略优先级高于浏览器设置界面里的代理设置，用户改不动。默认写用户级，<b>不需要管理员权限</b>。</div>

  <div class="banner">
    <span>&#9432;</span>
    <span><b>改完必须把所有浏览器窗口完全退出再重开</b> —— 策略只在启动时读一次。
    Windows 上还有个特别坑：Chrome 默认「关窗口后继续运行后台应用」，要去任务管理器确认
    chrome.exe 一个不剩；改完可在地址栏输 <span class="mono">chrome://policy</span> 亲眼核对。</span>
  </div>

  <div class="card hero">
    <div class="hero-left">
      <div class="hero-label">浏览器当前状态</div>
      <div class="hero-value muted" id="modeText">读取中…</div>
      <div class="hero-hint" id="modeHint">正在读取注册表策略…</div>
    </div>
    <div class="hero-right">
      <div class="kv"><span>PAC 服务</span><b id="pacState">—</b></div>
      <div class="kv"><span>注册表</span><b class="mono" id="regPath">—</b></div>
      <div class="kv"><span>操作权限</span><b id="permState">—</b></div>
    </div>
  </div>

  <div class="card">
    <h2>操作</h2>
    <div class="grid">
      <button class="btn primary" id="bOn" onclick="act('on')">
        <b>启动代理</b><small>按下面选好的方式写策略（PAC 分流 / 固定代理）</small></button>
      <button class="btn danger" id="bOff" onclick="act('off')">
        <b>关闭代理</b><small>浏览器纯直连：墙外站点将打不开</small></button>
      <button class="btn" id="bSt" onclick="refresh(true)">
        <b>查看状态</b><small>重新读一次注册表策略与 PAC 服务</small></button>
      <button class="btn" id="bBk" onclick="toggleBackups()">
        <b>查看备份</b><small>列出历史策略快照，可逐个恢复</small></button>
    </div>
  </div>

  <div class="card" id="cfgCard">
    <h2>代理方式</h2>
    <div class="opt">
      <label><input type="radio" name="pmode" value="pac_script" onchange="cfgTouched()"> PAC 分流</label>
      <input class="inp mono" id="pacUrl" placeholder="PAC 地址，例如 http://127.0.0.1:8089/proxy.pac" oninput="cfgTouched()">
    </div>
    <div class="opt">
      <label><input type="radio" name="pmode" value="fixed_servers" onchange="cfgTouched()"> 固定代理</label>
      <input class="inp mono" id="fixedProxy" placeholder="例如 socks5://127.0.0.1:40000" oninput="cfgTouched()">
    </div>
    <div class="opt">
      <label style="cursor:default;color:var(--sub)">其它</label>
      <label style="flex:0 0 auto"><input type="checkbox" id="dohOff" onchange="cfgTouched()">
        顺带关掉浏览器自带 DoH（DnsOverHttpsMode=off）</label>
    </div>
    <div class="opt">
      <label style="cursor:default;color:var(--sub)">作用域</label>
      <label style="flex:0 0 auto"><input type="checkbox" id="scopeMachine" onchange="cfgTouched()">
        写机器级策略（HKLM，需要管理员；会盖过用户级）</label>
    </div>
    <div class="cfgrow">
      <button class="btn mini primary" id="bSave" onclick="saveCfg()">保存设置</button>
      <span class="empty" id="cfgMsg">PAC 由你的分流服务提供，本工具只负责把浏览器指过去。</span>
    </div>
  </div>

  <div class="card hidden" id="outCard">
    <h2><span id="outTitle">执行结果</span><span class="tag" id="outTag"></span></h2>
    <pre id="out"></pre>
  </div>

  <div class="card hidden" id="bkCard">
    <h2>备份<span class="tag" id="bkCount">0</span></h2>
    <div id="bkBody"></div>
  </div>

  <div class="foot">
    只监听本机 127.0.0.1，不对外开放 &nbsp;·&nbsp; <span id="verLine"></span><br>
    <a onclick="quitApp()">停止这个界面服务</a>
  </div>
</div>

<script>
var S=null, backupsOpen=false, busyFlag=false, cfgDirty=false;
function q(id){return document.getElementById(id);}

function jget(u){
  return fetch(u,{cache:'no-store'}).then(function(r){
    if(!r.ok) throw new Error('HTTP '+r.status); return r.json(); });
}
function jpost(u,b){
  return fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(b||{})}).then(function(r){
    if(!r.ok) throw new Error('HTTP '+r.status); return r.json(); });
}

function modeLabel(m){
  if(m==='pac_script') return '走 PAC 分流';
  if(m==='fixed_servers') return '走固定代理';
  if(m==='direct') return '纯直连';
  if(m==='缺失') return '策略未设置';
  return '未知：'+m;
}
function modeCls(m){
  if(m==='pac_script'||m==='fixed_servers') return 'ok';
  if(m==='direct') return 'warn';
  return 'muted';
}

function busy(on){
  busyFlag=on;
  ['bOn','bOff','bSt','bBk','bSave'].forEach(function(i){ if(q(i)) q(i).disabled=on; });
}

function refresh(showOut){
  // ★ 只在【首次】加载时显示"读取中…"。刷新时不要把已经拿到的结论清掉。
  if(!S){
    q('modeText').textContent='读取中…';
    q('modeText').className='hero-value muted';
  }
  return jget('/api/state').then(function(s){
    S=s; render(s);
    if(showOut && s.detail) showResult('查看状态', s.detail, true);
  }).catch(function(e){
    q('modeText').textContent='读取失败：'+e.message;
    q('modeText').className='hero-value muted';
  });
}

function render(s){
  var m=s.mode;
  q('modeText').textContent=modeLabel(m);
  q('modeText').className='hero-value '+modeCls(m);
  q('modeHint').textContent =
      m==='pac_script'   ? '国内站点直连，清单内的墙外站点（Google / YouTube / GitHub 等）经隧道。'
    : m==='fixed_servers'? ('所有站点都经 '+s.fixed_proxy+'。')
    : m==='direct'       ? '所有站点都直连 —— 墙外站点打不开。想恢复请点「启动代理」。'
    : m==='缺失'         ? '注册表里没有策略，浏览器会回到它自己的「代理设置」。'
    : '无法判定。';

  var pc=s.pac_code;
  if(s.mode==='pac_script'){
    q('pacState').textContent = pc==='200' ? '正常（200）' : ('无响应（'+pc+'）');
    q('pacState').className = pc==='200' ? 'kv-ok' : 'kv-bad';
  } else {
    q('pacState').textContent = '当前模式用不到';
    q('pacState').className = 'kv-warn';
  }

  q('regPath').textContent = s.reg_desc;
  var p=s.perm||{};
  q('permState').textContent = p.label || '—';
  q('permState').className = p.needed ? 'kv-warn' : 'kv-ok';

  q('verLine').textContent = '版本 ' + s.version + ' · ' + s.platform + ' · 数据目录 ' + s.data_dir;
  syncCfg(s.settings||{});
  renderBackups(s.backups);
}

function syncCfg(c){
  if(cfgDirty) return;   // 用户正在改，别被刷新覆盖掉
  var rs=document.getElementsByName('pmode');
  for(var i=0;i<rs.length;i++) rs[i].checked = (rs[i].value===c.pmode);
  if(c.pac_url) q('pacUrl').value=c.pac_url;
  if(c.fixed_proxy) q('fixedProxy').value=c.fixed_proxy;
  q('dohOff').checked = !!c.doh_off;
  q('scopeMachine').checked = (c.scope==='Machine');
}
function cfgTouched(){ cfgDirty=true; q('cfgMsg').textContent='有未保存的改动'; }
function pickedMode(){
  var rs=document.getElementsByName('pmode');
  for(var i=0;i<rs.length;i++) if(rs[i].checked) return rs[i].value;
  return 'pac_script';
}

function saveCfg(){
  var body={ pmode:pickedMode(), pac_url:q('pacUrl').value.trim(),
             fixed_proxy:q('fixedProxy').value.trim(),
             doh_off:q('dohOff').checked,
             scope:(q('scopeMachine').checked?'Machine':'User') };
  busy(true);
  jpost('/api/settings',body).then(function(j){
    if(!j.ok){ q('cfgMsg').textContent='保存失败：'+(j.err||''); }
    else if(j.rejected && j.rejected.length){
      // 被后端拒掉的字段要如实说，别只说"已保存"——用户会以为填的值生效了
      cfgDirty=false;
      q('cfgMsg').textContent='已保存，但有字段不合法被忽略：'+j.rejected.join('、');
    }
    else { cfgDirty=false; q('cfgMsg').textContent='已保存 ✔'; }
    return refresh();
  }).catch(function(e){ q('cfgMsg').textContent='保存失败：'+e.message; })
   .then(function(){ busy(false); });
}

function renderBackups(b){
  b=b||{items:[]};
  var items=b.items||[];
  q('bkCount').textContent = String(items.length) + (b.has_original? ' + 原始留底':'');
  var body=q('bkBody'); body.textContent='';
  if(b.has_original){
    var bar=document.createElement('div');
    bar.className='banner'; bar.style.marginBottom='10px';
    var t=document.createElement('span');
    t.innerHTML='第一次改动<b>之前</b>的原始状态留底还在（original.json），这是最可靠的恢复源。';
    var btn=document.createElement('button');
    btn.className='btn mini'; btn.textContent='恢复原始';
    btn.onclick=function(){ act('restore','original'); };
    bar.appendChild(t); bar.appendChild(btn);
    body.appendChild(bar);
  }
  if(!items.length){
    var e=document.createElement('div');
    e.className='empty';
    e.textContent='还没有备份记录。第一次执行「启动代理」或「关闭代理」时会自动留底。';
    body.appendChild(e); return;
  }
  var tb=document.createElement('table');
  tb.innerHTML='<thead><tr><th>备份目录</th><th>当时模式</th><th>时间</th><th></th></tr></thead>';
  var tbody=document.createElement('tbody');
  items.forEach(function(it){
    var tr=document.createElement('tr');
    function td(txt,cls){ var c=document.createElement('td'); if(cls)c.className=cls;
      c.textContent=txt; tr.appendChild(c); return c; }
    td(it.name);
    td(it.mode||'—');
    td(it.time||'—');
    var c=td('','act');
    var b=document.createElement('button');
    b.className='btn mini'; b.textContent='恢复这一份';
    b.onclick=function(){ act('restore', it.name); };
    c.appendChild(b);
    tbody.appendChild(tr);
  });
  tb.appendChild(tbody); body.appendChild(tb);
  if(!backupsOpen){ q('bkCard').classList.add('hidden'); }
}

function toggleBackups(){
  backupsOpen = !backupsOpen;
  q('bkCard').classList.toggle('hidden', !backupsOpen);
  if(backupsOpen) refresh();
}

function showResult(title, text, ok){
  q('outCard').classList.remove('hidden');
  q('outTitle').textContent = title;
  var tg=q('outTag');
  tg.textContent = ok===true? '成功' : (ok===false? '未完成':'');
  tg.className = 'tag ' + (ok===true?'ok':(ok===false?'bad':''));
  q('out').textContent = text || '(无输出)';
  q('bkCard').classList.add('hidden'); backupsOpen=false;
  q('outCard').scrollIntoView({behavior:'smooth',block:'nearest'});
}

function act(action, target){
  if(busyFlag) return;
  if(action==='off'){
    if(!confirm('确定要让浏览器改为「纯直连」吗？\n\n改完之后 Google / YouTube / GitHub 等墙外站点将打不开。\n随时可以点「启动代理」恢复。')) return;
  }
  if(action==='on' && S && (S.mode==='pac_script'||S.mode==='fixed_servers')){
    if(!confirm('浏览器当前已经是「'+modeLabel(S.mode)+'」，还要再写一次吗？\n（会重新写一遍策略并留一份备份）')) return;
  }
  if(action==='restore'){
    if(!confirm('确定要用备份「'+target+'」覆盖当前策略吗？')) return;
  }
  busy(true);
  var title = action==='on' ? '启动代理' : action==='off' ? '关闭代理'
            : action==='restore' ? ('恢复备份：'+target) : action;
  showResult(title, '正在执行…', null);
  jpost('/api/act',{action:action,target:target||null}).then(function(j){
    var txt=j.out||'';
    if(j.need_auth){
      txt += '\n\n—— 还需要管理员权限 ——\n' + (j.hint||'');
      if(j.manual) txt += '\n\n可以自己在管理员终端里执行：\n' + j.manual;
    }
    showResult(title, txt, j.ok===true);
    return refresh();
  }).catch(function(e){
    showResult(title, '请求失败：'+e.message, false);
  }).then(function(){ busy(false); });
}

function quitApp(){
  if(!confirm('停止界面服务？（只关掉这个网页界面，不影响代理策略本身）')) return;
  jpost('/api/quit',{}).then(function(){
    document.body.innerHTML='<div class="wrap"><div class="card">'+
      '<h2>界面服务已停止</h2><div class="empty">可以关掉这个页面了。'+
      '下次双击桌面上的「浏览器代理开关」图标即可重新打开。</div></div></div>';
  });
}

refresh();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- HTTP 服务

def cleanup_portfile():
    try:
        if os.path.isfile(PORTFILE_F):
            os.remove(PORTFILE_F)
    except Exception:
        pass


def run_and_die(delay=0.4):
    """先干净退出，再 os._exit。

    ★ 踩过的坑：直接 os._exit() 会跳过 serve() 的 finally，
      端口文件留在盘上（下次 start 读到它会以为服务还在跑）。
      所以这里必须显式清一次再走。
    """
    time.sleep(delay)
    cleanup_portfile()
    os._exit(0)


class Handler(BaseHTTPRequestHandler):
    server_version = "%s/%s" % (APP, VERSION)

    def log_message(self, fmt, *args):
        try:
            with open(LOG_F, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
        except Exception:
            pass

    # 只允许本机访问
    def _local_only(self):
        ip = self.client_address[0] if self.client_address else ""
        return ip in ("127.0.0.1", "::1", "localhost")

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        if not self._local_only():
            self._send(403, "forbidden", "text/plain; charset=utf-8")
            return
        p = self.path.split("?")[0]
        if p in ("/", "/index.html"):
            self._send(200, HTML, "text/html; charset=utf-8")
        elif p == "/api/ping":
            self._json({"ok": True, "app": APP, "version": VERSION})
        elif p == "/api/state":
            st = state()
            st["detail"] = detail_status()
            self._json(st)
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        if not self._local_only():
            self._send(403, "forbidden", "text/plain; charset=utf-8")
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            payload = {}
        p = self.path.split("?")[0]

        if p == "/api/act":
            self._json(api_act(payload))
        elif p == "/api/settings":
            self._json(api_settings(payload))
        elif p == "/api/quit":
            self._json({"ok": True})
            threading.Thread(target=run_and_die).start()
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")


def run_captured(fn, *a, **kw):
    """跑一个会往终端打印的动作，把打印内容抓成字符串一起回给界面。"""
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*a, **kw)
    return rc, buf.getvalue()


def api_act(payload):
    action = (payload or {}).get("action") or ""
    target = (payload or {}).get("target")
    s = load_settings()
    if s["scope"] == "Machine" and action in ("on", "off", "restore"):
        return {"ok": False, "need_auth": True,
                "out": "当前作用域是「机器级 HKLM」，需要管理员权限才能改。",
                "hint": "关掉这个页面，右键点桌面图标 →「以管理员身份运行」，或按住 Shift 右键开始菜单开「终端(管理员)」后执行。",
                "manual": "python \"%s\" %s%s" % (SELF, action, (" " + str(target)) if target else "")}
    try:
        if action == "on":
            rc, out = run_captured(do_on)
        elif action == "off":
            rc, out = run_captured(do_off)
        elif action == "restore":
            if not target:
                return {"ok": False, "out": "没给要恢复的备份名"}
            rc, out = run_captured(do_restore, str(target))
        elif action == "status":
            return {"ok": True, "out": detail_status()}
        else:
            return {"ok": False, "out": "不认识的动作：%s" % action}
    except Exception as e:
        import traceback
        return {"ok": False, "out": "执行出错：%s\n%s" % (e, traceback.format_exc())}
    return {"ok": rc == 0, "out": out.strip()}


def api_settings(payload):
    """保存设置。校验统一在 save_settings / clean_update 里，这里不再重复判一遍。"""
    good, err, rejected = save_settings(payload or {})
    if not good:
        return {"ok": False, "err": err}
    out = {"ok": True, "settings": load_settings()}
    if rejected:
        out["rejected"] = rejected
    return out


def pick_port():
    for port in range(8771, 8792):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))
            return port
        except Exception:
            continue
        finally:
            try:
                s.close()
            except Exception:
                pass
    return 0


def serve(port=0):
    port = port or pick_port()
    if not port:
        no("8771-8791 全被占了，请先关掉别的实例")
        return 1
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except Exception as e:
        no("起服务失败：%s" % e)
        return 1
    url = "http://127.0.0.1:%d/" % port
    try:
        with open(PORTFILE_F, "w", encoding="utf-8") as f:
            f.write(str(port))
    except Exception:
        pass
    print("%s %s 已启动 → %s" % (APP, VERSION, url))
    print("数据目录: %s" % DATA)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        cleanup_portfile()
        print("%s 已退出" % APP)
    return 0


# ---------------------------------------------------------------- 起 / 停

def http_ping(port, timeout=1.5):
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with op.open("http://127.0.0.1:%d/api/ping" % port, timeout=timeout) as r:
            return int(getattr(r, "status", 200)) == 200
    except Exception:
        return False


def read_portfile():
    try:
        with open(PORTFILE_F, "r", encoding="utf-8") as f:
            return int((f.read() or "0").strip())
    except Exception:
        return 0


def do_start():
    port = read_portfile()
    if port and http_ping(port):
        ok("界面已经在跑了：http://127.0.0.1:%d/" % port)
        open_browser("http://127.0.0.1:%d/" % port)
        return 0
    try:
        if os.path.isfile(PORTFILE_F):
            os.remove(PORTFILE_F)
    except Exception:
        pass

    flags = 0
    if IS_WINDOWS:
        flags = 0x00000008 | 0x08000000   # DETACHED_PROCESS | CREATE_NO_WINDOW
    logfh = open(LOG_F, "a", encoding="utf-8")
    try:
        subprocess.Popen([sys.executable, SELF, "serve"], stdout=logfh, stderr=logfh,
                         stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    except Exception as e:
        no("起不来：%s" % e)
        return 1

    deadline = time.time() + 15
    while time.time() < deadline:
        time.sleep(0.35)
        port = read_portfile()
        if port and http_ping(port):
            break
    else:
        no("界面服务没能就绪（等了 15 秒）")
        hint("看日志：%s" % LOG_F)
        return 1

    url = "http://127.0.0.1:%d/" % port
    ok("已就绪：%s" % url)
    open_browser(url)
    return 0


def open_browser(url):
    try:
        if IS_WINDOWS:
            os.startfile(url)          # noqa  —— 失败会抛异常
            ok("已交给系统默认浏览器打开")
        else:
            import webbrowser
            if webbrowser.open(url):
                ok("已交给系统浏览器打开")
            else:
                warn("这台机器上没有可用的浏览器可打开，请手动访问：%s" % url)
    except Exception as e:
        warn("自动打开浏览器失败（%s），请手动访问：%s" % (e, url))


def do_stop():
    port = read_portfile()
    if not port:
        hint("没有记录在跑的界面服务（端口文件不存在）")
        return 0
    if not http_ping(port):
        hint("端口 %d 上没有服务在跑（可能是上次异常退出留下的记录）" % port)
        try:
            os.remove(PORTFILE_F)
        except Exception:
            pass
        return 0
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request("http://127.0.0.1:%d/api/quit" % port, data=b"{}",
                                     headers={"Content-Type": "application/json"})
        op.open(req, timeout=5).read()
        ok("已请求停止（端口 %d）" % port)
    except Exception as e:
        warn("停止请求没成功：%s" % e)
        hint("可以在界面右下角点「停止这个界面服务」")
        return 1
    for _ in range(20):
        time.sleep(0.25)
        if not http_ping(port):
            ok("界面服务已停止")
            return 0
    warn("请求已发出，但服务似乎还在（稍等几秒再看）")
    return 0


# ---------------------------------------------------------------- 装 / 卸

LAUNCH_START = "start.bat"
LAUNCH_STOP = "stop.bat"


def target_dir():
    """程序安装目录。WB_INSTALL_DIR 可覆盖（测试或想装到别处时用）。"""
    env = os.environ.get("WB_INSTALL_DIR")
    if env:
        return env
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "Programs", "wb-browser-proxy")


def desktop_dir():
    env = os.environ.get("WB_DESKTOP")
    if env:
        return env
    if IS_WINDOWS:
        # 桌面路径可能被改过，优先问注册表（Shell Folders）
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                               r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders")
            v, _ = winreg.QueryValueEx(k, "Desktop")
            winreg.CloseKey(k)
            if v and os.path.isdir(v):
                return v
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def start_menu_dir():
    env = os.environ.get("WB_STARTMENU")
    if env:
        return env
    if IS_WINDOWS:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs", "浏览器代理开关")
    return os.path.join(os.path.expanduser("~"), ".local", "share", "applications")


def make_shortcut(lnk_path, target_bat, workdir, desc, icon=None):
    """用 WScript.Shell 建 .lnk。为避免中文编码问题，脚本文件写成 UTF-16(带 BOM)。"""
    vbs = os.path.join(DATA, "_mk_lnk.vbs")
    content = (
        'Set sh = CreateObject("WScript.Shell")\r\n'
        'Set lnk = sh.CreateShortcut("%s")\r\n'
        'lnk.TargetPath = "%s"\r\n'
        'lnk.WorkingDirectory = "%s"\r\n'
        'lnk.Description = "%s"\r\n'
        'lnk.WindowStyle = 1\r\n'
        '%s'
        'lnk.Save\r\n'
    ) % (lnk_path, target_bat, workdir, desc,
         ('lnk.IconLocation = "%s"\r\n' % icon) if icon else '')
    try:
        with open(vbs, "w", encoding="utf-16") as f:   # WSH 认 UTF-16 BOM
            f.write(content)
    except Exception as e:
        return False, "写临时脚本失败：%s" % e
    try:
        p = subprocess.run(["cscript", "//nologo", vbs], capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            return False, (p.stdout or "") + (p.stderr or "")
    except Exception as e:
        return False, str(e)
    finally:
        try:
            os.remove(vbs)
        except Exception:
            pass
    return os.path.isfile(lnk_path), ""


def do_install():
    d = target_dir()
    say("1/3 复制程序文件")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception as e:
        no("建不了目录 %s：%s" % (d, e))
        return 1
    copied = []
    # 收集要复制的文件：主脚本 + 同目录下的 bat / README
    want = [os.path.basename(SELF)]
    for f in os.listdir(HERE):
        if f.lower().endswith(".bat") or f.lower() in ("readme.md", "使用说明.md", "settings.json"):
            want.append(f)
    want = sorted(set(want))
    for f in want:
        src = os.path.join(HERE, f)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(d, f)
        try:
            with open(src, "rb") as a, open(dst, "wb") as b:
                b.write(a.read())
            copied.append(dst)
        except Exception as e:
            no("复制 %s 失败：%s" % (f, e))
            return 1
    ok("已复制 %d 个文件 → %s" % (len(copied), d))

    say("2/3 建桌面图标")
    made = []
    dd = desktop_dir()
    icon = sys.executable
    pairs = [("浏览器代理开关.lnk", os.path.join(d, LAUNCH_START), "打开浏览器代理开关界面"),
             ("浏览器代理开关（停止）.lnk", os.path.join(d, LAUNCH_STOP), "关闭浏览器代理开关界面服务")]
    if not os.path.isdir(dd):
        warn("桌面目录不存在：%s（跳过）" % dd)
    else:
        for name, tb, desc in pairs:
            lp = os.path.join(dd, name)
            good, err = make_shortcut(lp, tb, d, desc, icon)
            if good:
                made.append(lp)
                ok("桌面 → %s" % name)
            else:
                warn("建 %s 失败：%s" % (name, err))

    sm = start_menu_dir()
    try:
        os.makedirs(sm, exist_ok=True)
        smok = 0
        for name, tb, desc in pairs:
            lp = os.path.join(sm, name)
            good, err = make_shortcut(lp, tb, d, desc, icon)
            if good:
                made.append(lp)
                smok += 1
        if smok:
            ok("开始菜单 → %s（%d 个）" % (sm, smok))
        else:
            warn("开始菜单快捷方式没建成（不影响桌面图标）")
    except Exception as e:
        warn("开始菜单快捷方式跳过：%s" % e)

    say("3/3 写安装清单（卸载靠它精确回退）")
    try:
        with open(MANIFEST_F, "w", encoding="utf-8") as f:
            f.write("# 由 wb-proxy-win.py install 生成 %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
            f.write("# 程序目录（卸载时整体处理）：%s\n" % d)
            for p in copied:
                f.write(p + "\n")
            for p in made:
                f.write(p + "\n")
        ok("清单 → %s" % MANIFEST_F)
    except Exception as e:
        warn("清单写不了：%s" % e)

    say("完成")
    hint("桌面双击「浏览器代理开关」即可用；不需要管理员权限")
    hint("自检：python \"%s\" selfcheck" % os.path.join(d, os.path.basename(SELF)))
    print("")
    return 0


def do_uninstall(purge=False):
    say("1/3 读安装清单")
    files, progdir = [], ""
    try:
        with open(MANIFEST_F, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                if line.startswith("# 程序目录"):
                    progdir = line.split("：", 1)[-1].strip()
                elif not line.startswith("#"):
                    files.append(line)
    except Exception as e:
        warn("清单读不到（%s）—— 只能大致清理" % e)
    if not files and not progdir:
        hint("没有安装记录，本程序像是便携使用，直接删掉文件夹即可")
    else:
        ok("清单里 %d 项，程序目录 %s" % (len(files), progdir or "（未知）"))

    say("2/3 删快捷方式与程序文件")
    killed = 0
    for p in files:
        try:
            if os.path.isfile(p):
                os.remove(p)
                killed += 1
        except Exception as e:
            warn("删不掉 %s：%s" % (p, e))
    if progdir and os.path.isdir(progdir):
        try:
            for f in os.listdir(progdir):
                fp = os.path.join(progdir, f)
                if os.path.isfile(fp):
                    os.remove(fp)
                    killed += 1
            os.rmdir(progdir)
            ok("程序目录已清空并删除")
        except Exception as e:
            warn("程序目录没删干净：%s" % e)
    ok("共清理 %d 个文件" % killed)

    say("3/3 说明")
    hint("注册表策略【没有动】—— 浏览器还保持当前模式。")
    hint("想还原成最初状态：先跑 on/off 之外的 restore original，或手动改注册表")
    if purge:
        try:
            import shutil
            shutil.rmtree(DATA, ignore_errors=True)
            ok("已按 --purge 删掉数据目录（设置 + 备份都没了）：%s" % DATA)
        except Exception as e:
            warn("清数据目录失败：%s" % e)
    else:
        hint("数据目录保留着（设置 + 备份）：%s" % DATA)
        hint("连它一起清：python wb-proxy-win.py uninstall --purge")
    print("")
    return 0


# ---------------------------------------------------------------- 入口

USAGE = __doc__


def main(argv):
    _init_console()
    _init_color()
    args = [a for a in argv[1:]]
    act = args[0] if args else "status"
    rest = args[1:]
    if act in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    if act == "serve":
        port = 0
        if rest and rest[0].isdigit():
            port = int(rest[0])
        return serve(port)
    if act == "start":
        return do_start()
    if act == "stop":
        return do_stop()
    if act == "status":
        return do_status()
    if act == "on":
        return do_on()
    if act == "off":
        return do_off()
    if act == "list":
        return do_list()
    if act == "restore":
        if not rest:
            no("用法：python wb-proxy-win.py restore <目录名|original>")
            hint("先跑 python wb-proxy-win.py list")
            return 1
        return do_restore(rest[0])
    if act == "install":
        return do_install()
    if act == "uninstall":
        return do_uninstall(purge=("--purge" in rest))
    if act == "selfcheck":
        return do_selfcheck()
    no("不认识的动作：%s" % act)
    hint("支持：status / on / off / list / restore / start / stop / install / uninstall / selfcheck / --help")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        print("")
        sys.exit(130)
