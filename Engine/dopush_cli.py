#!/usr/bin/env python3
"""
dopush — 本机万兆有线多进程零等待流水线归仓引擎（CLI & SwiftUI JSON IPC 双模）。
核心特性：
1. 内核级 sock.bind((wired_ip, 0)) 严格锁死物理有线网口（默认 0 字节走 Wi-Fi）
2. 第 0 秒零等待「边传边算克隆指纹」流水线：母本与唯一文件立刻并发起飞，后台同步核验克隆对
3. 大文件 4MB 流式并发 + 小文件 (<=256KB) 零 RTT 批处理 + 群晖 Btrfs cp --reflink=always 零拷贝
4. 抗 XIKR 雷电万兆网卡偶发闪断：断线自动等待有线重连并毫秒级断点续传
5. 完整保留 macOS Finder 颜色标签 (xattr) 与自底向上创建/修改时间，清除 brokMACS 防变灰
6. 四重落盘核验（流式 blake2b-256 + 群晖全盘二次核验 + 抽样磁盘重读 + 源目录未变更保护）100% PASS 后才删源
"""
import argparse
import ctypes
import hashlib
import json
import multiprocessing as mp
import os
import queue
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

def _load_user_config() -> dict:
    cfg_path = os.path.expanduser("~/.config/dopush/config.json")
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_USER_CFG = _load_user_config()
DEFAULT_SMB_ROOT = os.environ.get("DOPUSH_SMB_ROOT") or _USER_CFG.get("smb_root") or "/Volumes/home"
DEFAULT_DEST_SMB = os.environ.get("DOPUSH_DEST") or _USER_CFG.get("default_dest") or "/Volumes/home/Photos"
DEFAULT_SSH_HOST = os.environ.get("DOPUSH_SSH_HOST") or _USER_CFG.get("ssh_host") or "mynas"
DEFAULT_NAS_IP = os.environ.get("DOPUSH_NAS_IP") or _USER_CFG.get("nas_ip") or "192.168.1.100"
DEFAULT_NAS_HOME = os.environ.get("DOPUSH_NAS_HOME") or _USER_CFG.get("nas_home") or "/var/services/homes/admin"

CHUNK = 4 * 1024 * 1024
SMALL_THRESHOLD = 256 * 1024
CLONE_MIN_SIZE = 1 * 1024 * 1024  # 仅对 >=1MB 文件做 Btrfs reflink 去重，小文件直传更快
IGNORE_XATTRS = {"com.apple.provenance", "com.apple.macl", "com.apple.quarantine"}
PREFERRED_MASTER_SUBDIRS = ("a7r6", "a7r6照片", "r62", "action6", "mini5pro", "raw", "原片")

# --- macOS C 扩展属性与时间同步绑定 ---
_libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
_libc.listxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
_libc.listxattr.restype = ctypes.c_ssize_t
_libc.getxattr.argtypes = [
    ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
    ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int
]
_libc.getxattr.restype = ctypes.c_ssize_t
_libc.setxattr.argtypes = [
    ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
    ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int
]
_libc.setxattr.restype = ctypes.c_int
_libc.removexattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
_libc.removexattr.restype = ctypes.c_int
_libc.setattrlist.argtypes = [
    ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
    ctypes.c_size_t, ctypes.c_uint32
]
_libc.setattrlist.restype = ctypes.c_int

XATTR_NOFOLLOW = 0x0001
ATTR_BIT_MAP_COUNT = 5
ATTR_CMN_CRTIME = 0x00000200
ATTR_CMN_MODTIME = 0x00000400
FSOPT_NOFOLLOW = 0x00000001


class AttrList(ctypes.Structure):
    _fields_ = [
        ("bitmapcount", ctypes.c_uint16),
        ("reserved", ctypes.c_uint16),
        ("commonattr", ctypes.c_uint32),
        ("volattr", ctypes.c_uint32),
        ("dirattr", ctypes.c_uint32),
        ("fileattr", ctypes.c_uint32),
        ("forkattr", ctypes.c_uint32),
    ]


class Timespec(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_nsec", ctypes.c_long)]


class TimeAttrBuf(ctypes.Structure):
    _fields_ = [("crtime", Timespec), ("modtime", Timespec)]


def get_custom_xattrs(path: str) -> dict:
    p = path.encode("utf-8")
    sz = _libc.listxattr(p, None, 0, XATTR_NOFOLLOW)
    if sz <= 0:
        return {}
    buf = ctypes.create_string_buffer(sz)
    sz2 = _libc.listxattr(p, buf, sz, XATTR_NOFOLLOW)
    if sz2 <= 0:
        return {}
    names = [n.decode("utf-8", "surrogateescape") for n in buf.raw[:sz2].split(b"\x00") if n]
    res = {}
    for name in names:
        if name in IGNORE_XATTRS:
            continue
        nb = name.encode("utf-8", "surrogateescape")
        vsz = _libc.getxattr(p, nb, None, 0, 0, XATTR_NOFOLLOW)
        if vsz < 0:
            continue
        vbuf = ctypes.create_string_buffer(vsz)
        if vsz > 0:
            got = _libc.getxattr(p, nb, vbuf, vsz, 0, XATTR_NOFOLLOW)
            if got < 0:
                continue
            res[name] = vbuf.raw[:got].hex()
        else:
            res[name] = ""
    return res


def set_crtime_and_mtime(path: str, birthtime_sec: float, mtime_ns: int) -> int:
    al = AttrList()
    al.bitmapcount = ATTR_BIT_MAP_COUNT
    al.commonattr = ATTR_CMN_CRTIME | ATTR_CMN_MODTIME
    b_sec = int(birthtime_sec)
    b_nsec = int(max(0.0, birthtime_sec - b_sec) * 1e9)
    buf = TimeAttrBuf()
    buf.crtime.tv_sec = b_sec
    buf.crtime.tv_nsec = b_nsec
    buf.modtime.tv_sec = mtime_ns // 1_000_000_000
    buf.modtime.tv_nsec = mtime_ns % 1_000_000_000
    return _libc.setattrlist(
        path.encode("utf-8"), ctypes.byref(al), ctypes.byref(buf), ctypes.sizeof(buf), FSOPT_NOFOLLOW
    )


def clear_brokmacs_if_present(path: str):
    """清除 Finder 中断复制残留的 brokMACS 灰色未完成标记。"""
    p = path.encode("utf-8")
    k = b"com.apple.FinderInfo"
    vsz = _libc.getxattr(p, k, None, 0, 0, XATTR_NOFOLLOW)
    if vsz >= 8:
        vbuf = ctypes.create_string_buffer(vsz)
        got = _libc.getxattr(p, k, vbuf, vsz, 0, XATTR_NOFOLLOW)
        if got >= 8 and vbuf.raw[:8] == b"brokMACS":
            _libc.removexattr(p, k, XATTR_NOFOLLOW)


# --- 有线网口探测 ---
def probe_network(nas_ip: str = DEFAULT_NAS_IP) -> dict:
    """扫描物理有线网口（严格排除 en0 Wi-Fi、ZeroTier feth* 与隧道 utun*）。"""
    prefix = ".".join(nas_ip.split(".")[:3]) + "."
    out = subprocess.check_output(["ifconfig"], text=True, stderr=subprocess.DEVNULL)
    cur_iface = None
    cur_ip = None
    cur_active = False
    cur_media = ""
    wired = []
    wifi_ip = None

    def flush():
        nonlocal wifi_ip
        if not cur_iface:
            return
        if cur_iface == "en0" and cur_active and cur_ip:
            wifi_ip = cur_ip
        elif cur_iface != "en0" and cur_iface.startswith("en") and cur_active and cur_ip and cur_ip.startswith(prefix):
            wired.append((cur_iface, cur_ip, cur_media))

    for line in out.splitlines():
        if not line.startswith("\t") and not line.startswith(" ") and ":" in line:
            flush()
            cur_iface = line.split(":", 1)[0].strip()
            cur_ip = None
            cur_active = False
            cur_media = ""
        else:
            s = line.strip()
            if s.startswith("inet "):
                m = re.match(r"inet\s+(\d+\.\d+\.\d+\.\d+)", s)
                if m:
                    cur_ip = m.group(1)
            elif s.startswith("status: active"):
                cur_active = True
            elif s.startswith("media:"):
                cur_media = s.replace("media:", "").strip()
    flush()

    res = {
        "wired_online": len(wired) > 0,
        "iface": wired[0][0] if wired else "",
        "wired_ip": wired[0][1] if wired else "",
        "media": wired[0][2] if wired else "",
        "wifi_ip": wifi_ip or "",
        "nas_ip": nas_ip,
        "nas_reachable": False,
    }
    if wired:
        rc = subprocess.run(
            ["ping", "-c", "1", "-W", "800", "-S", wired[0][1], nas_ip],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        res["nas_reachable"] = (rc == 0)
    return res


def map_dest_to_nas_path(dest_smb: str, smb_root: str = DEFAULT_SMB_ROOT, nas_home: str = DEFAULT_NAS_HOME) -> str:
    """将 /Volumes/home/<subpath> 映射为群晖本地真实路径 /var/services/homes/<user>/<subpath>。"""
    dest_abs = os.path.abspath(dest_smb)
    root_abs = os.path.abspath(smb_root)
    if dest_abs == root_abs:
        return nas_home
    if dest_abs.startswith(root_abs + os.sep):
        rel = os.path.relpath(dest_abs, root_abs)
        return os.path.join(nas_home, rel)
    if dest_smb.startswith("/var/services/") or dest_smb.startswith("/volume"):
        return dest_smb
    raise ValueError(f"目标路径 {dest_smb} 不在 {smb_root} 下，无法映射为群晖本地路径")


def hash_file_blake2b(path: str) -> str:
    h = hashlib.blake2b(digest_size=32)
    buf = bytearray(CHUNK)
    mv = memoryview(buf)
    with open(path, "rb", buffering=0) as f:
        while True:
            n = f.readinto(buf)
            if not n:
                break
            h.update(mv[:n])
    return h.hexdigest()


def hash_batch_worker(items: list) -> list:
    return [(key, hash_file_blake2b(full)) for key, full in items]


# --- Socket 辅助 ---
def recv_exact(sock, n):
    buf = bytearray(n)
    mv = memoryview(buf)
    got = 0
    while got < n:
        r = sock.recv_into(mv[got:], n - got)
        if not r:
            raise EOFError("Socket closed")
        got += r
    return bytes(buf)


def send_json(sock, obj):
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sock.sendall(struct.pack("!I", len(raw)) + raw)


def recv_json(sock):
    n = struct.unpack("!I", recv_exact(sock, 4))[0]
    return json.loads(recv_exact(sock, n).decode("utf-8"))


def connect_nas(nas_ip: str, nas_port: int, token_bytes: bytes, wired_ip: str, require_wired: bool):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(30.0)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    except OSError:
        pass
    if require_wired:
        if not wired_ip:
            s.close()
            raise OSError("Wired IP unavailable while require_wired=True")
        s.bind((wired_ip, 0))
    elif wired_ip:
        s.bind((wired_ip, 0))
    s.connect((nas_ip, nas_port))
    s.sendall(token_bytes)
    resp = recv_exact(s, 2)
    if resp != b"OK":
        s.close()
        raise RuntimeError(f"NAS receiver auth failed: {resp!r}")
    return s


# --- Worker 进程：硬绑定有线网口 + 断网自愈续传 ---
def transfer_worker(
    worker_id: int,
    task_q,
    result_dir: str,
    bytes_counter,
    files_counter,
    stop_flag,
    net_wait_flag,
    fail_flag,
    cfg: dict,
):
    nas_ip = cfg["nas_ip"]
    nas_port = cfg["nas_port"]
    token_bytes = bytes.fromhex(cfg["token_hex"])
    require_wired = cfg["require_wired"]
    wait_wired_sec = cfg["wait_wired_sec"]
    wired_ip = cfg["wired_ip"]

    sock = None
    io_buf = bytearray(CHUNK)
    io_mv = memoryview(io_buf)
    sent_hashes = []  # (rel, size, blake2b_hex)

    def close_sock():
        nonlocal sock
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
            sock = None

    def ensure_sock():
        nonlocal sock, wired_ip
        if sock is not None:
            return True
        deadline = None if wait_wired_sec <= 0 else (time.time() + wait_wired_sec)
        while not stop_flag.value:
            info = probe_network(nas_ip)
            if require_wired:
                if info["wired_online"] and info["nas_reachable"]:
                    wired_ip = info["wired_ip"]
                    net_wait_flag.value = 0
                else:
                    net_wait_flag.value = 1
                    if deadline is not None and time.time() >= deadline:
                        return False
                    time.sleep(1.0)
                    continue
            else:
                wired_ip = info["wired_ip"] if info["wired_online"] else ""
            try:
                sock = connect_nas(nas_ip, nas_port, token_bytes, wired_ip, require_wired)
                net_wait_flag.value = 0
                return True
            except Exception:
                net_wait_flag.value = 1
                if deadline is not None and time.time() >= deadline:
                    return False
                time.sleep(1.0)
        return False

    while not stop_flag.value:
        try:
            item = task_q.get(timeout=0.25)
        except queue.Empty:
            continue
        if item is None:
            break

        is_batch = isinstance(item, list)
        done = False
        attempts = 0
        while not done and not stop_flag.value:
            if not ensure_sock():
                fail_flag.value = 1
                stop_flag.value = 1
                break
            try:
                if is_batch:
                    meta = []
                    for rec in item:
                        with open(rec["full"], "rb") as f:
                            data = f.read()
                        if len(data) != rec["size"]:
                            raise RuntimeError(f"源文件在传输期间被修改: {rec['rel']}")
                        dig = hashlib.blake2b(data, digest_size=32).digest()
                        rel_b = rec["rel"].encode("utf-8")
                        frame = b"B" + struct.pack("!IQQ", len(rel_b), rec["size"], rec["mtime_ns"]) + rel_b + dig + data
                        sock.sendall(frame)
                        meta.append((rec["rel"], rec["size"], dig.hex()))
                    acks = recv_exact(sock, len(meta))
                    if acks != b"K" * len(meta):
                        raise RuntimeError(f"小文件批次校验失败: {acks!r}")
                    total_b = sum(m[1] for m in meta)
                    with bytes_counter.get_lock():
                        bytes_counter.value += total_b
                    with files_counter.get_lock():
                        files_counter.value += len(meta)
                    sent_hashes.extend(meta)
                    done = True
                else:
                    rec = item
                    st_now = os.lstat(rec["full"])
                    if st_now.st_size != rec["size"]:
                        raise RuntimeError(f"源文件在传输期间被修改: {rec['rel']}")
                    if rec.get("blake2b"):
                        dig = bytes.fromhex(rec["blake2b"])
                    else:
                        dig = bytes.fromhex(hash_file_blake2b(rec["full"]))
                        rec["blake2b"] = dig.hex()

                    rel_b = rec["rel"].encode("utf-8")
                    hdr = b"G" + struct.pack("!IQQ", len(rel_b), rec["size"], rec["mtime_ns"]) + rel_b + dig
                    sock.sendall(hdr)
                    go = recv_exact(sock, 1)
                    if go == b"S":
                        with bytes_counter.get_lock():
                            bytes_counter.value += rec["size"]
                        with files_counter.get_lock():
                            files_counter.value += 1
                        sent_hashes.append((rec["rel"], rec["size"], dig.hex()))
                        done = True
                        continue
                    elif go != b"G":
                        raise RuntimeError(f"异常响应字节: {go!r}")

                    sent = 0
                    with open(rec["full"], "rb", buffering=0) as f:
                        while True:
                            n = f.readinto(io_buf)
                            if not n:
                                break
                            sock.sendall(io_mv[:n])
                            sent += n
                            with bytes_counter.get_lock():
                                bytes_counter.value += n
                    if sent != rec["size"]:
                        raise RuntimeError(f"读取字节不足: {rec['rel']}")
                    ack = recv_exact(sock, 1)
                    if ack != b"K":
                        with bytes_counter.get_lock():
                            bytes_counter.value -= sent
                        raise RuntimeError(f"NAS 端哈希不匹配: {rec['rel']}")
                    with files_counter.get_lock():
                        files_counter.value += 1
                    sent_hashes.append((rec["rel"], rec["size"], dig.hex()))
                    done = True
            except (OSError, EOFError, socket.error):
                close_sock()
                attempts += 1
                time.sleep(1.0)
            except Exception as e:
                close_sock()
                attempts += 1
                if attempts >= 5:
                    out_p = os.path.join(result_dir, f"worker_{worker_id}.json")
                    with open(out_p, "w", encoding="utf-8") as rf:
                        json.dump({"worker": worker_id, "error": str(e), "hashes": sent_hashes}, rf, ensure_ascii=False)
                    fail_flag.value = 1
                    stop_flag.value = 1
                    return
                time.sleep(0.5)

    if sock is not None:
        try:
            sock.sendall(b"Q")
        except Exception:
            pass
        close_sock()
    out_p = os.path.join(result_dir, f"worker_{worker_id}.json")
    with open(out_p, "w", encoding="utf-8") as rf:
        json.dump({"worker": worker_id, "error": None, "hashes": sent_hashes}, rf, ensure_ascii=False)


# --- 输出格式化器（支持 CLI 人类可读 & GUI JSON Lines）---
class Reporter:
    def __init__(self, json_mode: bool):
        self.json_mode = json_mode

    def emit(self, event: str, **kwargs):
        payload = {"event": event, "ts": round(time.time(), 2), **kwargs}
        if self.json_mode:
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        else:
            if event == "stage":
                print(f"\n▶ [{kwargs.get('stage')}] {kwargs.get('message')}", flush=True)
            elif event == "progress":
                pct = kwargs.get("percent", 0.0)
                inst = kwargs.get("inst_mb_s", 0.0)
                avg = kwargs.get("avg_mb_s", 0.0)
                done_gb = kwargs.get("done_gb", 0.0)
                tot_gb = kwargs.get("total_gb", 0.0)
                print(
                    f"  进度 {pct:5.1f}% | {done_gb:.2f} / {tot_gb:.2f} GB | 瞬时 {inst:5.1f} MB/s | 均值 {avg:5.1f} MB/s",
                    flush=True,
                )
            elif event == "net_wait":
                print(f"⚠ {kwargs.get('message')}", flush=True)
            elif event == "error":
                print(f"✖ 错误: {kwargs.get('message')}", file=sys.stderr, flush=True)
            elif event == "done":
                print(
                    f"\n✔ 归仓完成！共 {kwargs.get('total_files')} 文件 ({kwargs.get('total_gb')} GB)，"
                    f"耗时 {kwargs.get('elapsed_s')}s，实传均值 {kwargs.get('phys_avg_mb_s')} MB/s，"
                    f"等效 {kwargs.get('equiv_mb_s')} MB/s，Btrfs 零拷贝省下 {kwargs.get('reflink_gb')} GB。",
                    flush=True,
                )


def deploy_nas_receiver(ssh_host: str, wired_ip: str, require_wired: bool, nas_ip: str, nas_dest: str, token_hex: str, session_id: str) -> tuple:
    """将内嵌的 nas_receiver.py 动态推送至群晖 /tmp/dopush_recv_<session_id> 并启动监听。"""
    remote_dir = f"/tmp/dopush_recv_{session_id}"
    local_recv = os.path.join(os.path.dirname(os.path.realpath(__file__)), "nas_receiver.py")
    ssh_base = ["ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes"]
    if require_wired and wired_ip:
        ssh_base += ["-b", wired_ip]
    elif wired_ip:
        ssh_base += ["-b", wired_ip]
    ssh_base.append(ssh_host)

    with open(local_recv, "rb") as f:
        recv_bytes = f.read()

    # 建目录并写脚本
    p1 = subprocess.run(
        ssh_base + [f"mkdir -p {remote_dir} {nas_dest!r} && cat > {remote_dir}/nas_receiver.py"],
        input=recv_bytes,
        capture_output=True,
    )
    if p1.returncode != 0:
        raise RuntimeError(f"SSH 部署群晖接收器失败: {p1.stderr.decode('utf-8', 'ignore').strip()}")

    # 启动并读取动态端口
    start_cmd = (
        f"nohup python3 {remote_dir}/nas_receiver.py {nas_ip} 0 {token_hex} {nas_dest!r} 300 "
        f"> {remote_dir}/receiver.log 2>&1 < /dev/null & "
        f"echo $! > {remote_dir}/receiver.pid; "
        f"for i in 1 2 3 4 5 6 7 8 9 10; do "
        f"  grep -m1 'RECEIVER_READY' {remote_dir}/receiver.log && exit 0; "
        f"  sleep 0.3; "
        f"done; cat {remote_dir}/receiver.log; exit 1"
    )
    p2 = subprocess.run(ssh_base + [start_cmd], capture_output=True, text=True)
    if p2.returncode != 0 or "RECEIVER_READY" not in p2.stdout:
        raise RuntimeError(f"启动群晖接收器失败: {p2.stdout} {p2.stderr}")
    line = [l for l in p2.stdout.splitlines() if "RECEIVER_READY" in l][0]
    port = int(line.split(":")[-1].strip())
    return remote_dir, port


def cleanup_nas_receiver(ssh_host: str, wired_ip: str, remote_dir: str):
    ssh_base = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes"]
    if wired_ip:
        ssh_base += ["-b", wired_ip]
    ssh_base.append(ssh_host)
    cmd = f"[ -f {remote_dir}/receiver.pid ] && kill $(cat {remote_dir}/receiver.pid) 2>/dev/null || true; rm -rf {remote_dir}"
    subprocess.run(ssh_base + [cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def scan_sources(sources: list, enable_reflink: bool):
    """快速遍历所有源文件夹，分离立即直传文件与同场次克隆候选对（耗时 <0.5s）。"""
    dirs = []
    immediate_direct = []
    candidate_groups = []  # list of (master_rec, [clone_rec, ...])
    ds_stores = []
    folder_names = []
    source_roots = {}      # folder_name -> abs_path
    total_business_files = 0
    total_business_bytes = 0

    for src in sources:
        src_abs = os.path.abspath(src)
        if not os.path.isdir(src_abs):
            raise FileNotFoundError(f"源文件夹不存在: {src_abs}")
        fname = os.path.basename(src_abs)
        if fname in source_roots:
            raise ValueError(f"存在重名源文件夹: {fname}")
        folder_names.append(fname)
        source_roots[fname] = src_abs
        parent_base = os.path.dirname(src_abs)

        folder_files = []
        for cur, dnames, fnames in os.walk(src_abs):
            dnames.sort()
            fnames.sort()
            rel_dir = os.path.relpath(cur, parent_base)
            st = os.lstat(cur)
            dirs.append({
                "rel": rel_dir,
                "mtime_ns": st.st_mtime_ns,
                "birthtime": getattr(st, "st_birthtime", st.st_mtime),
                "xattrs": get_custom_xattrs(cur),
            })
            for fn in fnames:
                full = os.path.join(cur, fn)
                rel = os.path.relpath(full, parent_base)
                fst = os.lstat(full)
                rec = {
                    "rel": rel,
                    "full": full,
                    "folder": fname,
                    "size": fst.st_size,
                    "mtime_ns": fst.st_mtime_ns,
                    "birthtime": getattr(fst, "st_birthtime", fst.st_mtime),
                    "xattrs": get_custom_xattrs(full),
                }
                if fn == ".DS_Store":
                    ds_stores.append(rec)
                else:
                    folder_files.append(rec)
                    total_business_files += 1
                    total_business_bytes += fst.st_size

        if not enable_reflink:
            immediate_direct.extend(folder_files)
            continue

        # 按 (basename, size) 分组识别同场次 >=1MB 候选克隆对
        groups = {}
        for rec in folder_files:
            if rec["size"] >= CLONE_MIN_SIZE:
                key = (os.path.basename(rec["rel"]), rec["size"])
                groups.setdefault(key, []).append(rec)
            else:
                immediate_direct.append(rec)

        def master_priority(rec):
            parts = rec["rel"].split(os.sep)
            top_sub = parts[1].lower() if len(parts) > 2 else ""
            is_pref = 0 if any(top_sub.startswith(p) for p in PREFERRED_MASTER_SUBDIRS) else 1
            return (is_pref, len(parts), rec["rel"])

        for key, recs in groups.items():
            if len(recs) == 1:
                immediate_direct.append(recs[0])
            else:
                recs.sort(key=master_priority)
                master = recs[0]
                clones = recs[1:]
                immediate_direct.append(master)
                candidate_groups.append((master, clones))

    return {
        "folder_names": folder_names,
        "source_roots": source_roots,
        "dirs": dirs,
        "immediate_direct": immediate_direct,
        "candidate_groups": candidate_groups,
        "ds_stores": ds_stores,
        "total_business_files": total_business_files,
        "total_business_bytes": total_business_bytes,
    }


def sync_macos_metadata(scan_data: dict, dest_smb: str):
    """通过 macOS SMB 挂载点同步非系统扩展属性（含 Finder 绿标）与自底向上目录创建/修改时间。"""
    if not os.path.isdir(dest_smb):
        return {"skipped": True, "reason": "SMB 挂载点未就绪"}

    # 先清理顶层可能残留的 brokMACS 灰色标记
    for fname in scan_data["folder_names"]:
        p = os.path.join(dest_smb, fname)
        if os.path.exists(p):
            clear_brokmacs_if_present(p)

    xattr_ok = 0
    green_tags = 0
    all_items = list(scan_data["immediate_direct"])
    for _, clones in scan_data["candidate_groups"]:
        all_items.extend(clones)
    all_items.extend(scan_data["dirs"])

    for rec in all_items:
        xattrs = rec.get("xattrs") or {}
        if not xattrs:
            continue
        dst = os.path.join(dest_smb, rec["rel"])
        if not os.path.exists(dst):
            continue
        for k, vhex in xattrs.items():
            val = bytes.fromhex(vhex)
            if k == "com.apple.FinderInfo" and val[:8] == b"brokMACS":
                continue
            rc = _libc.setxattr(dst.encode("utf-8"), k.encode("utf-8"), val, len(val), 0, XATTR_NOFOLLOW)
            if rc == 0:
                xattr_ok += 1
                if k == "com.apple.FinderInfo" and len(val) >= 10 and (val[9] & 0x0E) == 0x04:
                    green_tags += 1

    # 自底向上同步所有目录的真实创建时间与修改时间
    dirs_sorted = sorted(scan_data["dirs"], key=lambda d: d["rel"].count(os.sep), reverse=True)
    dir_times_ok = 0
    for d in dirs_sorted:
        dst = os.path.join(dest_smb, d["rel"])
        if os.path.isdir(dst):
            clear_brokmacs_if_present(dst)
            if set_crtime_and_mtime(dst, d["birthtime"], d["mtime_ns"]) == 0:
                dir_times_ok += 1

    return {"skipped": False, "xattr_ok": xattr_ok, "green_tags": green_tags, "dir_times_ok": dir_times_ok}


def verify_sources_unchanged(scan_data: dict) -> bool:
    """删源前最后一道本地防护：确保传输期间源文件夹没有被用户或外部程序新增/改动文件。"""
    expected_count = scan_data["total_business_files"]
    expected_bytes = scan_data["total_business_bytes"]
    cur_count = 0
    cur_bytes = 0
    for fname, root in scan_data["source_roots"].items():
        for cur, _, fnames in os.walk(root):
            for fn in fnames:
                if fn == ".DS_Store":
                    continue
                cur_count += 1
                cur_bytes += os.lstat(os.path.join(cur, fn)).st_size
    return cur_count == expected_count and cur_bytes == expected_bytes


def run_transfer(args):
    rep = Reporter(args.json_events)
    t_global = time.time()

    # 1. 网络探测与强约束检查
    net = probe_network(args.nas_ip)
    if args.require_wired and (not net["wired_online"] or not net["nas_reachable"]):
        rep.emit("error", message="未检测到可用的物理有线网口（已开启「严格仅走有线网线」），请插好或重插雷电万兆网卡后重试。")
        sys.exit(2)

    wired_ip = net["wired_ip"] if net["wired_online"] else ""
    nas_dest = map_dest_to_nas_path(args.dest, args.smb_root, args.nas_home)

    rep.emit(
        "stage",
        stage="scan",
        message=f"已锁定 {net['iface'] or '默认网络'} ({wired_ip or 'auto'})，正在快速扫描源目录…",
        net=net,
    )

    # 2. 快速遍历目录 (<0.5s)
    scan_data = scan_sources(args.sources, enable_reflink=not args.no_reflink)
    total_files = scan_data["total_business_files"]
    total_bytes = scan_data["total_business_bytes"]
    cand_clone_count = sum(len(cl) for _, cl in scan_data["candidate_groups"])
    cand_clone_bytes = sum(c["size"] for _, cl in scan_data["candidate_groups"] for c in cl)

    rep.emit(
        "plan",
        folders=scan_data["folder_names"],
        total_files=total_files,
        total_bytes=total_bytes,
        total_gb=round(total_bytes / 1e9, 2),
        candidate_clones=cand_clone_count,
        candidate_clone_gb=round(cand_clone_bytes / 1e9, 2),
        workers=args.workers,
        mode="copy" if args.copy else "move",
    )

    # 3. 挂载防休眠进程 + 动态部署群晖万兆接收器
    caffeinate_proc = subprocess.Popen(["caffeinate", "-dimsu"])
    session_id = f"{os.getpid()}_{int(time.time())}"
    token_hex = os.urandom(32).hex()
    token_bytes = bytes.fromhex(token_hex)
    remote_dir = None
    local_result_dir = tempfile.mkdtemp(prefix=f"dopush_run_{session_id}_")

    try:
        rep.emit("stage", stage="deploy", message="正在群晖上启动临时万兆多进程接收服务…")
        remote_dir, nas_port = deploy_nas_receiver(
            args.ssh_host, wired_ip, args.require_wired, args.nas_ip, nas_dest, token_hex, session_id
        )

        # 一次性建好全部目标目录
        ctrl_sock = connect_nas(args.nas_ip, nas_port, token_bytes, wired_ip, args.require_wired)
        ctrl_sock.sendall(b"D")
        send_json(ctrl_sock, [d["rel"] for d in scan_data["dirs"]])
        _ = recv_json(ctrl_sock)
        ctrl_sock.sendall(b"Q")
        ctrl_sock.close()

        # 4. 第 0 秒零等待流水线：立即开启 N 个万兆 Worker 并发直传 + 后台同步计算候选克隆对哈希！
        rep.emit(
            "stage",
            stage="transfer",
            message=f"启动 {args.workers} 进程万兆有线并发直传"
            + (f"（后台同步核验 {cand_clone_count} 个候选克隆件）" if cand_clone_count else "")
            + "…",
        )

        task_q = mp.Queue()
        bytes_counter = mp.Value("Q", 0)
        files_counter = mp.Value("Q", 0)
        stop_flag = mp.Value("i", 0)
        net_wait_flag = mp.Value("i", 0)
        fail_flag = mp.Value("i", 0)

        # 小文件零 RTT 批次先入队，大文件按路径顺序入队
        imm_all = scan_data["immediate_direct"] + scan_data["ds_stores"]
        smalls = [r for r in imm_all if r["size"] <= SMALL_THRESHOLD]
        larges = sorted([r for r in imm_all if r["size"] > SMALL_THRESHOLD], key=lambda r: r["rel"])
        for i in range(0, len(smalls), 40):
            task_q.put(smalls[i : i + 40])
        for r in larges:
            task_q.put(r)

        worker_cfg = {
            "nas_ip": args.nas_ip,
            "nas_port": nas_port,
            "token_hex": token_hex,
            "require_wired": args.require_wired,
            "wait_wired_sec": args.wait_wired_sec,
            "wired_ip": wired_ip,
        }
        procs = []
        for wid in range(args.workers):
            p = mp.Process(
                target=transfer_worker,
                args=(wid, task_q, local_result_dir, bytes_counter, files_counter, stop_flag, net_wait_flag, fail_flag, worker_cfg),
            )
            p.start()
            procs.append(p)

        # 后台线程并行计算候选克隆对的全文件 blake2b-256（与网络传输 100% 重叠！）
        reflink_plan = []
        hash_done_ev = threading.Event()
        hash_err = [None]

        def bg_clone_hasher():
            try:
                if not scan_data["candidate_groups"]:
                    return
                to_hash = {}
                for master, clones in scan_data["candidate_groups"]:
                    to_hash[master["rel"]] = master["full"]
                    for c in clones:
                        to_hash[c["rel"]] = c["full"]
                items = list(to_hash.items())
                items.sort(key=lambda kv: os.lstat(kv[1]).st_size, reverse=True)
                nw = min(8, max(2, os.cpu_count() or 4))
                batches = [items[i::nw] for i in range(nw)]
                hmap = {}
                with ProcessPoolExecutor(max_workers=nw) as ex:
                    futs = [ex.submit(hash_batch_worker, b) for b in batches if b]
                    for fut in as_completed(futs):
                        for rel, h in fut.result():
                            hmap[rel] = h
                # 逐对严格比对：100% 一致走 Btrfs reflink，有哪怕 1 字节差异补入直传队列！
                for master, clones in scan_data["candidate_groups"]:
                    mh = hmap[master["rel"]]
                    for c in clones:
                        ch = hmap[c["rel"]]
                        if ch == mh:
                            reflink_plan.append({
                                "rel": c["rel"],
                                "master_rel": master["rel"],
                                "size": c["size"],
                                "mtime_ns": c["mtime_ns"],
                                "blake2b": ch,
                            })
                        else:
                            c["blake2b"] = ch
                            task_q.put(c)
            except Exception as e:
                hash_err[0] = e
            finally:
                # 全部候选处理完毕后，向队列注入结束哨兵
                for _ in range(args.workers):
                    task_q.put(None)
                hash_done_ev.set()

        hash_thread = threading.Thread(target=bg_clone_hasher, daemon=True)
        hash_thread.start()

        # 主线程每 1.5 秒回报实时吞吐曲线
        t_xfer_start = time.time()
        prev_b = 0
        prev_t = t_xfer_start
        est_direct_bytes = max(1, total_bytes - cand_clone_bytes)
        last_wait_state = 0

        def handle_sigterm(signum, frame):
            stop_flag.value = 1

        signal.signal(signal.SIGTERM, handle_sigterm)
        signal.signal(signal.SIGINT, handle_sigterm)

        while any(p.is_alive() for p in procs):
            time.sleep(1.5)
            now = time.time()
            cur_b = bytes_counter.value
            cur_f = files_counter.value
            dt = max(now - prev_t, 0.001)
            inst_mb = (cur_b - prev_b) / dt / 1e6
            avg_mb = cur_b / max(now - t_xfer_start, 0.001) / 1e6
            pct = min(99.0, (cur_b / est_direct_bytes) * 100.0)
            rep.emit(
                "progress",
                elapsed_s=round(now - t_xfer_start, 1),
                done_bytes=cur_b,
                done_gb=round(cur_b / 1e9, 2),
                total_gb=round(est_direct_bytes / 1e9, 2),
                done_files=cur_f,
                percent=round(pct, 1),
                inst_mb_s=round(inst_mb, 1),
                avg_mb_s=round(avg_mb, 1),
            )
            if net_wait_flag.value != last_wait_state:
                last_wait_state = net_wait_flag.value
                if last_wait_state == 1:
                    rep.emit("net_wait", message="有线网口断开，已暂停等待恢复（若网卡死机请拔插雷电网卡，恢复后自动断点续传）…")
                else:
                    rep.emit("stage", stage="transfer", message="有线网口已恢复，正在断点续传…")
            prev_b = cur_b
            prev_t = now

        hash_thread.join()
        for p in procs:
            p.join()
        try:
            task_q.cancel_join_thread()
            task_q.close()
        except Exception:
            pass

        if stop_flag.value and fail_flag.value == 0 and hash_err[0] is None:
            rep.emit("error", message="任务已被用户安全取消（本地源文件夹完好无损）。")
            sys.exit(130)
        if hash_err[0] is not None:
            raise hash_err[0]

        direct_hashes = {}
        worker_errors = []
        for wid in range(args.workers):
            out_p = os.path.join(local_result_dir, f"worker_{wid}.json")
            if os.path.isfile(out_p):
                with open(out_p, "r", encoding="utf-8") as rf:
                    res = json.load(rf)
                if res.get("error"):
                    worker_errors.append(res["error"])
                for rel, sz, h in res.get("hashes", []):
                    direct_hashes[rel] = [sz, h]

        if fail_flag.value or worker_errors:
            raise RuntimeError(f"并发直传失败: {worker_errors or '有线网口超时未恢复'}")

        t_xfer_elapsed = max(0.001, time.time() - t_xfer_start)
        phys_bytes = bytes_counter.value
        phys_avg = phys_bytes / t_xfer_elapsed / 1e6

        # 5. 群晖本地 Btrfs 零拷贝克隆
        reflink_cloned = 0
        reflink_bytes = 0
        if reflink_plan:
            rep.emit(
                "stage",
                stage="reflink",
                message=f"正在群晖 Btrfs 本地零拷贝克隆 {len(reflink_plan)} 个重复文件 ({sum(x['size'] for x in reflink_plan)/1e9:.2f} GB)…",
            )
            cur_net = probe_network(args.nas_ip)
            wip = cur_net["wired_ip"] if cur_net["wired_online"] else wired_ip
            cs = connect_nas(args.nas_ip, nas_port, token_bytes, wip, args.require_wired)
            cs.settimeout(300.0)
            cs.sendall(b"R")
            send_json(cs, reflink_plan)
            r_res = recv_json(cs)
            cs.sendall(b"Q")
            cs.close()

            reflink_cloned = r_res["cloned"]
            reflink_bytes = r_res["cloned_bytes"]
            if r_res["fallback"]:
                raise RuntimeError(f"群晖目标卷不支持 Btrfs reflink，以下文件克隆失败: {r_res['fallback'][:5]}")
            for item in reflink_plan:
                direct_hashes[item["rel"]] = [item["size"], item["blake2b"]]
        else:
            # 全局 sync
            cur_net = probe_network(args.nas_ip)
            wip = cur_net["wired_ip"] if cur_net["wired_online"] else wired_ip
            cs = connect_nas(args.nas_ip, nas_port, token_bytes, wip, args.require_wired)
            cs.sendall(b"S")
            recv_exact(cs, 1)
            cs.sendall(b"Q")
            cs.close()

        # 6. 同步 macOS Finder 颜色标签 (xattr) 与创建/修改时间
        rep.emit("stage", stage="metadata", message="正在同步 Finder 颜色标签（绿标等）与目录创建时间…")
        meta_res = sync_macos_metadata(scan_data, args.dest)

        # 7. 群晖本地全盘二次独立核验
        rep.emit("stage", stage="verify", message=f"正在群晖本地对全部 {total_files} 个文件执行全盘二次核验与抽样重读…")
        expected_business = {
            rel: val for rel, val in direct_hashes.items() if os.path.basename(rel) != ".DS_Store"
        }
        cur_net = probe_network(args.nas_ip)
        wip = cur_net["wired_ip"] if cur_net["wired_online"] else wired_ip
        vs = connect_nas(args.nas_ip, nas_port, token_bytes, wip, args.require_wired)
        vs.settimeout(300.0)
        vs.sendall(b"V")
        send_json(vs, {"folders": scan_data["folder_names"], "expected": expected_business})
        v_res = recv_json(vs)
        vs.sendall(b"Q")
        vs.close()

        if not v_res.get("pass"):
            raise RuntimeError(f"群晖全盘二次核验未通过（已保护本地源文件夹未删除）: {json.dumps(v_res, ensure_ascii=False)}")

        # 8. 若为移动归仓模式，复核源目录未在途中被改动后再安全删除
        deleted_sources = []
        if not args.copy:
            rep.emit("stage", stage="cleanup", message="双重核验 100% PASS，正在安全删除本地源文件夹…")
            if not verify_sources_unchanged(scan_data):
                raise RuntimeError("检测到源文件夹在传输期间有新增或改动，已中止删除以保护新数据！")
            for fname, root in scan_data["source_roots"].items():
                # 应对 macOS Finder 在删目录瞬间自动生成 .DS_Store 导致的 ENOTEMPTY 竞态
                for _rm_try in range(4):
                    try:
                        shutil.rmtree(root)
                        break
                    except OSError:
                        if _rm_try == 3:
                            raise
                        time.sleep(0.25)
                deleted_sources.append(root)

        total_elapsed = max(0.001, time.time() - t_global)
        rep.emit(
            "done",
            total_files=total_files,
            total_bytes=total_bytes,
            total_gb=round(total_bytes / 1e9, 2),
            phys_bytes=phys_bytes,
            phys_gb=round(phys_bytes / 1e9, 2),
            reflink_files=reflink_cloned,
            reflink_gb=round(reflink_bytes / 1e9, 2),
            elapsed_s=round(total_elapsed, 1),
            phys_avg_mb_s=round(phys_avg, 1),
            equiv_mb_s=round(total_bytes / total_elapsed / 1e6, 1),
            verify=v_res,
            metadata=meta_res,
            deleted_sources=deleted_sources,
            mode="copy" if args.copy else "move",
        )
    except Exception as e:
        rep.emit("error", message=str(e))
        sys.exit(1)
    finally:
        if remote_dir:
            cur_net = probe_network(args.nas_ip)
            wip = cur_net["wired_ip"] if cur_net["wired_online"] else wired_ip
            cleanup_nas_receiver(args.ssh_host, wip, remote_dir)
        shutil.rmtree(local_result_dir, ignore_errors=True)
        try:
            caffeinate_proc.terminate()
        except Exception:
            pass


def build_arg_parser():
    p = argparse.ArgumentParser(
        prog="dopush",
        description="dopush — 万兆有线多进程极速归仓工具（零 AI 额度消耗，支持 Btrfs 零拷贝与双重全检删源）",
    )
    p.add_argument("sources", nargs="*", help="待归仓的本地文件夹路径（可直接从 Finder 拖入）")
    p.add_argument("--dest", default=DEFAULT_DEST_SMB, help=f"NAS 目标目录（默认 {DEFAULT_DEST_SMB}）")
    p.add_argument("--copy", action="store_true", help="仅复制模式（保留本地原件，默认校验通过后移动删除本地原件）")
    p.add_argument("-j", "--workers", type=int, default=4, choices=[1, 2, 4, 6, 8], help="并发传输进程数（默认 4，3盘RAID5最优）")
    p.add_argument("--allow-wifi", action="store_true", help="允许在无有线网口时回退 Wi-Fi（默认严格仅走物理有线网口）")
    p.add_argument("--no-reflink", action="store_true", help="禁用同场次 Btrfs 零拷贝克隆去重")
    p.add_argument("--wait-wired-sec", type=int, default=300, help="有线断线自动等待恢复秒数（0 表示无限等待直至恢复或取消）")
    p.add_argument("--ssh-host", default=DEFAULT_SSH_HOST, help=f"群晖 SSH Host 别名（默认 {DEFAULT_SSH_HOST}）")
    p.add_argument("--nas-ip", default=DEFAULT_NAS_IP, help=f"群晖局域网 IP（默认 {DEFAULT_NAS_IP}）")
    p.add_argument("--nas-home", default=DEFAULT_NAS_HOME, help=f"群晖端 home 根路径（默认 {DEFAULT_NAS_HOME}）")
    p.add_argument("--smb-root", default=DEFAULT_SMB_ROOT, help=f"本机 SMB 挂载根路径（默认 {DEFAULT_SMB_ROOT}）")
    p.add_argument("--json-events", action="store_true", help="以 JSON Lines 输出实时事件（供归仓 SwiftUI 前端调用）")
    p.add_argument("--probe-net", action="store_true", help="仅探测本机物理有线网卡与群晖连通性并输出 JSON")
    p.add_argument("--list-nas", metavar="DEST_PATH", help="通过有线 SSH 秒级列出指定 NAS 目标目录的一层子项与剩余空间（供 GUI 右栏兜底）")
    return p


def list_nas_dir(dest_smb: str, ssh_host: str, nas_ip: str, smb_root: str, nas_home: str) -> dict:
    """走有线 SSH 秒级读取群晖目标目录一层列表与卷剩余字节数（严禁递归）。"""
    nas_dir = map_dest_to_nas_path(dest_smb, smb_root, nas_home)
    net = probe_network(nas_ip)
    ssh_base = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes"]
    if net.get("wired_online") and net.get("wired_ip"):
        ssh_base += ["-b", net["wired_ip"]]
    ssh_base.append(ssh_host)

    py_snippet = (
        "import json, os, sys\n"
        "d = sys.argv[1]\n"
        "st_v = os.statvfs(d) if os.path.exists(d) else os.statvfs('/volume1/homes')\n"
        "free_b = st_v.f_bavail * st_v.f_frsize\n"
        "entries = []\n"
        "if os.path.isdir(d):\n"
        "    for e in sorted(os.scandir(d), key=lambda x: (not x.is_dir(), x.name.lower())):\n"
        "        if e.name.startswith('.') or e.name == '@eaDir': continue\n"
        "        st = e.stat(follow_symlinks=False)\n"
        "        entries.append({'name': e.name, 'is_dir': e.is_dir(follow_symlinks=False), 'mtime': st.st_mtime})\n"
        "print(json.dumps({'ok': os.path.isdir(d), 'free_bytes': free_b, 'entries': entries}, ensure_ascii=False))\n"
    )
    p = subprocess.run(ssh_base + [f"python3 - {nas_dir!r}"], input=py_snippet, capture_output=True, text=True)
    if p.returncode != 0:
        return {"ok": False, "free_bytes": 0, "entries": [], "error": p.stderr.strip()}
    return json.loads(p.stdout.strip())


def main():
    parser = build_arg_parser()
    args = parser.parse_args()
    args.require_wired = not args.allow_wifi

    if args.probe_net:
        print(json.dumps(probe_network(args.nas_ip), ensure_ascii=False))
        return

    if args.list_nas:
        print(json.dumps(list_nas_dir(args.list_nas, args.ssh_host, args.nas_ip, args.smb_root, args.nas_home), ensure_ascii=False))
        return

    if not args.sources:
        parser.print_help()
        sys.exit(0)

    run_transfer(args)


if __name__ == "__main__":
    main()
