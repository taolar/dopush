import AppKit
import Foundation
import Observation

/// 归仓引擎总控：管理左右双栏目录浏览（FileZilla 风格）、网卡探测与 JSON Lines 实时传输驱动
@MainActor
@Observable
final class EngineRunner {
    static let defaultCacheDir: URL = {
        if let raw = DoPushUserConfig.loaded.localCacheDir, !raw.isEmpty {
            return DoPushUserConfig.expandTilde(raw)
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Pictures/StagingCache")
    }()
    static let nasSmbRoot = DoPushUserConfig.loaded.smbRoot ?? "/Volumes/home"

    // MARK: - 网络状态
    var netProbe: NetworkProbe = .unknown
    var isProbingNet: Bool = false

    // MARK: - 左栏：本地源浏览与待传选中集合
    var localBrowseURL: URL = EngineRunner.defaultCacheDir
    var localEntries: [FolderItem] = []
    var selectedSources: [FolderItem] = []

    // MARK: - 右栏：NAS 目标目录浏览
    var destPath: String = DoPushUserConfig.loaded.defaultDest ?? "/Volumes/home/Photos"
    var remoteEntries: [RemoteEntry] = []
    var isLoadingRemote: Bool = false
    var destFreeSpaceText: String = "读取中…"
    var remoteErrorText: String? = nil

    // MARK: - 归仓策略
    var mode: TransferMode = .move
    var workers: Int = 4
    var requireWired: Bool = true
    var enableReflink: Bool = true

    // MARK: - 运行时状态
    var isRunning: Bool = false
    var isWaitingForWired: Bool = false
    var currentStage: String = "idle"
    var statusMessage: String = "就绪：在左栏勾选本地源文件夹，在右栏打开目标 NAS 目录，点击「开始归仓」"
    var errorMessage: String? = nil

    var progressPercent: Double = 0
    var doneGB: Double = 0
    var totalGB: Double = 0
    var instMBs: Double = 0
    var avgMBs: Double = 0
    var equivMBs: Double = 0
    var reflinkGB: Double = 0
    var totalFiles: Int = 0
    var doneFiles: Int = 0
    var speedSeries: [SpeedPoint] = []
    var lastSummary: TransferSummary? = nil
    var logs: [String] = []

    private var activeProcess: Process? = nil
    private var probeTask: Task<Void, Never>? = nil

    var engineScriptPath: String {
        if let res = Bundle.main.resourceURL {
            let bundled = res.appendingPathComponent("engine/dopush_cli.py").path
            if FileManager.default.fileExists(atPath: bundled) {
                return bundled
            }
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Developer/dopush/Engine/dopush_cli.py").path
    }

    var selectedSourceNames: Set<String> {
        Set(selectedSources.map(\.name))
    }

    init() {
        navigateLocal(to: Self.defaultCacheDir, autoSelectChildren: true)
        Task { await refreshRemoteDir() }
        startNetworkMonitor()
    }

    // MARK: - 网卡探测
    func startNetworkMonitor() {
        probeTask?.cancel()
        probeTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                if !self.isRunning {
                    await self.refreshNetwork()
                }
                try? await Task.sleep(for: .seconds(3))
            }
        }
    }

    func refreshNetwork() async {
        guard !isProbingNet else { return }
        isProbingNet = true
        let script = engineScriptPath
        let result: NetworkProbe? = await Task.detached(priority: .utility) {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            p.arguments = [script, "--probe-net"]
            let pipe = Pipe()
            p.standardOutput = pipe
            p.standardError = Pipe()
            do {
                try p.run()
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                return try? JSONDecoder().decode(NetworkProbe.self, from: data)
            } catch {
                return nil
            }
        }.value
        if let result {
            self.netProbe = result
        }
        isProbingNet = false
    }

    // MARK: - 左栏：本地源目录浏览与勾选
    func navigateLocal(to url: URL, autoSelectChildren: Bool = false) {
        let std = url.standardizedFileURL
        localBrowseURL = std
        let fm = FileManager.default
        guard let urls = try? fm.contentsOfDirectory(
            at: std,
            includingPropertiesForKeys: [.isDirectoryKey, .contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else {
            localEntries = []
            return
        }

        let df = DateFormatter()
        df.dateFormat = "MM-dd HH:mm"

        let dirs = urls.compactMap { u -> FolderItem? in
            guard let rv = try? u.resourceValues(forKeys: [.isDirectoryKey, .contentModificationDateKey]),
                  rv.isDirectory == true else { return nil }
            let mt = rv.contentModificationDate.map { df.string(from: $0) } ?? ""
            return FolderItem(url: u, modDateText: mt)
        }.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }

        localEntries = dirs
        if autoSelectChildren && !dirs.isEmpty {
            addSelectedFolders(dirs.map(\.url))
        }
        for item in dirs {
            computeLocalFolderStats(item.id, url: item.url)
        }
    }

    func navigateLocalUp() {
        let parent = localBrowseURL.deletingLastPathComponent()
        if parent.path != localBrowseURL.path {
            navigateLocal(to: parent)
        }
    }

    func isSelected(_ id: String) -> Bool {
        selectedSources.contains { $0.id == id }
    }

    func toggleSelection(_ item: FolderItem) {
        if let idx = selectedSources.firstIndex(where: { $0.id == item.id }) {
            selectedSources.remove(at: idx)
        } else {
            selectedSources.append(item)
            if item.sizeBytes == nil {
                computeLocalFolderStats(item.id, url: item.url)
            }
        }
    }

    func addSelectedFolders(_ urls: [URL]) {
        let fm = FileManager.default
        var existing = Set(selectedSources.map(\.id))
        var newlyAdded: [FolderItem] = []
        for u in urls {
            let std = u.standardizedFileURL
            var isDir: ObjCBool = false
            if fm.fileExists(atPath: std.path, isDirectory: &isDir), isDir.boolValue {
                if !existing.contains(std.path) {
                    let item = FolderItem(url: std)
                    selectedSources.append(item)
                    existing.insert(item.id)
                    newlyAdded.append(item)
                }
            }
        }
        for item in newlyAdded {
            computeLocalFolderStats(item.id, url: item.url)
        }
    }

    func clearSelectedSources() {
        selectedSources.removeAll()
    }

    func pickSourceFolders() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.prompt = "加入待归仓"
        panel.directoryURL = localBrowseURL
        if panel.runModal() == .OK {
            addSelectedFolders(panel.urls)
            if let first = panel.urls.first {
                navigateLocal(to: first.deletingLastPathComponent())
            }
        }
    }

    nonisolated private static func scanFolderSizeSync(_ url: URL) -> (Int, Int64) {
        var count = 0
        var total: Int64 = 0
        if let en = FileManager.default.enumerator(
            at: url,
            includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
            options: [.skipsHiddenFiles]
        ) {
            for case let f as URL in en {
                if let rv = try? f.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey]),
                   rv.isRegularFile == true {
                    count += 1
                    total += Int64(rv.fileSize ?? 0)
                }
            }
        }
        return (count, total)
    }

    private func computeLocalFolderStats(_ id: String, url: URL) {
        Task.detached(priority: .utility) { [weak self] in
            let (count, total) = Self.scanFolderSizeSync(url)
            await MainActor.run { [weak self] in
                guard let self else { return }
                if let idx = self.localEntries.firstIndex(where: { $0.id == id }) {
                    self.localEntries[idx].fileCount = count
                    self.localEntries[idx].sizeBytes = total
                }
                if let idx = self.selectedSources.firstIndex(where: { $0.id == id }) {
                    self.selectedSources[idx].fileCount = count
                    self.selectedSources[idx].sizeBytes = total
                }
            }
        }
    }

    // MARK: - 右栏：NAS 目标目录单层极速浏览（严禁递归）
    func navigateRemote(to path: String) {
        destPath = URL(fileURLWithPath: path).standardizedFileURL.path
        Task { await refreshRemoteDir() }
    }

    func navigateRemoteUp() {
        let std = URL(fileURLWithPath: destPath).standardizedFileURL
        guard std.path != Self.nasSmbRoot && std.path.hasPrefix(Self.nasSmbRoot + "/") else { return }
        destPath = std.deletingLastPathComponent().path
        Task { await refreshRemoteDir() }
    }

    func pickDestinationFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = "设为目标目录"
        panel.directoryURL = URL(fileURLWithPath: destPath)
        if panel.runModal() == .OK, let u = panel.url {
            navigateRemote(to: u.path)
        }
    }

    func createRemoteSubfolder(named rawName: String) {
        let name = rawName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !name.contains("/") else { return }
        let target = URL(fileURLWithPath: destPath).appendingPathComponent(name)
        do {
            try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)
            navigateRemote(to: target.path)
        } catch {
            remoteErrorText = "新建文件夹失败：\(error.localizedDescription)"
        }
    }

    private struct NasListPayload: Codable {
        struct Entry: Codable {
            let name: String
            let is_dir: Bool
            let mtime: Double
        }
        let ok: Bool
        let free_bytes: Int64
        let entries: [Entry]
    }

    nonisolated private static func listRemoteShallowSync(path: String, scriptPath: String) -> (entries: [RemoteEntry], freeBytes: Int64?, error: String?) {
        let fm = FileManager.default
        let df = DateFormatter()
        df.dateFormat = "yyyy-MM-dd HH:mm"

        // 优先直接浅读已挂载 SMB 一层属性（毫秒级，不递归）
        var isDir: ObjCBool = false
        if fm.fileExists(atPath: path, isDirectory: &isDir), isDir.boolValue {
            let dirURL = URL(fileURLWithPath: path)
            let freeB = (try? dirURL.resourceValues(forKeys: [.volumeAvailableCapacityKey]).volumeAvailableCapacity).map { Int64($0) }
            if let urls = try? fm.contentsOfDirectory(
                at: dirURL,
                includingPropertiesForKeys: [.isDirectoryKey, .contentModificationDateKey],
                options: [.skipsHiddenFiles]
            ) {
                let items: [RemoteEntry] = urls.compactMap { u in
                    let name = u.lastPathComponent
                    if name == "@eaDir" || name.hasPrefix(".") { return nil }
                    let rv = try? u.resourceValues(forKeys: [.isDirectoryKey, .contentModificationDateKey])
                    let isD = rv?.isDirectory ?? false
                    let mt = rv?.contentModificationDate.map { df.string(from: $0) } ?? ""
                    return RemoteEntry(id: u.path, name: name, path: u.path, isDirectory: isD, modDateText: mt)
                }.sorted {
                    if $0.isDirectory != $1.isDirectory { return $0.isDirectory }
                    return $0.name.localizedStandardCompare($1.name) == .orderedDescending
                }
                return (items, freeB, nil)
            }
        }

        // 若 SMB 未挂载，兜底通过有线 SSH 浅列群晖目录
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        p.arguments = [scriptPath, "--list-nas", path]
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = Pipe()
        do {
            try p.run()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            if let decoded = try? JSONDecoder().decode(NasListPayload.self, from: data), decoded.ok {
                let items = decoded.entries.map { e in
                    let full = URL(fileURLWithPath: path).appendingPathComponent(e.name).path
                    let mt = df.string(from: Date(timeIntervalSince1970: e.mtime))
                    return RemoteEntry(id: full, name: e.name, path: full, isDirectory: e.is_dir, modDateText: mt)
                }.sorted {
                    if $0.isDirectory != $1.isDirectory { return $0.isDirectory }
                    return $0.name.localizedStandardCompare($1.name) == .orderedDescending
                }
                return (items, decoded.free_bytes, nil)
            }
            return ([], nil, "无法读取 NAS 目录，请确认已挂载或有线连接正常")
        } catch {
            return ([], nil, error.localizedDescription)
        }
    }

    func refreshRemoteDir() async {
        isLoadingRemote = true
        remoteErrorText = nil
        let target = destPath
        let script = engineScriptPath
        let res = await Task.detached(priority: .utility) {
            Self.listRemoteShallowSync(path: target, scriptPath: script)
        }.value
        self.remoteEntries = res.entries
        self.remoteErrorText = res.error
        if let freeB = res.freeBytes {
            let tb = Double(freeB) / 1e12
            if tb >= 1.0 {
                self.destFreeSpaceText = String(format: "NAS 可用 %.2f TB", tb)
            } else {
                self.destFreeSpaceText = String(format: "NAS 可用 %.1f GB", Double(freeB) / 1e9)
            }
        } else {
            self.destFreeSpaceText = "可用空间未知"
        }
        isLoadingRemote = false
    }

    // MARK: - 启动与取消归仓
    func startTransfer() {
        let selectedURLs = selectedSources.map(\.url)
        guard !selectedURLs.isEmpty else {
            errorMessage = "请先在左栏勾选或拖入至少一个待归仓的文件夹。"
            return
        }
        if requireWired && (!netProbe.wiredOnline || !netProbe.nasReachable) {
            errorMessage = "当前未检测到可用的万兆有线网口，请插好或重插雷电万兆网卡后点「刷新链路」。"
            return
        }

        isRunning = true
        isWaitingForWired = false
        errorMessage = nil
        lastSummary = nil
        currentStage = "starting"
        statusMessage = "正在初始化万兆有线归仓引擎…"
        progressPercent = 0
        doneGB = 0
        totalGB = 0
        instMBs = 0
        avgMBs = 0
        equivMBs = 0
        reflinkGB = 0
        totalFiles = 0
        doneFiles = 0
        speedSeries = []
        logs = []

        var args = [engineScriptPath, "--json-events", "--dest", destPath, "-j", "\(workers)", "--wait-wired-sec", "0"]
        if mode == .copy { args.append("--copy") }
        if !requireWired { args.append("--allow-wifi") }
        if !enableReflink { args.append("--no-reflink") }
        args.append(contentsOf: selectedURLs.map(\.path))

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = args
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        self.activeProcess = proc

        let outHandle = outPipe.fileHandleForReading
        let errHandle = errPipe.fileHandleForReading

        Task.detached(priority: .userInitiated) { [weak self] in
            do {
                try proc.run()
            } catch {
                await MainActor.run { [weak self] in
                    self?.isRunning = false
                    self?.errorMessage = "启动传输引擎失败：\(error.localizedDescription)"
                }
                return
            }

            var lineBuf = Data()
            while true {
                let chunk = outHandle.availableData
                if chunk.isEmpty { break }
                lineBuf.append(chunk)
                while let nlRange = lineBuf.range(of: Data([0x0A])) {
                    let lineData = lineBuf.subdata(in: lineBuf.startIndex..<nlRange.lowerBound)
                    lineBuf.removeSubrange(lineBuf.startIndex..<nlRange.upperBound)
                    if let lineStr = String(data: lineData, encoding: .utf8), !lineStr.isEmpty {
                        await MainActor.run { [weak self] in
                            self?.handleEventLine(lineStr)
                        }
                    }
                }
            }

            let errData = errHandle.readDataToEndOfFile()
            proc.waitUntilExit()
            let exitCode = proc.terminationStatus
            let errText = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

            await MainActor.run { [weak self] in
                guard let self else { return }
                self.activeProcess = nil
                self.isRunning = false
                self.isWaitingForWired = false
                if exitCode != 0 && self.errorMessage == nil {
                    self.errorMessage = errText.isEmpty ? "归仓进程异常退出 (code \(exitCode))" : errText
                }
                if self.lastSummary != nil {
                    if self.mode == .move {
                        let deleted = Set(selectedURLs.map(\.path))
                        self.selectedSources.removeAll { deleted.contains($0.id) }
                    }
                    // 传输完成后自动刷新左右双栏视图，一眼看到归仓结果
                    self.navigateLocal(to: self.localBrowseURL)
                    Task { await self.refreshRemoteDir() }
                }
            }
        }
    }

    func cancelTransfer() {
        if let proc = activeProcess, proc.isRunning {
            proc.terminate()
            appendLog("已发送安全取消信号，正在清理远端会话并保留本机全部原件…")
        }
    }

    private func handleEventLine(_ line: String) {
        guard let data = line.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let event = obj["event"] as? String else {
            return
        }

        switch event {
        case "stage":
            isWaitingForWired = false
            let st = obj["stage"] as? String ?? ""
            currentStage = st
            switch st {
            case "reflink": progressPercent = max(progressPercent, 99.3)
            case "metadata": progressPercent = max(progressPercent, 99.6)
            case "verify": progressPercent = max(progressPercent, 99.8)
            case "cleanup": progressPercent = max(progressPercent, 99.9)
            default: break
            }
            if let msg = obj["message"] as? String {
                statusMessage = msg
                appendLog(msg)
            }
        case "plan":
            totalFiles = obj["total_files"] as? Int ?? 0
            totalGB = obj["total_gb"] as? Double ?? 0
            reflinkGB = obj["candidate_clone_gb"] as? Double ?? 0
            appendLog("计划：\(totalFiles) 个文件（逻辑 \(String(format: "%.2f", totalGB)) GB），候选零拷贝 \(String(format: "%.2f", reflinkGB)) GB")
        case "progress":
            let elapsed = obj["elapsed_s"] as? Double ?? 0
            let inst = obj["inst_mb_s"] as? Double ?? 0
            let avg = obj["avg_mb_s"] as? Double ?? 0
            progressPercent = obj["percent"] as? Double ?? 0
            doneGB = obj["done_gb"] as? Double ?? 0
            doneFiles = obj["done_files"] as? Int ?? 0
            instMBs = inst
            avgMBs = avg
            speedSeries.append(SpeedPoint(elapsedSec: elapsed, mbPerSec: inst))
            if speedSeries.count > 180 {
                speedSeries.removeFirst(speedSeries.count - 180)
            }
        case "net_wait":
            isWaitingForWired = true
            if let msg = obj["message"] as? String {
                statusMessage = msg
                appendLog("⚠ " + msg)
            }
        case "error":
            let msg = obj["message"] as? String ?? "未知错误"
            currentStage = "stopped"
            errorMessage = msg
            statusMessage = "已停止：" + msg
            appendLog("✖ " + msg)
        case "done":
            progressPercent = 100
            currentStage = "done"
            let tFiles = obj["total_files"] as? Int ?? totalFiles
            let tGB = obj["total_gb"] as? Double ?? totalGB
            let pGB = obj["phys_gb"] as? Double ?? doneGB
            let rFiles = obj["reflink_files"] as? Int ?? 0
            let rGB = obj["reflink_gb"] as? Double ?? 0
            let elap = obj["elapsed_s"] as? Double ?? 0
            let pAvg = obj["phys_avg_mb_s"] as? Double ?? avgMBs
            let eq = obj["equiv_mb_s"] as? Double ?? pAvg
            let m = obj["mode"] as? String ?? mode.rawValue
            let del = (obj["deleted_sources"] as? [String])?.count ?? 0
            reflinkGB = rGB
            equivMBs = eq
            avgMBs = pAvg
            doneGB = tGB
            lastSummary = TransferSummary(
                totalFiles: tFiles, totalGB: tGB, physGB: pGB,
                reflinkFiles: rFiles, reflinkGB: rGB,
                elapsedSec: elap, physAvgMBs: pAvg, equivMBs: eq,
                mode: m, deletedCount: del
            )
            statusMessage = "✔ 归仓完成！共 \(tFiles) 文件（\(String(format: "%.2f", tGB)) GB），实传均值 \(String(format: "%.1f", pAvg)) MB/s，等效 \(String(format: "%.1f", eq)) MB/s"
            appendLog(statusMessage)
        default:
            break
        }
    }

    private func appendLog(_ text: String) {
        let df = DateFormatter()
        df.dateFormat = "HH:mm:ss"
        logs.append("[\(df.string(from: Date()))] \(text)")
        if logs.count > 80 {
            logs.removeFirst(logs.count - 80)
        }
    }
}
