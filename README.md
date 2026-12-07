# ⚡ dopush（归仓）

<p align="center">
  <img src="https://img.shields.io/badge/macOS-14%2B%20Apple%20Silicon-000000?style=flat-square&logo=apple" alt="macOS" />
  <img src="https://img.shields.io/badge/SwiftUI%20%2B%20Python-10GbE%20Engine-F05138?style=flat-square&logo=swift&logoColor=white" alt="SwiftUI + Python" />
  <img src="https://img.shields.io/badge/Synology-Btrfs%20Reflink%20Zero--Copy-007ACC?style=flat-square" alt="Btrfs Reflink" />
  <img src="https://img.shields.io/badge/Version-v1.0.2-10B981?style=flat-square" alt="Version" />
  <img src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" alt="MIT License" />
</p>

> **Wire-locked 10GbE macOS → Synology NAS high-speed transfer app & CLI** — kernel-level physical Ethernet socket binding (0 bytes leaked over Wi‑Fi), zero-wait parallel streaming, background `blake2b-256` Btrfs `cp --reflink=always` zero-copy deduplication, Thunderbolt NIC disconnect auto-resume, macOS xattr/Finder-tag/crtime preservation, and 4-stage verified move.
>
> **dopush（归仓）** 是专为大容量摄影原片/连拍数据从 macOS 本地 NVMe 回迁群晖 NAS 打造的原生 SwiftUI 双栏桌面应用与全局 CLI 命令：锁死物理有线网口、跑满磁盘阵列物理带宽、自动 Btrfs 零拷贝克隆去重，并在四重全盘核验 100% 通过后安全删源。

---

## 🎯 Why dopush? / 为什么不用 Finder 直接拖？

| 痛点对比 | macOS Finder SMB 拖拽 | ⚡ **dopush** |
|---|---|---|
| **路由走错网口** | 经常偷偷走 Wi‑Fi，万兆有线形同虚设 | 内核级 `sock.bind((wired_ip, 0))`，**0 字节漏走 Wi‑Fi** |
| **雷电网卡闪断** | 报错中断、目标留 `brokMACS` 灰色锁定残骸 | 自动暂停等待有线重连，恢复后**毫秒级断点续传** |
| **连拍/多份副本重复** | 同样文件重复传、白占双倍 NAS 空间 | 边传边算 `blake2b-256`，一致文件走 **Btrfs `cp --reflink=always` 秒级零拷贝** |
| **小文件随机 RTT 慢** | 数千个 `.xmp`/`.acr` 拖垮吞吐 | `> 256 KB` 4MB 流式并发，`<= 256 KB` **零 RTT 批量内联帧**秒清 |
| **移动删源风险** | 缺少端到端落盘哈希核验 | **四重关卡**（流式哈希 + Btrfs 克隆 + 群晖二次全检 + 源目录未变更）全过才删源 |

## 🏗️ Architecture / 零等待流水线架构

```mermaid
flowchart LR
    MAC["macOS Local NVMe\n(dopush.app / dopush CLI)"] -->|"1. Scan < 0.5s"| SPLIT{"Size & Dedup\nRouter"}
    SPLIT -->|"Master & Unique\n(>256KB, 4 Workers)"| TCP["Wire-Locked TCP\nsock.bind(wired_ip)"]
    SPLIT -->|"Small Files\n(<=256KB .xmp/.acr)"| INLINE["Zero-RTT Batch\nInline Frames"]
    SPLIT -->|"Same Name+Size\nBackground blake2b-256"| REF["Btrfs Zero-Copy\ncp --reflink=always"]
    TCP --> NAS["Synology NAS\nnas_receiver.py\n(256-bit One-Time Token)"]
    INLINE --> NAS
    REF --> NAS
    NAS --> VERIFY["4-Stage Audit + xattr/Tag/crtime Restore\n→ Safe Move Delete"]
```

## 🚀 Quick Start / 安装与配置

### 1. Build & Install / 一键编译安装
```bash
git clone https://github.com/taolar/dopush.git
cd dopush

# 编译、签名并安装 ~/Applications/dopush.app 与全局命令 ~/.local/bin/dopush
python3 scripts/build.py --install
```

### 2. Personal Config / 配置你的 NAS 参数（无需改源码）
创建 `~/.config/dopush/config.json`（同时被桌面 GUI 与 `dopush` CLI 自动读取）：
```json
{
  "nas_ip": "192.168.1.100",
  "ssh_host": "mynas",
  "nas_home": "/var/services/homes/admin",
  "smb_root": "/Volumes/home",
  "default_dest": "/Volumes/home/Photos",
  "local_cache_dir": "~/Pictures/StagingCache",
  "dest_presets": [
    {"id": "photos", "label": "Photos（照片库）", "path": "/Volumes/home/Photos"},
    {"id": "home", "label": "NAS 根目录", "path": "/Volumes/home"}
  ]
}
```
> 也支持通过环境变量 `DOPUSH_NAS_IP`、`DOPUSH_SSH_HOST`、`DOPUSH_NAS_HOME`、`DOPUSH_SMB_ROOT`、`DOPUSH_DEST` 或命令行参数随时覆盖。

### 3. CLI Usage / 常用终端命令
```bash
# 默认严格有线、4 进程并发、Btrfs 零拷贝、四重全检后安全删除本地原件
dopush /path/to/20261206-ShootA /path/to/20261207-ShootB

# 仅复制模式（保留本地原件）
dopush --copy /path/to/folder

# 指定目标目录与并发数（支持 1 / 2 / 4 / 6 / 8）
dopush --dest /Volumes/home/Videos -j 6 /path/to/folder

# 探测本机物理有线网卡速率与 NAS 连通性
dopush --probe-net
```

---

<p align="center">
  如果 dopush 帮你跑满了万兆有线、省下了大量 NAS 空间，欢迎点一颗 ⭐ <b>Star</b>！<br/>
  If dopush accelerates your macOS-to-Synology workflow, please consider giving it a ⭐ <b>Star</b>!
</p>
