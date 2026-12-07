#!/usr/bin/env python3
"""
dopush（归仓） — 群晖端万兆原生 TCP 多进程接收 / Btrfs 零拷贝克隆 / 全盘核验服务。
仅监听指定内网 IP（如 192.168.1.100）随机高端口，带一次性 256-bit 随机 Token 鉴权与空闲超时自毁。
"""
import hashlib
import json
import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import sys

BIND_IP = sys.argv[1]
PORT = int(sys.argv[2])          # 传 0 表示由内核自动分配空闲高端口
TOKEN = bytes.fromhex(sys.argv[3])
DST_BASE = sys.argv[4]           # 如 /var/services/homes/admin/Photos
IDLE_TIMEOUT_SEC = int(sys.argv[5]) if len(sys.argv) > 5 else 300

CHUNK = 4 * 1024 * 1024


def recv_exact(conn, n):
    buf = bytearray(n)
    mv = memoryview(buf)
    got = 0
    while got < n:
        r = conn.recv_into(mv[got:], n - got)
        if not r:
            raise EOFError("Connection closed prematurely")
        got += r
    return buf


def send_json(conn, obj):
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    conn.sendall(struct.pack("!I", len(raw)) + raw)


def recv_json(conn):
    n = struct.unpack("!I", recv_exact(conn, 4))[0]
    return json.loads(bytes(recv_exact(conn, n)).decode("utf-8"))


def hash_existing(path):
    h = hashlib.blake2b(digest_size=32)
    buf = bytearray(CHUNK)
    mv = memoryview(buf)
    with open(path, "rb", buffering=0) as f:
        while True:
            n = f.readinto(buf)
            if not n:
                break
            h.update(mv[:n])
    return h.digest()


def safe_join(base, rel):
    """防止路径穿越，确保所有写入严格限定在 DST_BASE 之下。"""
    norm = os.path.normpath(rel).lstrip("/")
    if norm.startswith("..") or norm == "":
        raise ValueError(f"Invalid relative path: {rel}")
    full = os.path.join(base, norm)
    if not os.path.abspath(full).startswith(os.path.abspath(base) + os.sep):
        raise ValueError(f"Path escapes destination base: {rel}")
    return full


def handle_client(conn):
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        except OSError:
            pass

        tok = recv_exact(conn, 32)
        if bytes(tok) != TOKEN:
            conn.sendall(b"NO")
            return
        conn.sendall(b"OK")

        pid = os.getpid()
        io_buf = bytearray(CHUNK)
        io_mv = memoryview(io_buf)

        while True:
            cmd = conn.recv(1)
            if not cmd or cmd == b"Q":
                break

            if cmd == b"S":
                os.sync()
                conn.sendall(b"K")
                continue

            if cmd == b"D":
                # 批量建目录
                dirs = recv_json(conn)
                for rel in dirs:
                    p = safe_join(DST_BASE, rel)
                    os.makedirs(p, mode=0o777, exist_ok=True)
                    try:
                        os.chmod(p, 0o777)
                    except OSError:
                        pass
                send_json(conn, {"ok": True, "count": len(dirs)})
                continue

            if cmd == b"G":
                # 中/大文件流式传输帧：支持断点秒跳过 + 边写边算 blake2b-256 + 原子落盘
                hdr = recv_exact(conn, 20)
                path_len, file_size, mtime_ns = struct.unpack("!IQQ", hdr)
                rel = bytes(recv_exact(conn, path_len)).decode("utf-8")
                expected_hash = bytes(recv_exact(conn, 32))

                final_path = safe_join(DST_BASE, rel)
                parent = os.path.dirname(final_path)
                if not os.path.isdir(parent):
                    os.makedirs(parent, mode=0o777, exist_ok=True)

                # 断点续传：目标已存在且大小一致且哈希完全一致，回复 'S' 跳过
                if os.path.isfile(final_path):
                    st = os.lstat(final_path)
                    if st.st_size == file_size:
                        if hash_existing(final_path) == expected_hash:
                            if st.st_mtime_ns != mtime_ns:
                                try:
                                    os.utime(final_path, ns=(mtime_ns, mtime_ns))
                                except OSError:
                                    pass
                            conn.sendall(b"S")
                            continue

                conn.sendall(b"G")
                tmp_path = os.path.join(parent, f".nas_part_{pid}_{os.path.basename(final_path)}")
                h = hashlib.blake2b(digest_size=32)
                rem = file_size
                try:
                    with open(tmp_path, "wb", buffering=0) as f:
                        while rem > 0:
                            want = CHUNK if rem > CHUNK else rem
                            n = conn.recv_into(io_mv[:want], want)
                            if not n:
                                raise EOFError("EOF during file body")
                            f.write(io_mv[:n])
                            h.update(io_mv[:n])
                            rem -= n
                    if h.digest() != expected_hash:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
                        conn.sendall(b"E")
                        continue
                    os.chmod(tmp_path, 0o777)
                    os.utime(tmp_path, ns=(mtime_ns, mtime_ns))
                    os.replace(tmp_path, final_path)
                    conn.sendall(b"K")
                except Exception:
                    try:
                        if os.path.exists(tmp_path):
                            os.unlink(tmp_path)
                    except OSError:
                        pass
                    raise

            elif cmd == b"B":
                # 小文件零 RTT 内联帧
                hdr = recv_exact(conn, 20)
                path_len, file_size, mtime_ns = struct.unpack("!IQQ", hdr)
                rel = bytes(recv_exact(conn, path_len)).decode("utf-8")
                expected_hash = bytes(recv_exact(conn, 32))
                body = recv_exact(conn, file_size)

                if hashlib.blake2b(body, digest_size=32).digest() != expected_hash:
                    conn.sendall(b"E")
                    continue

                final_path = safe_join(DST_BASE, rel)
                parent = os.path.dirname(final_path)
                if not os.path.isdir(parent):
                    os.makedirs(parent, mode=0o777, exist_ok=True)
                tmp_path = os.path.join(parent, f".nas_part_{pid}_{os.path.basename(final_path)}")
                with open(tmp_path, "wb") as f:
                    f.write(body)
                os.chmod(tmp_path, 0o777)
                os.utime(tmp_path, ns=(mtime_ns, mtime_ns))
                os.replace(tmp_path, final_path)
                conn.sendall(b"K")

            elif cmd == b"R":
                # 批量 Btrfs 零拷贝克隆（失败自动回传给客户端回退直传）
                items = recv_json(conn)
                cloned = 0
                cloned_bytes = 0
                fallback = []
                for item in items:
                    src = safe_join(DST_BASE, item["master_rel"])
                    dst = safe_join(DST_BASE, item["rel"])
                    parent = os.path.dirname(dst)
                    if not os.path.isdir(parent):
                        os.makedirs(parent, mode=0o777, exist_ok=True)
                    tmp = os.path.join(parent, f".nas_reflink_{pid}_{os.path.basename(dst)}")
                    try:
                        rc = subprocess.run(
                            ["cp", "--reflink=always", "-f", src, tmp],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        ).returncode
                        if rc != 0:
                            if os.path.exists(tmp):
                                os.unlink(tmp)
                            fallback.append(item["rel"])
                            continue
                        os.chmod(tmp, 0o777)
                        os.utime(tmp, ns=(item["mtime_ns"], item["mtime_ns"]))
                        os.replace(tmp, dst)
                        cloned += 1
                        cloned_bytes += item["size"]
                    except Exception:
                        try:
                            if os.path.exists(tmp):
                                os.unlink(tmp)
                        except OSError:
                            pass
                        fallback.append(item["rel"])
                os.sync()
                send_json(conn, {
                    "cloned": cloned,
                    "cloned_bytes": cloned_bytes,
                    "fallback": fallback,
                })

            elif cmd == b"V":
                # 群晖本地全盘二次独立核验（逐文件存在/大小/零残留 + 随机 50 样本重读磁盘 blake2b-256）
                payload = recv_json(conn)
                folders = payload["folders"]
                expected = payload["expected"]  # {rel: [size, blake2b_hex]}

                found = {}
                temp_leftovers = []
                for folder in folders:
                    root = safe_join(DST_BASE, folder)
                    if not os.path.isdir(root):
                        continue
                    for cur, dnames, fnames in os.walk(root):
                        dnames[:] = [d for d in dnames if d != "@eaDir"]
                        for fn in fnames:
                            if fn == ".DS_Store":
                                continue
                            if fn.startswith(".nas_part_") or fn.startswith(".nas_reflink_"):
                                temp_leftovers.append(os.path.join(cur, fn))
                                continue
                            full = os.path.join(cur, fn)
                            rel = os.path.relpath(full, DST_BASE)
                            found[rel] = os.lstat(full).st_size

                missing = [k for k in expected if k not in found]
                size_mismatch = [k for k in expected if k in found and found[k] != expected[k][0]]

                keys = [k for k in expected if k in found]
                sample_n = min(50, len(keys))
                rng = random.Random()
                samples = rng.sample(keys, sample_n) if sample_n > 0 else []
                hash_fail = []
                for rel in samples:
                    full = safe_join(DST_BASE, rel)
                    if hash_existing(full).hex() != expected[rel][1]:
                        hash_fail.append(rel)

                passed = (
                    len(missing) == 0
                    and len(size_mismatch) == 0
                    and len(temp_leftovers) == 0
                    and len(hash_fail) == 0
                )
                send_json(conn, {
                    "pass": passed,
                    "expected_count": len(expected),
                    "found_count": len(found),
                    "missing_count": len(missing),
                    "missing_sample": missing[:10],
                    "size_mismatch_count": len(size_mismatch),
                    "temp_leftovers_count": len(temp_leftovers),
                    "sample_checked": len(samples),
                    "sample_hash_fail": hash_fail[:10],
                })
            else:
                break
    except EOFError:
        pass
    except Exception as e:
        sys.stderr.write(f"[nas_receiver worker {os.getpid()}] error: {e}\n")
        sys.stderr.flush()
    finally:
        try:
            conn.close()
        except Exception:
            pass


def main():
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((BIND_IP, PORT))
    actual_port = srv.getsockname()[1]
    srv.listen(64)
    srv.settimeout(IDLE_TIMEOUT_SEC)
    print(f"RECEIVER_READY {BIND_IP}:{actual_port}", flush=True)

    try:
        while True:
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                break
            pid = os.fork()
            if pid == 0:
                srv.close()
                handle_client(conn)
                os._exit(0)
            else:
                conn.close()
    finally:
        srv.close()
        # 退出时自动清理自身临时目录，防止群晖残留
        self_dir = os.path.dirname(os.path.abspath(__file__))
        if self_dir.startswith("/tmp/dopush_recv_"):
            shutil.rmtree(self_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
