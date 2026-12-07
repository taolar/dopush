import Foundation

/// 可选的用户本地配置（位于 ~/.config/dopush/config.json，位于 Git 仓库之外）
struct DoPushUserConfig: Codable, Sendable {
    struct PresetEntry: Codable, Sendable {
        let id: String
        let label: String
        let path: String
    }

    var nasIp: String?
    var sshHost: String?
    var nasHome: String?
    var smbRoot: String?
    var defaultDest: String?
    var localCacheDir: String?
    var localPresets: [PresetEntry]?
    var destPresets: [PresetEntry]?

    enum CodingKeys: String, CodingKey {
        case nasIp = "nas_ip"
        case sshHost = "ssh_host"
        case nasHome = "nas_home"
        case smbRoot = "smb_root"
        case defaultDest = "default_dest"
        case localCacheDir = "local_cache_dir"
        case localPresets = "local_presets"
        case destPresets = "dest_presets"
    }

    static let loaded: DoPushUserConfig = {
        let url = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/dopush/config.json")
        guard let data = try? Data(contentsOf: url),
              let cfg = try? JSONDecoder().decode(DoPushUserConfig.self, from: data) else {
            return DoPushUserConfig()
        }
        return cfg
    }()

    static func expandTilde(_ raw: String) -> URL {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        if raw == "~" { return URL(fileURLWithPath: home) }
        if raw.hasPrefix("~/") {
            return URL(fileURLWithPath: home + "/" + raw.dropFirst(2))
        }
        return URL(fileURLWithPath: raw)
    }
}

/// 物理有线网卡与 NAS 连通状态
struct NetworkProbe: Codable, Sendable, Equatable {
    var wiredOnline: Bool
    var iface: String
    var wiredIp: String
    var media: String
    var wifiIp: String
    var nasIp: String
    var nasReachable: Bool

    enum CodingKeys: String, CodingKey {
        case wiredOnline = "wired_online"
        case iface
        case wiredIp = "wired_ip"
        case media
        case wifiIp = "wifi_ip"
        case nasIp = "nas_ip"
        case nasReachable = "nas_reachable"
    }

    static let unknown = NetworkProbe(
        wiredOnline: false, iface: "", wiredIp: "", media: "",
        wifiIp: "", nasIp: DoPushUserConfig.loaded.nasIp ?? "192.168.1.100", nasReachable: false
    )
}

/// 左栏本地源文件夹条目
struct FolderItem: Identifiable, Hashable, Sendable {
    let id: String
    let url: URL
    var name: String { url.lastPathComponent }
    var sizeBytes: Int64? = nil
    var fileCount: Int? = nil
    var modDateText: String = ""

    init(url: URL, modDateText: String = "") {
        let std = url.standardizedFileURL
        self.id = std.path
        self.url = std
        self.modDateText = modDateText
    }
}

/// 右栏 NAS 目标目录单层条目（仅浅读取，严禁递归，保证毫秒级响应）
struct RemoteEntry: Identifiable, Hashable, Sendable {
    let id: String
    let name: String
    let path: String
    let isDirectory: Bool
    let modDateText: String
}

/// 归仓模式
enum TransferMode: String, CaseIterable, Identifiable, Sendable {
    case move = "move"
    case copy = "copy"

    var id: String { rawValue }
    var title: String {
        switch self {
        case .move: return "移动归仓（双重全检后删本地）"
        case .copy: return "仅复制（保留本地原件）"
        }
    }
}

/// 实时吞吐折线图采样点
struct SpeedPoint: Identifiable, Sendable {
    let id = UUID()
    let elapsedSec: Double
    let mbPerSec: Double
}

/// 归仓完成汇总
struct TransferSummary: Sendable {
    let totalFiles: Int
    let totalGB: Double
    let physGB: Double
    let reflinkFiles: Int
    let reflinkGB: Double
    let elapsedSec: Double
    let physAvgMBs: Double
    let equivMBs: Double
    let mode: String
    let deletedCount: Int
}

/// 左栏本地快捷位置
struct LocalPreset: Identifiable, Hashable, Sendable {
    let id: String
    let label: String
    let url: URL

    static var defaults: [LocalPreset] {
        if let custom = DoPushUserConfig.loaded.localPresets, !custom.isEmpty {
            return custom.map { LocalPreset(id: $0.id, label: $0.label, url: DoPushUserConfig.expandTilde($0.path)) }
        }
        let home = FileManager.default.homeDirectoryForCurrentUser
        return [
            LocalPreset(id: "cache", label: "StagingCache（默认暂存夹）", url: home.appendingPathComponent("Pictures/StagingCache")),
            LocalPreset(id: "pics", label: "图片 (~/Pictures)", url: home.appendingPathComponent("Pictures")),
            LocalPreset(id: "dl", label: "下载 (~/Downloads)", url: home.appendingPathComponent("Downloads")),
            LocalPreset(id: "desk", label: "桌面 (~/Desktop)", url: home.appendingPathComponent("Desktop")),
            LocalPreset(id: "home", label: "个人主目录 (~)", url: home),
        ]
    }
}

/// 右栏 NAS 目标目录快捷位置
struct DestPreset: Identifiable, Hashable, Sendable {
    let id: String
    let label: String
    let path: String

    static var defaults: [DestPreset] {
        if let custom = DoPushUserConfig.loaded.destPresets, !custom.isEmpty {
            return custom.map { DestPreset(id: $0.id, label: $0.label, path: $0.path) }
        }
        let root = DoPushUserConfig.loaded.smbRoot ?? "/Volumes/home"
        let dest = DoPushUserConfig.loaded.defaultDest ?? "\(root)/Photos"
        return [
            DestPreset(id: "photos", label: "Photos（默认照片库）", path: dest),
            DestPreset(id: "home", label: "NAS 根目录 (\(root))", path: root),
        ]
    }
}
