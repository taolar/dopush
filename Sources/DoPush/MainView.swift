import SwiftUI
import UniformTypeIdentifiers

struct MainView: View {
    @Bindable var runner: EngineRunner
    @State private var isDropTargeted = false
    @State private var showNewFolderAlert = false
    @State private var newFolderName = ""

    var body: some View {
        VStack(spacing: 12) {
            // 1. 顶部：硬件有线链路状态栏（全宽上下）
            networkBanner

            // 2. 中部核心：FileZilla 式左右双栏（左：本地源文件夹 ➔ 右：NAS 目标文件夹）
            dualPaneFileBrowser
                .frame(minHeight: 230, maxHeight: .infinity)

            // 3. 下方：归仓策略平铺栏（全宽上下）
            configSection

            // 4. 再往下：实时吞吐仪表盘 + 折线图 + 进度条（全宽上下）
            telemetrySection

            // 5. 底部：简要日志与开始/取消主按钮（全宽上下）
            footerBar
        }
        .padding(16)
        .frame(minWidth: 860, minHeight: 620)
        .alert("在当前 NAS 目录新建子文件夹", isPresented: $showNewFolderAlert) {
            TextField("例如：20261206-新场次", text: $newFolderName)
            Button("取消", role: .cancel) { newFolderName = "" }
            Button("创建并进入") {
                runner.createRemoteSubfolder(named: newFolderName)
                newFolderName = ""
            }
        }
    }

    // MARK: - 1. 顶部有线链路状态栏
    private var networkBanner: some View {
        HStack(spacing: 10) {
            Circle()
                .fill(statusDotColor)
                .frame(width: 10, height: 10)

            VStack(alignment: .leading, spacing: 1) {
                Text(networkTitle)
                    .font(.system(size: 13, weight: .semibold))
                Text(networkSubtitle)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
            }

            Spacer()

            Button {
                Task { await runner.refreshNetwork() }
            } label: {
                Label("刷新链路", systemImage: "arrow.clockwise")
                    .font(.system(size: 12))
            }
            .disabled(runner.isRunning || runner.isProbingNet)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 9))
        .overlay(
            RoundedRectangle(cornerRadius: 9)
                .stroke(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    private var statusDotColor: Color {
        if runner.isWaitingForWired { return .orange }
        if runner.netProbe.wiredOnline && runner.netProbe.nasReachable { return .green }
        return .orange
    }

    private var networkTitle: String {
        if runner.isWaitingForWired {
            return "有线网口已断开 — 等待重插网卡自动续传"
        }
        if runner.netProbe.wiredOnline && runner.netProbe.nasReachable {
            return "物理有线已就绪 · \(runner.netProbe.iface) (\(runner.netProbe.wiredIp))"
        }
        if runner.netProbe.wiredOnline {
            return "检测到有线网口 \(runner.netProbe.iface)，但群晖 \(runner.netProbe.nasIp) 暂不可达"
        }
        return "未检测到物理有线网卡（请插好或重插雷电万兆网卡）"
    }

    private var networkSubtitle: String {
        if runner.netProbe.wiredOnline {
            return "\(runner.netProbe.media) ↔ 群晖 \(runner.netProbe.nasIp) · 零 AI 额度消耗"
        }
        let wifi = runner.netProbe.wifiIp.isEmpty ? "无" : runner.netProbe.wifiIp
        return "当前仅 Wi-Fi (\(wifi)) 在线 · 开启「严格有线」时绝不走 Wi-Fi"
    }

    // MARK: - 2. FileZilla 式左右双栏文件浏览器
    private var dualPaneFileBrowser: some View {
        HStack(spacing: 10) {
            localSourcePane
                .frame(maxWidth: .infinity, maxHeight: .infinity)

            // 中间传输方向指示柱
            VStack(spacing: 6) {
                Spacer()
                Image(systemName: "arrow.right.circle.fill")
                    .font(.system(size: 20))
                    .foregroundStyle(runner.selectedSources.isEmpty ? Color.secondary.opacity(0.45) : Color.accentColor)
                Text(runner.mode == .move ? "移动" : "复制")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(.secondary)
                Spacer()
            }
            .frame(width: 28)

            remoteDestPane
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    // MARK: - 左栏：本地源文件夹浏览器
    private var localSourcePane: some View {
        VStack(spacing: 0) {
            // 顶部标题与快捷导航
            HStack(spacing: 6) {
                Label("本地源文件夹", systemImage: "laptopcomputer")
                    .font(.system(size: 12, weight: .semibold))

                Spacer()

                Menu {
                    ForEach(LocalPreset.defaults) { p in
                        Button(p.label) { runner.navigateLocal(to: p.url) }
                    }
                } label: {
                    Image(systemName: "bookmark")
                        .font(.system(size: 11))
                }
                .menuStyle(.borderlessButton)
                .frame(width: 24)
                .help("常用本地目录")
                .disabled(runner.isRunning)

                Button { runner.navigateLocalUp() } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 11))
                }
                .buttonStyle(.borderless)
                .help("返回上一级目录")
                .disabled(runner.isRunning)

                Button { runner.navigateLocal(to: runner.localBrowseURL) } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11))
                }
                .buttonStyle(.borderless)
                .help("刷新当前目录")
                .disabled(runner.isRunning)

                Button("添加…") { runner.pickSourceFolders() }
                    .font(.system(size: 11))
                    .controlSize(.small)
                    .disabled(runner.isRunning)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(Color(nsColor: .controlBackgroundColor))

            // 路径栏
            HStack(spacing: 4) {
                Text(runner.localBrowseURL.path)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.head)
                Spacer()
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .background(Color(nsColor: .textBackgroundColor).opacity(0.6))

            Divider()

            // 目录列表（支持外部拖入）
            if runner.localEntries.isEmpty {
                VStack(spacing: 6) {
                    Spacer()
                    Image(systemName: "folder.badge.plus")
                        .font(.system(size: 22))
                        .foregroundStyle(.secondary)
                    Text("当前目录无子文件夹")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                    Text("可点上方 ↑ / 书签切换目录，或直接从 Finder 拖入")
                        .font(.system(size: 11))
                        .foregroundStyle(.tertiary)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 2) {
                        ForEach(runner.localEntries) { item in
                            let checked = runner.isSelected(item.id)
                            HStack(spacing: 8) {
                                Toggle("", isOn: Binding(
                                    get: { checked },
                                    set: { _ in runner.toggleSelection(item) }
                                ))
                                .labelsHidden()
                                .disabled(runner.isRunning)

                                Image(systemName: "folder.fill")
                                    .foregroundStyle(.blue)
                                    .font(.system(size: 13))

                                Text(item.name)
                                    .font(.system(size: 12, weight: checked ? .semibold : .regular))
                                    .lineLimit(1)
                                    .truncationMode(.middle)

                                Spacer()

                                if let bytes = item.sizeBytes, let cnt = item.fileCount {
                                    Text("\(formatBytes(bytes)) · \(cnt)")
                                        .font(.system(size: 10, design: .monospaced))
                                        .foregroundStyle(.secondary)
                                } else {
                                    Text(item.modDateText)
                                        .font(.system(size: 10, design: .monospaced))
                                        .foregroundStyle(.tertiary)
                                }

                                Button {
                                    runner.navigateLocal(to: item.url)
                                } label: {
                                    Image(systemName: "chevron.right")
                                        .font(.system(size: 10, weight: .semibold))
                                        .foregroundStyle(.secondary)
                                }
                                .buttonStyle(.plain)
                                .help("进入该文件夹浏览")
                                .disabled(runner.isRunning)
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 5)
                            .background(checked ? Color.accentColor.opacity(0.11) : Color.clear)
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                            .contentShape(Rectangle())
                            .onTapGesture(count: 2) {
                                if !runner.isRunning {
                                    runner.navigateLocal(to: item.url)
                                }
                            }
                            .onTapGesture(count: 1) {
                                if !runner.isRunning {
                                    runner.toggleSelection(item)
                                }
                            }
                        }
                    }
                    .padding(6)
                }
            }

            Divider()

            // 左栏底部已选汇总条
            HStack(spacing: 8) {
                let totalSelBytes = runner.selectedSources.compactMap(\.sizeBytes).reduce(0, +)
                if runner.selectedSources.isEmpty {
                    Text("未勾选待传文件夹")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                } else {
                    Text("已选 \(runner.selectedSources.count) 个文件夹" + (totalSelBytes > 0 ? "（\(formatBytes(totalSelBytes))）" : ""))
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.blue)
                }
                Spacer()
                if !runner.selectedSources.isEmpty {
                    Button("清空已选") { runner.clearSelectedSources() }
                        .font(.system(size: 11))
                        .buttonStyle(.borderless)
                        .disabled(runner.isRunning)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(Color(nsColor: .controlBackgroundColor))
        }
        .background(Color(nsColor: .textBackgroundColor).opacity(0.45))
        .clipShape(RoundedRectangle(cornerRadius: 9))
        .overlay(
            RoundedRectangle(cornerRadius: 9)
                .stroke(isDropTargeted ? Color.accentColor : Color.primary.opacity(0.10), lineWidth: isDropTargeted ? 2 : 1)
        )
        .onDrop(of: [.fileURL], isTargeted: $isDropTargeted) { providers in
            handleDrop(providers)
        }
    }

    // MARK: - 右栏：NAS 目标文件夹浏览器
    private var remoteDestPane: some View {
        VStack(spacing: 0) {
            // 顶部标题与快捷导航
            HStack(spacing: 6) {
                Label("NAS 目标文件夹", systemImage: "externaldrive.connected.to.line.below")
                    .font(.system(size: 12, weight: .semibold))

                Spacer()

                Menu {
                    ForEach(DestPreset.defaults) { p in
                        Button(p.label) { runner.navigateRemote(to: p.path) }
                    }
                } label: {
                    Image(systemName: "bookmark")
                        .font(.system(size: 11))
                }
                .menuStyle(.borderlessButton)
                .frame(width: 24)
                .help("常用 NAS 目录")
                .disabled(runner.isRunning)

                Button { runner.navigateRemoteUp() } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 11))
                }
                .buttonStyle(.borderless)
                .help("返回上一级 NAS 目录")
                .disabled(runner.isRunning || runner.destPath == EngineRunner.nasSmbRoot)

                Button { showNewFolderAlert = true } label: {
                    Image(systemName: "folder.badge.plus")
                        .font(.system(size: 11))
                }
                .buttonStyle(.borderless)
                .help("在当前目标目录新建子文件夹")
                .disabled(runner.isRunning)

                Button { Task { await runner.refreshRemoteDir() } } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11))
                }
                .buttonStyle(.borderless)
                .help("刷新 NAS 目录")
                .disabled(runner.isRunning || runner.isLoadingRemote)

                Button("选择…") { runner.pickDestinationFolder() }
                    .font(.system(size: 11))
                    .controlSize(.small)
                    .disabled(runner.isRunning)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(Color(nsColor: .controlBackgroundColor))

            // 目标路径栏
            HStack(spacing: 4) {
                Text(runner.destPath)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.head)
                Spacer()
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .background(Color(nsColor: .textBackgroundColor).opacity(0.6))

            Divider()

            // 右栏目录列表
            if runner.isLoadingRemote && runner.remoteEntries.isEmpty {
                VStack {
                    Spacer()
                    ProgressView("正在读取 NAS 目录…")
                        .controlSize(.small)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let err = runner.remoteErrorText, runner.remoteEntries.isEmpty {
                VStack(spacing: 6) {
                    Spacer()
                    Image(systemName: "exclamationmark.triangle")
                        .foregroundStyle(.orange)
                    Text(err)
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 12)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if runner.remoteEntries.isEmpty {
                VStack(spacing: 6) {
                    Spacer()
                    Text("当前 NAS 目标目录为空")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                let selNames = runner.selectedSourceNames
                ScrollView {
                    LazyVStack(spacing: 2) {
                        ForEach(runner.remoteEntries) { entry in
                            let willMerge = entry.isDirectory && selNames.contains(entry.name)
                            HStack(spacing: 8) {
                                Image(systemName: entry.isDirectory ? "folder.fill" : "doc")
                                    .foregroundStyle(entry.isDirectory ? Color.teal : Color.secondary)
                                    .font(.system(size: 13))

                                Text(entry.name)
                                    .font(.system(size: 12))
                                    .lineLimit(1)
                                    .truncationMode(.middle)

                                if willMerge {
                                    Text("同名·将增量续传")
                                        .font(.system(size: 10, weight: .medium))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(Color.orange.opacity(0.18))
                                        .foregroundStyle(.orange)
                                        .clipShape(RoundedRectangle(cornerRadius: 4))
                                }

                                Spacer()

                                Text(entry.modDateText)
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.tertiary)

                                if entry.isDirectory {
                                    Button {
                                        runner.navigateRemote(to: entry.path)
                                    } label: {
                                        Image(systemName: "chevron.right")
                                            .font(.system(size: 10, weight: .semibold))
                                            .foregroundStyle(.secondary)
                                    }
                                    .buttonStyle(.plain)
                                    .help("双击或点击进入此目标目录")
                                    .disabled(runner.isRunning)
                                }
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 5)
                            .background(willMerge ? Color.orange.opacity(0.06) : Color.clear)
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                            .contentShape(Rectangle())
                            .onTapGesture(count: 2) {
                                if !runner.isRunning && entry.isDirectory {
                                    runner.navigateRemote(to: entry.path)
                                }
                            }
                        }
                    }
                    .padding(6)
                }
            }

            Divider()

            // 右栏底部剩余空间状态条
            HStack {
                Text("共 \(runner.remoteEntries.count) 项 · 双击文件夹可进入子目录")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                Spacer()
                Text(runner.destFreeSpaceText)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.teal)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(Color(nsColor: .controlBackgroundColor))
        }
        .background(Color(nsColor: .textBackgroundColor).opacity(0.45))
        .clipShape(RoundedRectangle(cornerRadius: 9))
        .overlay(
            RoundedRectangle(cornerRadius: 9)
                .stroke(Color.primary.opacity(0.10), lineWidth: 1)
        )
    }

    // MARK: - 3. 策略配置平铺栏（上下全宽）
    private var configSection: some View {
        VStack(spacing: 8) {
            HStack(spacing: 14) {
                Text("归仓模式")
                    .font(.system(size: 12, weight: .medium))
                    .frame(width: 58, alignment: .leading)

                Picker("", selection: $runner.mode) {
                    ForEach(TransferMode.allCases) { m in
                        Text(m.title).tag(m)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .disabled(runner.isRunning)

                Picker("并发", selection: $runner.workers) {
                    Text("1 进程").tag(1)
                    Text("2 进程").tag(2)
                    Text("4 进程（推荐）").tag(4)
                    Text("6 进程").tag(6)
                    Text("8 进程").tag(8)
                }
                .frame(width: 155)
                .disabled(runner.isRunning)
            }

            HStack(spacing: 20) {
                Toggle("严格仅走物理有线网线（掉线自动等待续传，绝不切 Wi-Fi）", isOn: $runner.requireWired)
                    .font(.system(size: 12))
                    .disabled(runner.isRunning)
                Spacer()
                Toggle("Btrfs 零拷贝去重", isOn: $runner.enableReflink)
                    .font(.system(size: 12))
                    .disabled(runner.isRunning)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 9))
        .overlay(
            RoundedRectangle(cornerRadius: 9)
                .stroke(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    // MARK: - 4. 实时吞吐仪表盘与折线图（上下全宽）
    private var telemetrySection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                kpiBox(
                    title: "实时 / 均值速率",
                    value: String(format: "%.1f MB/s", runner.isRunning ? runner.instMBs : runner.avgMBs),
                    sub: String(format: "均值 %.1f MB/s", runner.avgMBs),
                    accent: .blue
                )
                kpiBox(
                    title: "已处理进度",
                    value: String(format: "%.2f GB", runner.doneGB),
                    sub: String(format: "总计 %.2f GB · %d 件", runner.totalGB, runner.totalFiles),
                    accent: .primary
                )
                kpiBox(
                    title: "Btrfs 零拷贝省下",
                    value: String(format: "%.2f GB", runner.reflinkGB),
                    sub: runner.enableReflink ? "0 字节额外 NAS 占用" : "已关闭去重",
                    accent: .green
                )
                kpiBox(
                    title: "等效总吞吐",
                    value: runner.equivMBs > 0
                        ? String(format: "%.1f MB/s", runner.equivMBs)
                        : String(format: "%.1f%%", runner.progressPercent),
                    sub: stageLabel(runner.currentStage),
                    accent: .teal
                )
            }

            SpeedChartView(points: runner.speedSeries, avgMBs: runner.avgMBs)
                .frame(height: 98)
                .background(Color(nsColor: .textBackgroundColor).opacity(0.55))
                .clipShape(RoundedRectangle(cornerRadius: 8))
                .overlay(
                    RoundedRectangle(cornerRadius: 8)
                        .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                )

            // 醒目完成/停止横幅标识
            if !runner.isRunning, let summary = runner.lastSummary {
                HStack(spacing: 10) {
                    Image(systemName: "checkmark.seal.fill")
                        .font(.system(size: 18))
                        .foregroundStyle(.green)
                    VStack(alignment: .leading, spacing: 1) {
                        Text("归仓已完成 · 已停止运行（全部校验 PASS）")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(.green)
                        Text(
                            String(
                                format: "共 %d 件 / %.2f GB · 耗时 %.1fs · 实传 %.1f MB/s · 等效 %.1f MB/s · %@",
                                summary.totalFiles, summary.totalGB, summary.elapsedSec,
                                summary.physAvgMBs, summary.equivMBs,
                                summary.mode == "move" ? "本机原件已安全删除" : "已保留本机原件"
                            )
                        )
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("在 Finder 查看") {
                        NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: runner.destPath)
                    }
                    .font(.system(size: 11))
                    .controlSize(.small)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(Color.green.opacity(0.11))
                .clipShape(RoundedRectangle(cornerRadius: 8))
                .overlay(
                    RoundedRectangle(cornerRadius: 8)
                        .stroke(Color.green.opacity(0.35), lineWidth: 1)
                )
            } else if !runner.isRunning, let err = runner.errorMessage {
                HStack(spacing: 8) {
                    Image(systemName: "stop.circle.fill")
                        .font(.system(size: 16))
                        .foregroundStyle(.red)
                    Text("已停止：\(err)")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.red)
                        .lineLimit(2)
                    Spacer()
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(Color.red.opacity(0.10))
                .clipShape(RoundedRectangle(cornerRadius: 8))
                .overlay(
                    RoundedRectangle(cornerRadius: 8)
                        .stroke(Color.red.opacity(0.30), lineWidth: 1)
                )
            }

            VStack(alignment: .leading, spacing: 3) {
                ProgressView(value: runner.progressPercent, total: 100)
                    .progressViewStyle(.linear)
                    .tint(runner.lastSummary != nil && !runner.isRunning ? .green : .accentColor)

                Text(runner.statusMessage)
                    .font(.system(size: 12))
                    .foregroundStyle(runner.isWaitingForWired ? .orange : .secondary)
                    .lineLimit(1)
            }
        }
    }

    private func kpiBox(title: String, value: String, sub: String, accent: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
            Text(value)
                .font(.system(size: 15, weight: .semibold, design: .monospaced))
                .foregroundStyle(accent)
            Text(sub)
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(.secondary)
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    // MARK: - 5. 底部操作栏（上下全宽）
    private var footerBar: some View {
        HStack {
            if let lastLog = runner.logs.last {
                Text(lastLog)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            Spacer()
            if runner.isRunning {
                Button(role: .destructive) {
                    runner.cancelTransfer()
                } label: {
                    Text("安全取消（保留原件）")
                        .frame(minWidth: 140)
                }
            } else {
                Button {
                    runner.startTransfer()
                } label: {
                    Label(runner.mode == .move ? "开始万兆移动归仓" : "开始万兆极速复制", systemImage: "bolt.horizontal.fill")
                        .frame(minWidth: 170)
                }
                .buttonStyle(.borderedProminent)
                .disabled(runner.selectedSources.isEmpty)
            }
        }
    }

    private func handleDrop(_ providers: [NSItemProvider]) -> Bool {
        guard !runner.isRunning else { return false }
        var handled = false
        for p in providers {
            if p.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
                handled = true
                p.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                    if let data = item as? Data,
                       let url = URL(dataRepresentation: data, relativeTo: nil) {
                        Task { @MainActor in
                            runner.addSelectedFolders([url])
                            runner.navigateLocal(to: url.deletingLastPathComponent())
                        }
                    } else if let url = item as? URL {
                        Task { @MainActor in
                            runner.addSelectedFolders([url])
                            runner.navigateLocal(to: url.deletingLastPathComponent())
                        }
                    }
                }
            }
        }
        return handled
    }

    private func formatBytes(_ bytes: Int64) -> String {
        let gb = Double(bytes) / 1e9
        if gb >= 1.0 { return String(format: "%.2f GB", gb) }
        return String(format: "%.1f MB", Double(bytes) / 1e6)
    }

    private func stageLabel(_ stage: String) -> String {
        switch stage {
        case "scan": return "快速扫描"
        case "deploy": return "启动群晖服务"
        case "transfer": return "万兆并发直传"
        case "reflink": return "Btrfs 零拷贝"
        case "metadata": return "同步绿标/时间"
        case "verify": return "群晖全盘核验"
        case "cleanup": return "安全清理原件"
        case "done": return "双重核验 PASS"
        default: return "待命"
        }
    }
}

/// 原生 SwiftUI Canvas 实时速率折线图
struct SpeedChartView: View {
    let points: [SpeedPoint]
    let avgMBs: Double

    var body: some View {
        Canvas { ctx, size in
            let padL: CGFloat = 40
            let padR: CGFloat = 12
            let padT: CGFloat = 10
            let padB: CGFloat = 16
            let w = max(1, size.width - padL - padR)
            let h = max(1, size.height - padT - padB)

            let peak = max(400.0, (points.map(\.mbPerSec).max() ?? 0) * 1.15)
            let yOf: (Double) -> CGFloat = { v in
                padT + h - CGFloat(min(v, peak) / peak) * h
            }

            for frac in [0.0, 0.5, 1.0] {
                let v = peak * frac
                let y = yOf(v)
                var p = Path()
                p.move(to: CGPoint(x: padL, y: y))
                p.addLine(to: CGPoint(x: size.width - padR, y: y))
                ctx.stroke(p, with: .color(.primary.opacity(0.08)), lineWidth: 1)

                ctx.draw(
                    Text("\(Int(v))").font(.system(size: 10, design: .monospaced)).foregroundStyle(.secondary),
                    at: CGPoint(x: padL - 6, y: y),
                    anchor: .trailing
                )
            }

            guard points.count >= 2 else {
                ctx.draw(
                    Text("启动归仓后在此实时绘制万兆吞吐曲线 (MB/s)")
                        .font(.system(size: 11))
                        .foregroundStyle(.tertiary),
                    at: CGPoint(x: size.width / 2, y: size.height / 2)
                )
                return
            }

            let minT = points.first!.elapsedSec
            let maxT = max(minT + 1.0, points.last!.elapsedSec)
            let xOf: (Double) -> CGFloat = { t in
                padL + CGFloat((t - minT) / (maxT - minT)) * w
            }

            if avgMBs > 0 {
                var avgP = Path()
                let ya = yOf(avgMBs)
                avgP.move(to: CGPoint(x: padL, y: ya))
                avgP.addLine(to: CGPoint(x: size.width - padR, y: ya))
                ctx.stroke(avgP, with: .color(.green.opacity(0.65)), style: StrokeStyle(lineWidth: 1.2, dash: [4, 4]))
            }

            var lineP = Path()
            var areaP = Path()
            for (i, pt) in points.enumerated() {
                let x = xOf(pt.elapsedSec)
                let y = yOf(pt.mbPerSec)
                if i == 0 {
                    lineP.move(to: CGPoint(x: x, y: y))
                    areaP.move(to: CGPoint(x: x, y: yOf(0)))
                    areaP.addLine(to: CGPoint(x: x, y: y))
                } else {
                    lineP.addLine(to: CGPoint(x: x, y: y))
                    areaP.addLine(to: CGPoint(x: x, y: y))
                }
            }
            areaP.addLine(to: CGPoint(x: xOf(points.last!.elapsedSec), y: yOf(0)))
            areaP.closeSubpath()

            ctx.fill(areaP, with: .color(.blue.opacity(0.14)))
            ctx.stroke(lineP, with: .color(.blue), lineWidth: 2)
        }
    }
}
