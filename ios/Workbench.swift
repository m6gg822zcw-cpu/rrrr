import SwiftUI
import UserNotifications
import UniformTypeIdentifiers

private let taskModes = ["read": "只读检查", "write": "编辑副本", "deploy": "发布准备", "full": "完全访问"]
private let effortNames = ["": "自动", "none": "关闭", "minimal": "极低", "low": "低",
                           "medium": "中", "high": "高", "xhigh": "极高"]

private struct StudioError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

private struct Job: Identifiable, Decodable, Equatable, Sendable {
    let id: String
    let state: String
    let title: String
    let mode: String
    let model: String
    let effort: String
    let project: String
    let created: Double
    let nonce: String?
    let approval: String?
    let can_resume: Bool?
    var events: [Entry]
    var more: Bool?
    var tailTruncated: Bool?
    let minutes: Int?
    let expires: Double?

    var compact: Job {
        var copy = self
        copy.events = []
        copy.more = nil
        copy.tailTruncated = nil
        return copy
    }

    var live: Bool { ["queued", "running", "approval"].contains(state) }
    var resumable: Bool { !live && (can_resume ?? true) }
    var label: String {
        ["running": "执行中", "queued": "排队中", "approval": "等待确认", "completed": "已完成",
         "failed": "未完成", "cancelled": "已停止"][state] ?? "状态未知"
    }
    var color: Color {
        switch state {
        case "failed": return .pink
        case "completed": return .mint
        case "approval": return .cream
        default: return .lilac
        }
    }
    var summary: String {
        [taskModes[mode] ?? mode, model.isEmpty ? "默认模型" : model,
         effortNames[effort] ?? effort].joined(separator: " · ")
    }
}

private struct Entry: Identifiable, Decodable, Equatable, Sendable {
    let seq: Int
    let kind: String
    var text: String
    var id: Int { seq }
}

private struct HistoryReply: Decodable, Sendable { let tasks: [Job] }

private struct ModelItem: Identifiable, Decodable, Equatable, Sendable {
    let id: String
    let name: String?
    let efforts: [String]?
    let defaultEffort: String?
    let isDefault: Bool?
}

private struct StudioAccount: Decodable, Equatable, Sendable {
    let apiVersion: String?
    let catalog: [ModelItem]?
    let fullAccess: Bool?
    let catalogError: String?
    let persistentSupported: Bool?
    var persistentId: String?
    var upgraded: Bool { apiVersion == "4.1" || apiVersion == "4.2" }
    var supportsLong: Bool { supportsFull && ready && apiVersion == "4.2" && persistentSupported == true }
    var supportsFull: Bool { upgraded && fullAccess == true }
    let installed: Bool
    let authenticated: Bool
    let auth: String
    let models: [String]
    let url: String?
    let code: String?

    var ready: Bool { installed && authenticated && code == nil }
    var deviceURL: URL? {
        guard let url, let link = URL(string: url, encodingInvalidCharacters: false),
              link.scheme == "https", link.host == "auth.openai.com",
              link.port == nil, link.user == nil, link.password == nil else { return nil }
        return link
    }
}

private enum StudioPanel: String, Identifiable {
    case account, settings, history, archive
    var id: String { rawValue }
}

private let knownEfforts = ["none", "minimal", "low", "medium", "high", "xhigh"]

private struct SavedSelection: Codable {
    let model: String
    let effort: String
    static func key(_ server: UUID) -> String { "yundu.codex.selection." + server.uuidString }
    static func get(_ server: UUID?) -> Self? {
        guard let server, let data = UserDefaults.standard.data(forKey: key(server)) else { return nil }
        return try? JSONDecoder().decode(Self.self, from: data)
    }
    static func valid(_ id: String) -> Bool {
        let lower = id.lowercased()
        guard !["sk-", "ghp_", "github_pat_", "eyj"].contains(where: { lower.hasPrefix($0) }) else { return false }
        return id.isEmpty || (id.utf8.count <= 128 && id.range(of: #"^[a-zA-Z0-9][a-zA-Z0-9_.:+/-]{0,127}$"#, options: .regularExpression) != nil)
    }
    func save(for server: UUID?) {
        guard let server, Self.valid(model), effort.isEmpty || knownEfforts.contains(effort),
              let data = try? JSONEncoder().encode(self) else { return }
        UserDefaults.standard.set(data, forKey: Self.key(server))
    }
}

private struct Draft {
    let text: String
    let files: [String]
    let model: String
    let effort: String
}

// Keep the visible tail bounded. Full transcripts are available in a separate
// paginated reader, including output accumulated while the phone was offline.
private struct Journal {
    var lines: [Entry] = []
    var cursor = 0
    var clipped = false
    private var bytes = 0
    private var previousUserChunk = false

    mutating func append(_ page: Job) {
        if page.tailTruncated == true { clipped = true }
        for entry in page.events where entry.seq > cursor {
            cursor = entry.seq
            let size = entry.text.utf8.count
            bytes += size
            // The bridge divides one input into 4096-scalar log events.
            // Present long continuations together without changing their cursors
            // or the server archive; bound even malformed runs of adjacent chunks.
            if entry.kind == "user", previousUserChunk,
               let last = lines.indices.last, lines[last].kind == "user",
               lines[last].text.utf8.count + size <= 280_000 {
                lines[last].text += entry.text
            } else if (entry.kind == "message" || entry.kind == "output"),
               let last = lines.indices.last, lines[last].kind == entry.kind,
               lines[last].text.utf8.count + size <= 6400 {
                lines[last].text += entry.text
            } else {
                lines.append(entry)
            }
            previousUserChunk = entry.kind == "user" && entry.text.unicodeScalars.count == 4096
        }
        var cut = 0
        while cut < lines.count && (lines.count - cut > 500 || bytes > 1_500_000) {
            bytes -= lines[cut].text.utf8.count
            cut += 1
        }
        if cut > 0 {
            lines.removeFirst(cut)
            clipped = true
        }
    }
}

private extension Channel {
    func studioReply<T: Decodable & Sendable>(_ request: [String: Any], as: T.Type) async throws -> T {
        let data = try await agentBytes(request)
        try Task.checkCancellation()
        do { return try JSONDecoder().decode(T.self, from: data) }
        catch { throw StudioError("工作台回复格式不兼容，请检查服务版本。") }
    }
}

private struct FullTimer: View {
    let expires: Double
    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { time in
            let remaining = min(3600.0, max(0.0, expires - time.date.timeIntervalSince1970))
            let seconds = Int(remaining)
            Text(String(format:"%02d:%02d", seconds / 60, seconds % 60))
                .monospacedDigit().font(.caption.bold()).foregroundStyle(Color.orange)
        }
    }
}

@MainActor
struct Workbench: View {
    @EnvironmentObject private var hub: Hub
    @Environment(\.scenePhase) private var scene
    @AppStorage("yundu4.codex.notify") private var notify = false
    @State private var account: StudioAccount?
    @State private var jobs: [Job] = []
    @State private var selected: String?
    @State private var journal = Journal()
    @State private var minutes = 5
    @State private var localGrantID = ""
    @State private var review: GrantReview?
    @State private var revokeID: String?
    @State private var statusRevision = 0
    @State private var drafts: [String: Draft] = [:]
    @State private var loadedDefaults = false
    @State private var refreshHistory = false
    @State private var rememberSelection = true
    #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
    @State private var grantCheckPassed = false
    @State private var grantCheckArmed = false
    #endif
    @State private var historyFilter = false
    @State private var promptFilter = ""
    @State private var drained = false
    @State private var following = true
    @State private var mode = "read"
    @State private var model = ""
    @State private var effort = ""
    @State private var project = ""
    @StateObject private var input = WorkbenchInput()
    @ScaledMetric(relativeTo: .body) private var lineHeight: CGFloat = 21
    @State private var files: [String] = []
    @State private var key = ""
    @State private var manualKey = false
    @State private var panel: StudioPanel?
    @State private var importFile = false
    @State private var stopJob: Job?
    @State private var confirmLogout = false
    @State private var busy = false
    @State private var problem = ""
    @State private var networkIssue = ""
    @State private var revision = 0
    @State private var copied = false
    @State private var composing = false

    private var job: Job? { jobs.first { $0.id == selected } }
    private var isAuthorized: Bool { account?.ready == true }
    private var anyActive: Bool { jobs.contains { $0.live } }
    private var visible: Bool { hub.tab == 2 && hub.web == nil && !hub.showDeploy && !hub.showEditor && !hub.showList }
    private var listening: Bool {
        // A Face ID interruption should not tear down and reopen the SSH monitor.
        // Polling is suspended by the busy flag throughout verification.
        let foreground = scene == .active || (scene == .inactive && busy && !hub.grantIdentity.idle)
        return hub.ready && !hub.locked && foreground && (visible || (notify && anyActive))
    }
    private var errorText: String { problem.isEmpty ? networkIssue : problem }
    private var draftKey: String { selected ?? "new" }
    private var allowed: Bool { hub.ready && !hub.locked && visible && UIApplication.shared.applicationState == .active }
    private var requestFull: Bool { (job?.mode ?? mode) == "full" }
    private var monitorKey: String {
        guard listening else { return "off" }
        return visible ? "visible." + String(statusRevision) + "." + (selected ?? "new") : "notifications"
    }

    var body: some View {
        Group {
            if visible && !hub.locked {
                workspace
            } else { Color.clear }
        }
        .frame(maxWidth: 820, maxHeight: .infinity)
        .tint(Color.cream)
        .privacySensitive()
        #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
        .overlay {
            if GrantFixture.manual && GrantFixture.enabled && hub.active == GrantFixture.host && !grantCheckArmed {
                // Wait for the first accessibility snapshot before presenting the
                // real five-second countdown. A cold CI launch can take longer.
                Button("开始离线授权验收") { grantCheckArmed = true }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("workbench.grant.start")
            } else if grantCheckPassed && GrantFixture.manual {
                Text("授权验证通过").accessibilityIdentifier("workbench.grant.passed")
            }
        }
        .task(id: grantCheckArmed) {
            if GrantFixture.enabled && hub.active == GrantFixture.host && (!GrantFixture.manual || grantCheckArmed) {
                await checkGrantFlow()
            }
        }
        #endif
        .task(id: monitorKey) {
            guard listening else { return }
            if visible && !loadedDefaults {
                useSavedDefaults()
                loadedDefaults = true
            }
            await monitor()
        }
        .task(id: remoteGrant) {
            let expected = remoteGrant
            guard !expected.isEmpty, let server = hub.active else { localGrantID = ""; return }
            let found = await Vault.shared.grant(for: server, matching: expected) != nil
            if !Task.isCancelled && remoteGrant == expected && hub.active == server {
                localGrantID = found ? expected : ""
            }
        }
        .onChange(of: hub.ready) { _, ready in
            if !ready {
                clearPanels()
                account = nil
                networkIssue = ""
            }
        }
        .onChange(of: hub.locked) { _, locked in if locked { clearPanels() } }
        .onChange(of: scene) { _, next in if next == .background { clearPanels() } }
        .onChange(of: visible) { _, shown in if !shown { clearPanels() } }
        .onDisappear { clearPanels() }
        .sheet(item: $panel, onDismiss: { key = ""; manualKey = false }) { item in
            if !hub.locked && visible {
                sheet(item)
                    .privacySensitive()
                    .overlay {
                        Color.ink.ignoresSafeArea().opacity(scene == .active ? 0 : 1)
                            .allowsHitTesting(scene != .active)
                    }
            } else { Color.ink.ignoresSafeArea() }
        }
        .fileImporter(isPresented: $importFile, allowedContentTypes: [.data]) { result in
            guard hub.ready, !hub.locked, visible else { return }
            switch result {
            case .success(let file): attach(file)
            case .failure(let error): problem = error.localizedDescription
            }
        }
        .alert("停止当前任务？", isPresented: Binding(get: { stopJob != nil },
                                                  set: { if !$0 { stopJob = nil } }),
               presenting: stopJob) { task in
            Button("停止", role: .destructive) { control(task, "stop") }
            Button("返回", role: .cancel) {}
        } message: { _ in Text("已经执行的操作不会自动撤销。") }
    }

    private func clearPanels() {
        if busy { hub.grantIdentity.cancel() }
        composing = false
        key = ""
        panel = nil
        confirmLogout = false
        review = nil
        revokeID = nil
        manualKey = false
        stopJob = nil
        importFile = false
        if mode == "full" { mode = "read" }
        minutes = 5
        revision &+= 1
    }

    private var workspace: some View {
        VStack(spacing: 0) {
            header
            if hub.health?.codexReady == false && hub.health?.codex.isEmpty == false {
                Button { hub.showDeploy = true } label: {
                    Label("执行组件不全 · 前往修复", systemImage: "wrench.and.screwdriver")
                        .font(.footnote.weight(.medium)).foregroundStyle(Color.cream)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(Color.orange.opacity(0.10))
                }.disabled(busy)
            }
            if !errorText.isEmpty && hub.ready && panel == nil { warning }
            if !hub.ready || !isAuthorized {
                ScrollView {
                    landing.padding(.horizontal, 24).padding(.vertical, 36)
                }
            } else {
                if let info = account, info.apiVersion != "4.2" { upgradeNotice }
                if !jobs.isEmpty { sessionTabs }
                transcript
                if let job, job.state == "approval" {
                    approval(job)
                } else if let job, !job.resumable && job.state != "running" {
                    Button(job.live ? "排队中 · 新建任务" : "新建任务", action: newJob)
                        .buttonStyle(.bordered).padding(12)
                } else {
                    composer
                }
            }
        }
    }

    private var upgradeNotice: some View {
        HStack {
            Text("更新至 4.2 工作台即可设置长期完全访问。")
                .font(.caption).foregroundStyle(Color.dusk)
            Spacer()
            Button("去更新") { hub.showDeploy = true }.disabled(busy)
        }.padding(.horizontal, 18).padding(.vertical, 8)
    }

    private var sessionTabs: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                Button(action: newJob) {
                    Image(systemName: "plus").padding(10).background(Color.lilac.opacity(0.13), in: Circle())
                }.accessibilityLabel("新建会话").accessibilityIdentifier("workbench.new")
                ForEach(quickSessions) { task in
                    let chosen = selected == task.id
                    Button {
                        if !chosen { select(task) }
                    } label: {
                        HStack(spacing: 7) {
                            if task.mode == "full" {
                                Image(systemName: "lock.open").foregroundStyle(Color.orange)
                            }
                            Circle().fill(task.color).frame(width: 6, height: 6)
                            Text(task.title.isEmpty ? task.label : task.title)
                                .lineLimit(1).frame(maxWidth: 122)
                        }
                        .font(.caption.weight(.medium))
                        .padding(.horizontal, 12).padding(.vertical, 9)
                        .foregroundStyle(chosen ? Color.cream : Color.dusk)
                        .background((chosen ? Color.cream : Color.lilac).opacity(chosen ? 0.13 : 0.06), in: Capsule())
                    }
                    .accessibilityLabel("\(task.label) \(task.title)")
                    .accessibilityAddTraits(chosen ? .isSelected : [])
                }
            }.disabled(busy).padding(.horizontal, 16).padding(.vertical, 6)
        }
    }

    private var quickSessions: [Job] {
        let other = jobs.filter { $0.id != selected }
        let list = other.filter { $0.live } + other.filter { !$0.live }
        return (job.map { [$0] } ?? []) + Array(list.prefix(7))
    }

    private var header: some View {
        HStack(spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Codex 工作台").font(.system(size: 23, weight: .semibold, design: .serif))
                    .foregroundStyle(Color.cream)
                Text(hub.active?.name ?? "尚未选择服务器")
                    .font(.caption).lineLimit(1).foregroundStyle(Color.dusk)
            }
            Spacer(minLength: 0)
            if hub.ready {
                if job != nil {
                    Button(action: newJob) { Image(systemName: "square.and.pencil").frame(height: 44) }
                        .disabled(busy).accessibilityLabel("新建任务")
                }
                if isAuthorized {
                    Button { panel = .history } label: {
                        Image(systemName: "clock.arrow.circlepath").frame(width: 32, height: 44)
                    }.accessibilityLabel("会话与历史").accessibilityIdentifier("workbench.history").disabled(busy)
                }
                Button { panel = .account } label: {
                    Image(systemName: "person.crop.circle").font(.title2).frame(height: 44)
                }.accessibilityLabel("Codex 授权与通知").accessibilityIdentifier("workbench.account").disabled(busy)
            }
        }
        .padding(.horizontal, 18).padding(.vertical, 10)
        .overlay(alignment: .bottom) { Divider().opacity(0.45) }
    }

    @ViewBuilder private var landing: some View {
        VStack(spacing: 18) {
            Image(systemName: "moon.stars").font(.system(size: 46, weight: .ultraLight))
                .foregroundStyle(Color.cream).padding(.vertical, 6)
            if !hub.ready || account?.installed == false {
                Text("连接服务器上的 Codex").font(.title3.bold())
                Text("部署工作台后，你可以在这里检查项目、修改工作副本和查看任务进度。")
                    .foregroundStyle(Color.dusk)
                Button(hub.active == nil ? "添加服务器" : "前往部署") {
                    if hub.active == nil { hub.edit() } else { hub.showDeploy = true }
                }.buttonStyle(Gilt()).accessibilityIdentifier("workbench.connect")
            } else if let account {
                if account.code != nil {
                    deviceAuthorization(account)
                } else {
                    Text("授权此服务器").font(.title2.bold())
                    Text("使用 ChatGPT 设备码登录，或在授权设置中填写 OpenAI API Key。授权由服务器上的 Codex 保管。")
                        .foregroundStyle(Color.dusk)
                    if account.auth != "未登录" { Text(account.auth).font(.callout) }
                    Button("获取设备码") { authenticate(.device) }
                        .buttonStyle(Gilt()).disabled(busy)
                    Button("使用 API Key") { manualKey = true; panel = .account }
                }
            } else if networkIssue.isEmpty {
                ProgressView("正在连接工作台")
            } else {
                Button("重新连接") { authenticate(.refresh) }.buttonStyle(.bordered)
                Button("检查部署状态") { hub.showDeploy = true }
            }
            if busy { ProgressView() }
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: 460)
    }

    @ViewBuilder private func deviceAuthorization(_ info: StudioAccount) -> some View {
        if let code = info.code, let url = info.deviceURL {
            Text("在 OpenAI 完成登录").font(.headline)
            Button {
                UIPasteboard.general.setItems([[UTType.plainText.identifier: code]],
                    options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(90)])
                copied = true
            } label: {
                HStack {
                    Text(verbatim: code).font(.title3.monospaced().bold())
                    Image(systemName: copied ? "checkmark" : "doc.on.doc")
                }
            }.privacySensitive()
            Link("打开 auth.openai.com ↗", destination: url).font(.headline)
            Text("只在官方授权页输入此设备码，不要转发给他人。返回后会自动检查授权。")
                .font(.footnote).foregroundStyle(Color.dusk)
            HStack {
                Button("检查授权") { authenticate(.refresh) }
                Divider().frame(height: 16)
                Button("换一组码") { authenticate(.device) }
            }.buttonStyle(.borderless).disabled(busy)
            Button("取消登录", role: .destructive) { authenticate(.logout) }.disabled(busy)
        } else {
            Text("授权链接无效，请重新获取设备码。")
            Button("重新获取") { authenticate(.device) }.disabled(busy)
        }
    }

    private var warning: some View {
        HStack {
            Image(systemName: "exclamationmark.circle")
            Text(errorText).font(.footnote).frame(maxWidth: .infinity, alignment: .leading)
            Button { problem = ""; networkIssue = "" } label: {
                Image(systemName: "xmark").frame(width: 32, height: 32)
            }.accessibilityLabel("关闭提示")
        }
        .foregroundStyle(Color.cream).padding(.horizontal, 15).padding(.vertical, 5)
        .background(Color.pink.opacity(0.13))
    }

    private var transcript: some View {
        VStack(spacing: 0) {
            if let job { jobBar(job) }
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        if job == nil { suggestions }
                        if journal.clipped {
                            Button("早期内容已收起 · 分页查看") { panel = .archive }.font(.caption)
                        }
                        ForEach(journal.lines) { entry in StudioLine(entry: entry).equatable() }
                        if job != nil && !drained && journal.lines.isEmpty {
                            ProgressView().frame(maxWidth: .infinity)
                        }
                        Color.clear.frame(height: 4).id("bottom")
                    }.padding(.horizontal, 18).padding(.top, 10)
                }
                .scrollDismissesKeyboard(.interactively)
                .simultaneousGesture(DragGesture(minimumDistance: 16).onChanged {
                    if $0.translation.height > 8 && following { following = false }
                })
                .overlay(alignment: .bottomTrailing) {
                    if !following && !journal.lines.isEmpty {
                        Button { following = true } label: {
                            Image(systemName: "arrow.down").padding(12).background(.regularMaterial, in: Circle())
                        }.padding().accessibilityLabel("跟随最新消息")
                    }
                }
                .task(id: "\(selected ?? ""):\(journal.cursor):\(following):\(composing)") {
                    guard following, journal.cursor > 0 else { return }
                    do { try await Task.sleep(for: .milliseconds(composing ? 150 : 45)) }
                    catch { return }
                    guard !Task.isCancelled, following, visible && !hub.locked else { return }
                    proxy.scrollTo("bottom", anchor: .bottom)
                }
            }.id(draftKey)
        }
    }

    private func jobBar(_ task: Job) -> some View {
        HStack(spacing: 9) {
            Text(task.label).foregroundStyle(task.color).fontWeight(.semibold)
            Text(task.summary).lineLimit(1).minimumScaleFactor(0.7)
            Spacer(minLength: 4)
            if task.live && task.mode == "full" && task.minutes == 0 {
                Button { panel = .account } label: {
                    Label("长期", systemImage: "infinity")
                        .font(.caption.bold()).foregroundStyle(Color.orange)
                }.accessibilityLabel("管理长期完全访问")
            } else if task.live && task.mode == "full", let until = task.expires {
                FullTimer(expires: until)
            }
            if journal.cursor > 0 {
                Button { panel = .archive } label: {
                    Image(systemName: "doc.text.magnifyingglass").frame(width: 28, height: 28)
                }.accessibilityLabel("分页查看完整记录")
            }
            if ["running", "queued"].contains(task.state) {
                Button("停止", role: .destructive) { stopJob = task }.disabled(busy)
            }
        }.font(.caption).foregroundStyle(Color.dusk)
            .padding(.horizontal, 18).padding(.vertical, 5)
    }

    private var suggestions: some View {
        VStack(alignment: .leading, spacing: 14) {
            ZStack(alignment: .leading) {
                if visible { Art(height: 158).clipShape(RoundedRectangle(cornerRadius: 20)) }
                VStack(alignment: .leading, spacing: 11) {
                    Label("项目工作副本", systemImage: "moon.stars.fill")
                        .font(.caption.weight(.medium)).foregroundStyle(Color.lilac)
                    Text("想从哪里开始？").font(.system(size: 22, weight: .medium, design: .serif))
                        .foregroundStyle(Color.cream)
                }.padding(.horizontal, 16)
            }.frame(maxWidth: .infinity, minHeight: 158, alignment: .leading)
            Text("输入指令，或点选以下示例。运行中的任务会留在服务器上，稍后可从历史中查看。")
                .font(.subheadline).foregroundStyle(Color.dusk)
            if input.isEmpty {
                ForEach(["检查项目依赖，列出部署前的风险", "检查流式输出为什么可能延迟", "梳理登录流程和失败任务清理逻辑"], id: \.self) { suggestion in
                    Button {
                        input.replace(with: suggestion)
                        composing = true
                    } label: {
                        HStack {
                            Text(suggestion).multilineTextAlignment(.leading)
                            Spacer()
                            Image(systemName: "arrow.up.left").font(.caption)
                        }.padding(.vertical, 6)
                    }.font(.subheadline)
                    Divider()
                }
            }
            if let live = jobs.first(where: { $0.live }) {
                Button { select(live) } label: {
                    Label("\(live.label) · \(live.title)", systemImage: "waveform").lineLimit(2)
                }
            }
        }.padding(.top, 5)
    }

    private var fullDisclosure: String {
        "可联网并读写服务用户有权访问的文件，可能接触 Codex 凭据与其他任务数据。仅批准可信指令。此权限不含 root。"
    }

    private func approval(_ task: Job) -> some View {
        let full = task.mode == "full"
        return VStack(alignment: .leading, spacing: 10) {
            if full {
                Label("完全访问 · \(task.minutes ?? 5) 分钟", systemImage: "lock.open.trianglebadge.exclamationmark")
                    .font(.headline).foregroundStyle(Color.orange)
                Text(fullDisclosure).font(.footnote).foregroundStyle(Color.dusk)
            } else {
                Text(task.approval ?? "允许修改工作副本并进行测试？")
                    .font(.callout).foregroundStyle(Color.cream)
            }
            HStack {
                Button("拒绝", role: .destructive) { control(task, "approve", allow: false) }
                Spacer()
                Button(full ? "验证身份并授权" : "同意准备变更") { control(task, "approve", allow: true) }
                    .buttonStyle(.borderedProminent).foregroundStyle(Color.ink)
                    .disabled(!drained || journal.clipped || journal.cursor == 0 || (full && account?.supportsFull != true))
                    .accessibilityIdentifier("workbench.approve")
            }.disabled(busy || task.nonce?.isEmpty != false)
        }.padding(16).background(Color.lilac.opacity(0.08))
    }

    private var actionName: String {
        if let job { return job.state == "running" ? "追加指令" : "继续会话" }
        return "发送指令"
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 9) {
            if requestFull {
                Label(fullLabel,
                      systemImage: "lock.open")
                    .font(.caption).foregroundStyle(Color.orange)
            }
            if !files.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack {
                        ForEach(files, id: \.self) { file in
                            Button { files.removeAll { $0 == file } } label: {
                                Label(String(file.dropFirst(48)), systemImage: "xmark.circle")
                                    .font(.caption).lineLimit(1)
                            }.disabled(busy)
                        }
                    }
                }
            }
            let hint = job == nil ? "向 Codex 描述任务…" : actionName + "…"
            WorkbenchEditor(input: input, hint: hint, busy: busy, editing: $composing)
                .frame(height: min(150, lineHeight * CGFloat(input.rows) + 10))
                .overlay(alignment: .leading) {
                    if input.isEmpty {
                        Text(hint).foregroundStyle(Color.dusk.opacity(0.7))
                            .lineLimit(1).allowsHitTesting(false).accessibilityHidden(true)
                    }
                }
                .padding(.vertical, 3)
            HStack(spacing: 14) {
                Button { importFile = true } label: {
                    Image(systemName: "paperclip").frame(width: 30, height: 40)
                }
                .disabled(busy || files.count >= 12 || jobs.contains { $0.state == "running" })
                .accessibilityLabel("上传附件，每个最多 24 MiB")
                if job == nil || (job?.resumable == true && account?.upgraded == true) {
                    Button {
                        composing = false
                        rememberSelection = job == nil
                        panel = .settings
                    } label: {
                        Label(job == nil ? taskModes[mode] ?? mode : "续接设置", systemImage: "slider.horizontal.3")
                            .foregroundStyle(requestFull ? Color.orange : Color.cream)
                    }.font(.subheadline).disabled(busy).accessibilityIdentifier("workbench.settings")
                } else {
                    Text(actionName).font(.subheadline).foregroundStyle(Color.lilac)
                }
                Spacer(minLength: 0)
                if busy { ProgressView().controlSize(.small) }
                if composing {
                    Button { composing = false } label: { Image(systemName: "keyboard.chevron.compact.down") }
                        .accessibilityLabel("收起键盘")
                }
                Button(action: send) {
                    Image(systemName: "arrow.up").font(.headline).foregroundStyle(Color.ink)
                        .frame(width: 40, height: 40).background(Color.cream, in: Circle())
                }
                .disabled(busy || input.isEmpty || (requestFull && account?.supportsFull != true))
                .opacity(busy || input.isEmpty ? 0.48 : 1)
                .accessibilityLabel(actionName).accessibilityIdentifier("workbench.send")
            }
        }
        .padding(.horizontal, 15).padding(.vertical, 10)
        .background(Color.ink.opacity(0.85), in: RoundedRectangle(cornerRadius: 20))
        .overlay(RoundedRectangle(cornerRadius: 20).stroke(Color.lilac.opacity(0.30), lineWidth: 0.75))
        .padding(.horizontal, 12).padding(.vertical, 8)
    }

    private func panelTitle(_ item: StudioPanel) -> String {
        switch item {
        case .history: return "会话与历史"
        case .settings: return job == nil ? "任务设置" : "续接设置"
        case .account: return "授权与通知"
        case .archive: return "完整记录"
        }
    }

    @ViewBuilder private func panelContent(_ item: StudioPanel) -> some View {
        if item == .settings, let pending = review {
            GrantRiskPage(review: pending, busy: busy, confirm: { confirmLong(pending) },
                          cancel: { if !busy { review = nil } })
                .id(pending.id)
        } else {
            VStack(spacing: 0) {
                if !errorText.isEmpty { warning }
                if item == .archive, let selected {
                    ArchiveReader(id: selected).id(selected)
                } else {
                    Form {
                        switch item {
                        case .history: historyPanel
                        case .account: accountPanel
                        case .settings: optionsPanel
                        case .archive: EmptyView()
                        }
                    }
                    .scrollDismissesKeyboard(.interactively)
                    .scrollContentBackground(.hidden)
                }
            }
        }
    }

    // These panels do not push destinations. Keep one SwiftUI header alive
    // throughout the system prompt and avoid changing any UIKit bar items.
    private func panelHeader(_ item: StudioPanel) -> some View {
        Text(review == nil ? panelTitle(item) : "风险确认")
            .font(.headline).multilineTextAlignment(.center)
            .accessibilityAddTraits(.isHeader)
            .accessibilityIdentifier("workbench.panel.title")
            .padding(.horizontal, review == nil ? 78 : 16)
            .frame(maxWidth: .infinity, minHeight: 50)
            .overlay(alignment: .trailing) {
                if review == nil {
                    Button {
                        guard review == nil, !(busy && item == .settings) else { return }
                        if item == .settings {
                            guard validateSelection() else { return }
                            if rememberSelection { saveDefaults() }
                        }
                        panel = nil
                    } label: {
                        Text("完成").font(.headline).lineLimit(1).minimumScaleFactor(0.65)
                            .frame(width: 62, height: 46)
                            .contentShape(Rectangle())
                    }
                    .padding(.trailing, 8)
                    .disabled(busy && item == .settings)
                }
            }
            .padding(.top, 4)
    }

    private func sheet(_ item: StudioPanel) -> some View {
        VStack(spacing: 0) {
            panelHeader(item)
            Divider().overlay(Color.lilac.opacity(0.14))
            panelContent(item)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        }
        .background(Color.ink.ignoresSafeArea())
        .alert("撤销长期完全访问？", isPresented: Binding(get: { revokeID != nil },
                set: { if !$0 { revokeID = nil } }), presenting: revokeID) { id in
            Button("撤销并停止相关任务", role: .destructive) { revokeLong(id) }
            Button("取消", role: .cancel) {}
        } message: { _ in
            Text("该服务器上使用长期授权的排队和执行中任务都将停止。已执行的操作不会自动撤销。")
        }
        .alert("在服务器上退出 Codex？", isPresented: $confirmLogout) {
            Button("退出登录", role: .destructive) { authenticate(.logout) }
            Button("取消", role: .cancel) {}
        } message: { Text("长期授权将失效。任务历史和工作副本会保留。") }
        .tint(Color.cream).preferredColorScheme(.dark)
        .interactiveDismissDisabled(review != nil || (busy && item == .settings))
        .presentationDetents([.large])
    }

    private var filteredJobs: [Job] {
        jobs.filter { task in
            (!historyFilter || task.live) && (promptFilter.isEmpty ||
                task.title.localizedCaseInsensitiveContains(promptFilter) ||
                task.model.localizedCaseInsensitiveContains(promptFilter))
        }
    }

    @ViewBuilder private var historyPanel: some View {
        Section {
            Button {
                newJob()
                panel = nil
            } label: { Label("新建会话", systemImage: "square.and.pencil") }.disabled(busy)
            Picker("任务范围", selection: $historyFilter) {
                Text("全部").tag(false)
                Text("进行中 · \(jobs.filter { $0.live }.count)").tag(true)
            }.pickerStyle(.segmented)
            TextField("搜索指令或模型", text: $promptFilter)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
        } footer: {
            Text("各会话独立保存对话，上下文可续接。项目文件共享，任务依次执行。")
        }
        Section {
            if filteredJobs.isEmpty { Text("没有匹配的任务").foregroundStyle(Color.dusk) }
            ForEach(filteredJobs) { row in
                Button {
                    if row.id != selected { select(row) }
                    panel = nil
                } label: {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(row.title.isEmpty ? "未命名任务" : row.title)
                            .font(.body).lineLimit(2).foregroundStyle(.white)
                        HStack {
                            Text(row.label).foregroundStyle(row.color)
                            Text(taskModes[row.mode] ?? row.mode).lineLimit(1)
                            Spacer()
                            Text(Date(timeIntervalSince1970: row.created), format: .dateTime.month().day().hour().minute())
                        }.font(.caption).foregroundStyle(Color.dusk)
                    }
                }.disabled(busy)
            }
        } footer: { Text("显示服务器最近 160 条任务。") }
    }

    @ViewBuilder private var accountPanel: some View {
        Section("服务器上的 Codex") {
            if busy { ProgressView() }
            LabeledContent("授权", value: account?.auth ?? "正在检查")
            if isAuthorized {
                Button("退出登录", role: .destructive) { confirmLogout = true }
                    .disabled(anyActive || busy)
                if anyActive { Text("请先结束所有进行中的任务。").font(.footnote) }
            } else if let account, account.code != nil {
                deviceAuthorization(account)
            } else {
                Button("使用 ChatGPT 设备码") { authenticate(.device) }.disabled(busy)
                DisclosureGroup("使用 OpenAI API Key", isExpanded: $manualKey) {
                    SecureField("OpenAI API Key", text: $key)
                        .autocorrectionDisabled().textInputAutocapitalization(.never)
                        .privacySensitive().disabled(busy)
                    Text("通过 SSH 提交到当前服务器上的 Codex。请仅在自己信任的服务器上授权，API 使用可能产生费用。")
                        .font(.footnote).foregroundStyle(Color.dusk)
                    Button("提交授权") { authenticate(.api) }.disabled(busy || key.isEmpty)
                }
            }
            Button("刷新状态") { authenticate(.refresh) }.disabled(busy)
        }
        if !remoteGrant.isEmpty || account?.supportsLong == true {
            Section("长期完全访问") {
                if remoteGrant.isEmpty {
                    Text("未开启").foregroundStyle(Color.dusk)
                    Text("在任务设置选择「完全访问 → 授权时限 → 长期有效」。")
                        .font(.footnote).foregroundStyle(Color.dusk)
                } else { grantControls }
            }
        }
        Section {
            Toggle("任务完成提醒", isOn: Binding(get: { notify }, set: { setAlerts($0) }))
        } footer: {
            Text("仅当 App 正在检查任务并发现状态变化时发送本地通知。iOS 暂停 App 时无法实时提醒。")
        }
    }

    private var modelOptions: [String] {
        let ids = (account?.models ?? []) + (account?.catalog?.map(\.id) ?? [])
        var unique = Set<String>()
        return (ids + [model]).filter { !$0.isEmpty && unique.insert($0).inserted }
    }

    private func modelDetails(_ selectedID: String) -> ModelItem? {
        if selectedID.isEmpty { return account?.catalog?.first { $0.isDefault == true } }
        return account?.catalog?.first { $0.id == selectedID }
    }

    private func strengths(_ selectedID: String) -> [String] {
        let supported = modelDetails(selectedID)?.efforts ?? []
        if supported.isEmpty { return knownEfforts }
        return knownEfforts.filter { supported.contains($0) }
    }

    private var optionsModel: Binding<String> {
        Binding(get: { model }, set: { next in
            model = next
            if !strengths(next).contains(effort) { effort = "" }
        })
    }

    private func modelLabel(_ id: String) -> String {
        guard let name = modelDetails(id)?.name, !name.isEmpty else { return id }
        return name
    }

    private var automaticLabel: String {
        guard let fallback = modelDetails(model)?.defaultEffort, !fallback.isEmpty else { return "自动" }
        return "自动 · \(effortNames[fallback] ?? fallback)"
    }

    @ViewBuilder private var optionsPanel: some View {
        Section {
            if job == nil {
                Picker("任务模式", selection: Binding(get: { mode }, set: { next in
                    mode = next
                    minutes = next == "full" && ownsGrant ? 0 : 5
                })) {
                    ForEach(["read","write","deploy"], id: \.self) { Text(taskModes[$0] ?? $0).tag($0) }
                    if account?.supportsFull == true { Text("完全访问").tag("full") }
                }.pickerStyle(.menu).accessibilityIdentifier("workbench.mode")
                if mode != "full" {
                    Text(mode == "read" ? "只检查项目，不修改文件。" :
                        mode == "write" ? "允许修改工作副本和执行测试。" :
                        "确认后修改副本与测试。生产发布仍需另行执行。")
                        .font(.footnote).foregroundStyle(Color.dusk)
                }
                TextField("项目目录，留空使用工作区根目录", text: $project)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
            } else if let task = job {
                LabeledContent("原会话权限", value: taskModes[task.mode] ?? task.mode)
                LabeledContent("项目", value: task.project.isEmpty ? "默认" : task.project)
            }
            if requestFull {
                fullOptions
            } else if account?.supportsFull != true {
                Text(account?.upgraded == true ? "此服务器未启用完全访问。" : "完全访问需要先更新服务器上的 Codex 工作台。")
                    .font(.caption).foregroundStyle(Color.dusk)
            }
        } header: { Text("工作范围") } footer: {
            Text("填写服务器工作副本中已有的相对目录。附件最多 12 个，每个 24 MiB，选择后会立即上传至工作副本，移除引用不会删除文件。请勿上传凭据。")
        }
        inferenceOptions
    }

    private var remoteGrant: String { account?.persistentId ?? "" }
    private var ownsGrant: Bool {
        account?.supportsLong == true && !remoteGrant.isEmpty && localGrantID == remoteGrant
    }

    private var fullLabel: String {
        if job?.state == "running" {
            if job?.minutes == 0 { return ownsGrant ? "长期完全访问中" : "长期任务 · 本机未持有授权" }
            return "完全访问中 · 追加指令需再次验证"
        }
        if minutes == 0 { return ownsGrant ? "完全访问 · 长期有效" : "长期授权不可用，请重新选择" }
        return "完全访问 · \(minutes) 分钟 · 需验证身份"
    }

    @ViewBuilder private var grantControls: some View {
        if !remoteGrant.isEmpty {
            Label(ownsGrant ? "本机长期授权已开启" : "服务器已有长期授权，本机未持有",
                  systemImage: "lock.open.trianglebadge.exclamationmark")
                .font(.footnote.bold()).foregroundStyle(Color.orange)
            Button("撤销长期授权", role: .destructive) { revokeID = remoteGrant }
                .disabled(busy).accessibilityIdentifier("workbench.long.revoke")
        }
    }

    @ViewBuilder private var fullOptions: some View {
        Picker("授权时限", selection: Binding(get: { minutes }, set: { n in
            if n != 0 || ownsGrant { minutes = n }
            else { prepareLong() }
        })) {
            ForEach([5, 15, 30], id: \.self) { n in Text("\(n) 分钟").tag(n) }
            if account?.supportsLong == true && (ownsGrant || remoteGrant.isEmpty) {
                Text("长期有效").tag(0)
            }
        }.pickerStyle(.menu).disabled(busy).accessibilityIdentifier("workbench.duration")
        if account?.supportsLong != true {
            Text("长期授权需要更新至 4.2 工作台。").font(.caption).foregroundStyle(Color.dusk)
        }
        grantControls
        Label(fullDisclosure, systemImage: "exclamationmark.triangle")
            .font(.footnote).foregroundStyle(Color.orange)
        if minutes == 0 {
            Text("本机的长期任务无需逐次验证。可随时撤销，其他模式保持原权限。")
                .font(.footnote).foregroundStyle(Color.dusk)
        } else {
            Text("每次执行或续接前，需用面容 ID 或触控 ID 单独确认。授权后开始计时，包含排队时间，到期停止任务。")
                .font(.footnote).foregroundStyle(Color.dusk)
        }
    }

    private func prepareLong() {
        guard allowed, panel == .settings, requestFull, account?.supportsLong == true,
              remoteGrant.isEmpty, let server = hub.active else { return }
        let selection = selected
        perform { link in
            let epoch = revision
            let result: GrantChallenge = try await ask(link, ["op":"grant_prepare"])
            guard allowed, panel == .settings, requestFull, hub.active == server,
                  selected == selection, epoch == revision, remoteGrant.isEmpty,
                  result.waitSeconds == 5, !result.nonce.isEmpty else { throw CancellationError() }
            review = GrantReview(nonce: result.nonce, server: server, selection: selection)
        }
    }

    /// Use the same foreground and lifetime checks for timed and long grants.
    private func verifyIdentity(_ reason: String, link: Channel, epoch: Int) async throws {
        guard hub.grantIdentity.idle, allowed, scene == .active,
              hub.channel === link, epoch == revision else { throw CancellationError() }
        let outcome: Result<Void, Error>
        do {
            #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
            if GrantFixture.enabled && hub.active == GrantFixture.host && link.server == GrantFixture.host {
                guard await GrantFixture.shared.simulateVerification() else { throw StudioError("已取消验证。") }
            } else {
                try await hub.grantIdentity.verify(reason)
            }
            #else
            try await hub.grantIdentity.verify(reason)
            #endif
            outcome = .success(())
        } catch { outcome = .failure(error) }
        // The system result can precede scene activation, even on cancel.
        for _ in 0..<60 {
            guard revision == epoch, hub.channel === link else { throw CancellationError() }
            if scene == .active && allowed { break }
            try await Task.sleep(for: .milliseconds(80))
        }
        guard revision == epoch, hub.channel === link, scene == .active, allowed else {
            throw StudioError("验证中断，未提交授权或指令。请回到前台重试。")
        }
        try outcome.get()
    }

    private func confirmLong(_ pending: GrantReview) -> Bool {
        guard !busy, review?.id == pending.id, scene == .active, allowed, hub.channel != nil,
              panel == .settings, requestFull, remoteGrant.isEmpty, account?.supportsLong == true,
              pending.server == hub.active, pending.selection == selected, hub.grantIdentity.idle else {
            return false
        }
        GrantStep.button.mark()
        perform { link in
            let epoch = revision
            defer {
                if review?.id == pending.id { review = nil }
                GrantStep.clear()
            }
            await Task.yield()
            guard epoch == revision, review?.id == pending.id, selected == pending.selection,
                  hub.active == pending.server, panel == .settings, requestFull else {
                throw CancellationError()
            }
            try await verifyIdentity("为 \(pending.server.host) 上的 Codex 开启长期完全访问",
                                     link: link, epoch: epoch)
            guard allowed, epoch == revision, review?.id == pending.id,
                  selected == pending.selection, panel == .settings, requestFull,
                  hub.active == pending.server, hub.channel === link, remoteGrant.isEmpty else {
                throw CancellationError()
            }
            GrantStep.save.mark()
            let token = try GrantToken.create()
            let id = GrantToken.identifier(token)
            // Save before sending, so a lost response can be reconciled on refresh.
            try await Vault.shared.saveGrant(token, for: pending.server)
            guard allowed, epoch == revision, review?.id == pending.id,
                  hub.active == pending.server, hub.channel === link, panel == .settings else {
                throw CancellationError()
            }
            statusRevision &+= 1
            GrantStep.submit.mark()
            let result: GrantReceipt = try await ask(link, ["op":"grant_confirm","nonce":pending.nonce,
                                                            "biometric":true,"token":token])
            GrantStep.receipt.mark()
            guard result.persistentId == id else { throw StudioError("授权回执与本机不符，请刷新状态。") }
            guard allowed, hub.active == pending.server, epoch == revision,
                  review?.id == pending.id, selected == pending.selection else { throw CancellationError() }
            localGrantID = id
            account?.persistentId = id
            minutes = 0
        }
        return true
    }


    private func revokeLong(_ id: String) {
        guard !id.isEmpty, remoteGrant == id, allowed, let server = hub.active else { return }
        perform { link in
            statusRevision &+= 1
            let receipt: GrantReceipt = try await ask(link, ["op":"grant_revoke","persistentId":id])
            guard receipt.persistentId.isEmpty else { throw StudioError("撤销未确认，请刷新服务器授权状态。") }
            guard hub.active == server else { throw CancellationError() }
            account?.persistentId = ""
            localGrantID = ""
            minutes = 5
            if mode == "full" { mode = "read" }
            await Vault.shared.removeGrant(server.id)
        }
    }


    @ViewBuilder private var inferenceOptions: some View {
        Section {
            Picker("模型", selection: optionsModel) {
                Text("服务器默认").tag("")
                ForEach(modelOptions, id: \.self) { id in Text(modelLabel(id)).tag(id) }
            }.pickerStyle(.menu).accessibilityIdentifier("workbench.model")
            TextField("也可手动填写模型 ID", text: optionsModel)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
                .accessibilityIdentifier("workbench.manualModel")
            Picker("推理强度", selection: $effort) {
                Text(automaticLabel).tag("")
                ForEach(strengths(model), id: \.self) { item in
                    Text(effortNames[item] ?? item).tag(item)
                }
                if !effort.isEmpty && !strengths(model).contains(effort) {
                    Text("需重选 · \(effort)").tag(effort)
                }
            }.pickerStyle(.menu).accessibilityIdentifier("workbench.effort")
            Button { authenticate(.catalog) } label: {
                HStack {
                    Label("刷新可用模型", systemImage: "arrow.clockwise")
                    Spacer()
                    if busy { ProgressView() }
                }
            }.disabled(busy)
            if let note = account?.catalogError {
                Text(note).font(.caption).foregroundStyle(Color.cream)
            }
            Toggle("设为此服务器的默认模型和强度", isOn: $rememberSelection)
            Button("恢复服务器默认") {
                model = ""
                effort = ""
                rememberSelection = true
            }
        } header: { Text("模型与推理") } footer: {
            Text("选项取决于当前账号。自填模型 ID 时可尝试不同强度。模型和强度可以按服务器记忆，长期授权需单独开启。")
        }
    }

    private func validateSelection() -> Bool {
        let value = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard SavedSelection.valid(value) else {
            problem = "请填写有效的模型 ID。以英文字母或数字开头，支持 . _ : + / -，最长 128 位。"
            return false
        }
        guard effort.isEmpty || strengths(value).contains(effort) else {
            problem = "请为此模型重新选择支持的推理强度。"
            return false
        }
        model = value
        problem = ""
        return true
    }

    private func saveDefaults() {
        SavedSelection(model: model, effort: effort).save(for: hub.selected)
    }

    private func useSavedDefaults() {
        let saved = SavedSelection.get(hub.selected)
        model = saved?.model ?? ""
        effort = saved?.effort ?? ""
    }

    private func select(_ task: Job?, keepDraft: Bool = true) {
        if keepDraft && (!input.isEmpty || !files.isEmpty) {
            if drafts.count >= 12, let old = drafts.keys.first { drafts[old] = nil }
            drafts[draftKey] = Draft(text: input.snapshot, files: files, model: model, effort: effort)
        } else {
            drafts[draftKey] = nil
        }
        let key = task?.id ?? "new"
        let draft = drafts.removeValue(forKey: key)
        revision &+= 1
        selected = task?.id
        journal = Journal()
        drained = false
        following = true
        composing = false
        problem = ""
        input.replace(with: draft?.text ?? "")
        files = draft?.files ?? []
        if mode == "full" { mode = "read" }
        minutes = task?.mode == "full" && task?.minutes == 0 && ownsGrant ? 0 : 5
        rememberSelection = task == nil
        if let draft {
            model = draft.model
            effort = draft.effort
        } else if let task {
            model = task.model
            effort = task.effort
        } else { useSavedDefaults() }
    }

    private func newJob() {
        guard !busy else { return }
        if selected != nil { select(nil) }
        composing = true
    }

    private func ask<T: Decodable & Sendable>(_ link: Channel, _ request: [String: Any]) async throws -> T {
        let reply = try await link.studioReply(request, as: T.self)
        guard hub.channel === link, hub.ready else { throw CancellationError() }
        if hub.locked {
            if let op=request["op"] as? String, ["start","steer","resume","approve","stop","grant_confirm","grant_revoke"].contains(op) {
                throw StudioError("服务器已收到操作。解锁后请核对会话与历史，避免重复提交。")
            }
            throw CancellationError()
        }
        return reply
    }

    private func perform(_ body: @escaping @MainActor (Channel) async throws -> Void) {
        guard !busy, !hub.locked, visible else { return }
        guard let link = hub.channel, hub.ready else { problem = "请先连接服务器。"; return }
        busy = true
        revision &+= 1
        problem = ""
        Task {
            defer { busy = false; refreshHistory = true; revision &+= 1 }
            do { try await body(link); networkIssue = "" }
            catch is CancellationError { }
            catch { problem = error.localizedDescription }
        }
    }

    private enum LoginAction { case refresh, catalog, device, api, logout }

    private func authenticate(_ action: LoginAction) {
        var packet: [String: Any] = ["op": "status"]
        switch action {
        case .refresh: break
        case .catalog: packet["refresh"] = true
        case .device: packet["op"] = "login"
        case .api:
            let value = key.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !value.isEmpty else { problem = "请填写 API Key。"; return }
            packet = ["op": "login", "key": value]
        case .logout: packet["op"] = "logout"
        }
        perform { link in
            let info: StudioAccount = try await ask(link, packet)
            copied = false
            applyAccount(info)
            key = ""
            if action == .logout || action == .device || action == .api {
                if info.persistentId == "", let server = hub.active { await Vault.shared.removeGrant(server.id) }
            }
            if action == .logout {
                drafts.removeAll()
                select(nil, keepDraft: false)
                jobs = []
            }
            if info.ready && (action == .device || action == .api) { panel = nil }
        }
    }

    private func attach(_ url: URL) {
        guard files.count < 12 else { problem = "每次最多添加 12 个附件。"; return }
        let name = url.lastPathComponent
        guard !name.hasPrefix("."), !name.hasPrefix("-"), !name.hasPrefix(" "),
              !name.hasSuffix(" "), name.utf8.count <= 218,
              name.range(of: #"^[\p{L}\p{N}_.() \-]{1,120}$"#, options: .regularExpression) != nil
        else { problem = "请使用简短的普通文件名，可包含中英文、数字、空格、下划线和括号。"; return }
        perform { link in
            let data = try await Task.detached(priority: .userInitiated) {
                let scoped = url.startAccessingSecurityScopedResource()
                defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                let input = try FileHandle(forReadingFrom: url)
                defer { try? input.close() }
                let limit = 24 * 1024 * 1024
                var content = Data()
                while let part = try input.read(upToCount: 262144), !part.isEmpty {
                    guard content.count + part.count <= limit else {
                        throw StudioError("单个附件上限为 24 MiB。")
                    }
                    content.append(part)
                }
                return content
            }.value
            guard hub.channel === link, hub.ready, visible, !hub.locked else { throw CancellationError() }
            let blob = try await link.putBlob(data)
            struct Attachment: Decodable, Sendable { let file: String }
            let saved: Attachment = try await ask(link, ["op": "upload", "blob": blob, "name": name])
            files.append(saved.file)
        }
    }

    private func applyAccount(_ info: StudioAccount) {
        if info.code != account?.code { copied = false }
        if info.ready && account?.code != nil && panel == .account { panel = nil }
        if !info.supportsFull && mode == "full" { mode = "read" }
        if remoteGrant != (info.persistentId ?? "") || !info.supportsLong {
            if minutes == 0 { minutes = 5 }
            if review != nil { review = nil }
        }
        if account != info { account = info }
    }

    private func send() {
        guard allowed, !busy, !input.isEmpty else { return }
        let append = job?.state == "running"
        let full = requestFull
        let existing = job
        if full && account?.supportsFull != true { problem = "此服务器不支持完全访问。"; return }
        let configure = !append && (job == nil || account?.upgraded == true)
        if configure && !validateSelection() { return }
        let text = input.snapshot
        let inputVersion = input.generation
        let sendRevision = revision &+ 1
        var request: [String: Any] = ["op":"start", "prompt": text, "files": files]
        if let task = existing {
            guard append || task.resumable else { return }
            request["op"] = append ? "steer" : "resume"
            request["id"] = task.id
            if append { request["after"] = journal.cursor }
        } else {
            request["mode"] = mode
            request["project"] = project.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if configure {
            request["model"] = model
            request["effort"] = effort
            if rememberSelection { saveDefaults() }
            if full { request["minutes"] = minutes }
        }
        composing = false
        perform { link in
            guard await WorkbenchInput.valid(text) else {
                throw StudioError("请输入 1 至 64000 个字符。已保留草稿，超出部分可改用附件。")
            }
            guard allowed, revision == sendRevision, selected == existing?.id,
                  input.generation == inputVersion, hub.channel === link else {
                throw StudioError("输入或会话已变化，未发送。请核对后再试。")
            }
            let long = full && (append ? existing?.minutes == 0 : (request["minutes"] as? Int) == 0)
            if long {
                let epoch = revision
                let grant = remoteGrant
                guard ownsGrant, let server = hub.active,
                      let token = await Vault.shared.grant(for: server, matching: grant) else {
                    throw StudioError("本机没有有效的长期授权。请刷新授权状态或选择限时时长。")
                }
                guard epoch == revision, hub.active == server, hub.channel === link, allowed,
                      selected == existing?.id, ownsGrant, remoteGrant == grant else { throw CancellationError() }
                request["grantToken"] = token
            } else if full && append, let task = existing {
                try await verifyFullAccess(link, task, steering: true)
                request["biometric"] = true
            }
            guard hub.channel === link, allowed, selected == existing?.id, revision == sendRevision,
                  input.generation == inputVersion else { throw CancellationError() }
            let reply: Job = try await ask(link, request)
            guard selected == existing?.id, input.generation == inputVersion else {
                throw StudioError("服务器已收到指令。已保留新草稿，原任务请在会话与历史中查看。")
            }
            if append {
                input.replace(with: "")
                files = []
            } else {
                select(reply, keepDraft: false)
            }
            merge(reply)
            following = true
        }
    }

    private func control(_ task: Job, _ operation: String, allow: Bool? = nil) {
        guard selected == task.id, allowed, !busy else { return }
        var request: [String: Any] = ["op": operation, "id": task.id, "after": journal.cursor]
        if let allow {
            guard let nonce = task.nonce, !nonce.isEmpty else { return }
            request["allow"] = allow
            request["nonce"] = nonce
        }
        perform { link in
            if allow == true && task.mode == "full" {
                try await verifyFullAccess(link, task, steering: false)
                request["biometric"] = true
            }
            guard hub.channel === link, !hub.locked, selected == task.id else { throw CancellationError() }
            let reply: Job = try await ask(link, request)
            merge(reply)
        }
    }

    // Every high-permission approval and steer gets its own short-lived context.
    // Never use device passcode fallback, the app's unlock, or a prior success.
    private func verifyFullAccess(_ link: Channel, _ task: Job, steering: Bool) async throws {
        guard task.mode == "full", account?.supportsFull == true, hub.channel === link, allowed,
              selected == task.id, let server = hub.active else { throw CancellationError() }
        let epoch = revision
        let reason = steering ? "向 \(server.host) 的完全访问任务追加本次指令" :
            "授权 \(server.host) 上的 Codex 完全访问 \(task.minutes ?? 5) 分钟"
        defer { GrantStep.clear() }
        try await verifyIdentity(reason, link: link, epoch: epoch)
        guard allowed, hub.active?.id == server.id, hub.channel === link,
              epoch == revision, account?.supportsFull == true, selected == task.id,
              job?.mode == "full", job?.state == (steering ? "running" : "approval"),
              job?.nonce == task.nonce, steering || task.nonce?.isEmpty == false else {
            throw StudioError("会话已变化，请重新核对任务后授权。")
        }
    }

    private func merge(_ task: Job) {
        guard task.id == selected else { return }
        let row = task.compact
        if let index = jobs.firstIndex(where: { $0.id == task.id }) {
            let previous = jobs[index]
            if row != previous {
                observed(previous, row)
                jobs[index] = row
            }
        } else { jobs.insert(row, at: 0) }
        if !task.events.isEmpty || task.tailTruncated == true {
            var next = journal
            next.append(task)
            journal = next
        }
        let complete = task.more != true
        if complete != drained { drained = complete }
    }

    private func mergeHistory(_ items: [Job]) {
        var seen = Set<String>()
        let rows = items.filter { seen.insert($0.id).inserted }
        guard jobs != rows else { return }
        let previous = Dictionary(jobs.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        for row in rows {
            if let before = previous[row.id] {
                if selected == row.id, before.live, !row.live { drained = false }
                observed(before, row)
            }
        }
        if let selected, !seen.contains(selected) {
            select(nil)
            problem = "此任务已不在服务器历史中。"
        }
        jobs = rows
    }

    // No SSH requests offscreen except a sparse history check for enabled
    // completion notifications. All asynchronous replies must match this epoch.
    private func monitor() async {
        var statusAt = Date.distantPast
        var historyAt = Date.distantPast
        while !Task.isCancelled && listening {
            guard let link = hub.channel else { return }
            let epoch = revision
            @MainActor func current() -> Bool {
                !Task.isCancelled && epoch == revision && !busy && scene == .active && hub.channel === link && !hub.locked
            }
            do {
                if current(), visible, Date() >= statusAt {
                    let info: StudioAccount = try await ask(link, ["op": "status"])
                    if current() {
                        applyAccount(info)
                        let next = info.ready ? 55.0 : (info.code == nil ? 7.0 : 2.2)
                        statusAt = Date().addingTimeInterval(next)
                    }
                }
                if current(), account?.ready == true, refreshHistory || Date() >= historyAt {
                    let reply: HistoryReply = try await ask(link, ["op": "history"])
                    if current() {
                        refreshHistory = false
                        mergeHistory(reply.tasks)
                        historyAt = Date().addingTimeInterval(anyActive ? 6 : 24)
                    }
                }
                if current(), account?.ready == true, visible, panel != .archive, let task = job,
                   !drained || task.live {
                    var packet: [String: Any] = ["op": "poll", "id": task.id, "after": journal.cursor]
                    if task.state != "approval" && journal.cursor == 0 && account?.upgraded == true { packet["tail"] = true }
                    let reply: Job = try await ask(link, packet)
                    if current() {
                        merge(reply)
                        if !drained && !reply.events.isEmpty {
                            try await Task.sleep(for: .milliseconds(60))
                            continue
                        }
                    }
                }
                if current(), !networkIssue.isEmpty { networkIssue = "" }
            } catch is CancellationError { return }
            catch {
                if current() { networkIssue = error.localizedDescription }
            }
            let seconds = !visible ? 12.0 : (!networkIssue.isEmpty ? 5.0 : (job?.live == true ? 0.9 : 2.2))
            do { try await Task.sleep(for: .seconds(seconds)) } catch { return }
        }
    }


    private func setAlerts(_ enabled: Bool) {
        if !enabled { notify = false; return }
        Task {
            let center = UNUserNotificationCenter.current()
            notify = (try? await center.requestAuthorization(options: [.alert, .sound])) == true
            if !notify { problem = "请在系统设置中允许云渡发送通知。" }
        }
    }

    private func observed(_ previous: Job, _ next: Job) {
        guard notify, previous.live, !next.live else { return }
        let content = UNMutableNotificationContent()
        content.title = "云渡 · Codex"
        content.body = "任务\(next.label)，打开工作台查看详情。"
        content.sound = .default
        let request = UNNotificationRequest(identifier: "yundu4." + next.id, content: content, trigger: nil)
        Task { try? await UNUserNotificationCenter.current().add(request) }
    }
}

@MainActor
private struct ArchiveReader: View {
    @EnvironmentObject private var hub: Hub
    let id: String
    @State private var starts = [0]
    @State private var page: Job?
    @State private var message = ""
    @State private var retry = 0
    @State private var loading = true

    var body: some View {
        VStack(spacing: 12) {
            if loading { ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity) }
            else if !message.isEmpty {
                Text(message).font(.footnote).foregroundStyle(Color.dusk)
                Button("重新加载") { retry &+= 1 }
                Spacer()
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                        ForEach(page?.events ?? []) { entry in StudioLine(entry: entry).equatable() }
                    }.padding()
                }.id(starts.last ?? 0)
            }
            HStack {
                Button("上一段") {
                    guard starts.count > 1 else { return }
                    starts.removeLast()
                }.disabled(loading || starts.count <= 1)
                Spacer()
                Text("第 \(starts.count) 段").font(.caption).foregroundStyle(Color.dusk)
                Spacer()
                Button("下一段") {
                    if let end = page?.events.last?.seq, end > (starts.last ?? 0) {
                        starts.append(end)
                    }
                }.disabled(loading || page?.more != true || page?.events.isEmpty != false)
            }.padding(.horizontal, 20).padding(.bottom, 12)
        }
        .task(id: "\(starts.last ?? 0).\(retry)") {
            guard let link = hub.channel else { message = "请重新连接服务器。"; loading = false; return }
            loading = true
            message = ""
            do {
                let response = try await link.studioReply(["op": "poll", "id": id, "after": starts.last ?? 0], as: Job.self)
                guard !Task.isCancelled, hub.channel === link, !hub.locked, response.id == id else { return }
                page = response
            } catch {
                guard !Task.isCancelled else { return }
                message = error.localizedDescription
            }
            loading = false
        }
    }
}

private struct UserCommandLine: View {
    let text: String
    @State private var expanded = false

    var body: some View {
        if text.utf8.count > 1200 || text.utf8.filter({ $0 == 10 }).count > 10 {
            VStack(alignment: .leading, spacing: 9) {
                if expanded {
                    CommandReader(text: text).frame(height: 270)
                } else {
                    Text(verbatim: String(text.prefix(220))).lineLimit(5)
                }
                Button {
                    expanded.toggle()
                } label: {
                    Label(expanded ? "收起指令" : "查看完整指令", systemImage: expanded ? "chevron.up" : "doc.text")
                        .font(.footnote.weight(.medium)).foregroundStyle(Color.cream)
                }
            }
        } else {
            Text(verbatim: text).textSelection(.enabled)
        }
    }
}

private struct StudioLine: View, Equatable {
    let entry: Entry

    var body: some View {
        switch entry.kind {
        case "user":
            UserCommandLine(text: entry.text)
                .padding(.horizontal, 15).padding(.vertical, 11)
                .background(Color.lilac.opacity(0.17), in: RoundedRectangle(cornerRadius: 17))
                .frame(maxWidth: .infinity, alignment: .trailing)
        case "status", "error":
            Label(entry.text, systemImage: entry.kind == "error" ? "exclamationmark.triangle" : "circle.dotted")
                .font(.footnote).foregroundStyle(entry.kind == "error" ? Color.pink : Color.dusk)
        case "output":
            Text(verbatim: entry.text).font(.caption.monospaced()).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .foregroundStyle(Color.mint.opacity(0.92))
                .padding(.leading, 12).padding(.vertical, 2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .overlay(alignment: .leading) { Rectangle().fill(Color.mint.opacity(0.35)).frame(width: 1) }
        case "command", "change":
            DisclosureGroup {
                ScrollView(.horizontal) {
                    Text(verbatim: entry.text).font(.caption.monospaced()).textSelection(.enabled)
                        .padding(.vertical, 6)
                }
            } label: {
                Label(String(entry.text.prefix(120).prefix(while: { !$0.isNewline })),
                      systemImage: entry.kind == "change" ? "doc.badge.gearshape" : "terminal")
                    .font(.caption.monospaced()).lineLimit(1).foregroundStyle(Color.lilac)
            }
        default:
            Text(verbatim: entry.text).lineSpacing(5).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}


#if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
// The risk view invokes the actual submit action both early and twice after
// the deadline. Only the test server and the biometric result are simulated.
private extension Workbench {
    func checkGrantFlow() async {
        let server = GrantFixture.host
        func waitFor(_ stage: String, _ check: @MainActor () -> Bool) async throws {
            GrantFixture.mark(stage)
            for _ in 0..<300 {
                if check() { return }
                try await Task.sleep(for: .milliseconds(100))
            }
            throw StudioError(stage)
        }
        do {
            guard DeviceIdentity.hasUsage, !DeviceIdentity.validUsage(nil),
                  !DeviceIdentity.validUsage("   ") else { GrantFixture.mark("usage-failed"); return }
            guard await GrantIdentity.negativeCheck(), GrantStep.previous() == nil else {
                GrantFixture.mark("biometry-callback-failed"); return
            }
            try await waitFor("waiting-for-account") { allowed && account?.supportsLong == true && !busy }
            panel = .settings
            mode = "full"
            try await Task.sleep(for: .seconds(1))
            for attempt in 1...2 {
                prepareLong()
                try await waitFor("prepare-\(attempt)") { review != nil }
                try await waitFor("confirm-\(attempt)") { review == nil && !busy }
                guard panel == .settings, hub.grantIdentity.idle, await GrantFixture.shared.correct(attempt) else {
                    GrantFixture.mark("invalid-callback-\(attempt)"); return
                }
                if attempt == 1 {
                    guard !ownsGrant && !problem.isEmpty && minutes == 5 else {
                        GrantFixture.mark("cancel-failed"); return
                    }
                    try await Task.sleep(for: .milliseconds(400))
                }
            }
            guard ownsGrant && minutes == 0, !remoteGrant.isEmpty, problem.isEmpty else {
                GrantFixture.mark("grant-state-failed"); return
            }
            let id = remoteGrant
            guard let token = await Vault.shared.grant(for: server, matching: id),
                  GrantToken.identifier(token) == id else { GrantFixture.mark("keychain-failed"); return }
            panel = nil
            try await Task.sleep(for: .seconds(1))
            panel = .account
            try await Task.sleep(for: .milliseconds(700))
            revokeLong(id)
            try await waitFor("revoke") { !busy && remoteGrant.isEmpty }
            guard await GrantFixture.shared.correct(3),
                  await Vault.shared.grant(for: server, matching: id) == nil,
                  !ownsGrant, minutes == 5, mode == "read" else { GrantFixture.mark("revoke-failed"); return }
            panel = nil
            try await Task.sleep(for: .milliseconds(600))
            if !GrantFixture.manual {
                try await waitFor("editor-mounted") { allowed && !busy && input.mounted }
                let expected = GrantFixture.longPrompt
                guard expected.unicodeScalars.count == 64_000,
                      await WorkbenchInput.valid(expected),
                      !(await WorkbenchInput.valid(expected + "尾")),
                      !(await WorkbenchInput.valid("  \t \n")) else {
                    GrantFixture.mark("length-failed"); return
                }
                // Deliver a mixed-script paste through the mounted UITextView's
                // delegate, then drive the production send action twice.
                input.simulateEdit(expected)
                guard !input.isEmpty, input.rows == 5, input.snapshot == expected else {
                    GrantFixture.mark("paste-failed"); return
                }
                send()
                try await waitFor("first-send-preserves-draft") { !busy }
                guard input.snapshot == expected, problem == "离线重试验证" else {
                    GrantFixture.mark("preserve-draft-failed"); return
                }
                send()
                try await waitFor("retry-large-input") { !busy }
                guard problem.isEmpty, input.isEmpty, input.snapshot.isEmpty,
                      journal.cursor == 16, journal.lines.count == 1,
                      journal.lines.first?.text.utf8.elementsEqual(expected.utf8) == true,
                      await GrantFixture.shared.receivedExactlyTwice() else {
                    GrantFixture.mark("long-prompt-failed"); return
                }
                try Data("Long prompt 64000 OK".utf8).write(
                    to: URL.documentsDirectory.appendingPathComponent("long-prompt"), options: .atomic)
            }
            grantCheckPassed = true
            GrantFixture.mark("passed")
        } catch {
            GrantFixture.mark("failed-" + error.localizedDescription)
        }
    }
}
#endif
