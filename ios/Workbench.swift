import SwiftUI
import UserNotifications
import UniformTypeIdentifiers

private let taskModes = ["read": "只读检查", "write": "编辑副本", "deploy": "发布准备"]
private let effortNames = ["": "自动", "none": "关闭", "minimal": "极低", "low": "低",
                           "medium": "中", "high": "高", "xhigh": "极高"]

private struct StudioError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

private struct Job: Identifiable, Decodable {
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
    let events: [Entry]
    let more: Bool?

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

private struct Entry: Identifiable, Decodable {
    let seq: Int
    let kind: String
    var text: String
    var id: Int { seq }
}

private struct HistoryReply: Decodable { let tasks: [Job] }

private struct StudioAccount: Decodable {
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
    case account, settings, history
    var id: String { rawValue }
}

@MainActor
struct Workbench: View {
    @EnvironmentObject private var hub: Hub
    @Environment(\.scenePhase) private var scene
    @AppStorage("yundu4.codex.notify") private var notify = false
    @State private var account: StudioAccount?
    @State private var jobs: [Job] = []
    @State private var selected: String?
    @State private var entries: [Entry] = []
    @State private var cursor = 0
    @State private var drained = false
    @State private var following = true
    @State private var mode = "read"
    @State private var model = ""
    @State private var effort = ""
    @State private var project = ""
    @State private var prompt = ""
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
    @FocusState private var composing: Bool

    private var job: Job? { jobs.first { $0.id == selected } }
    private var isAuthorized: Bool { account?.ready == true }
    private var anyActive: Bool { jobs.contains { $0.live } }
    private var visible: Bool { hub.tab == 2 }
    private var listening: Bool {
        hub.ready && !hub.locked && scene == .active && (visible || anyActive || account?.code != nil)
    }
    private var errorText: String { problem.isEmpty ? networkIssue : problem }

    var body: some View {
        VStack(spacing: 0) {
            header
            if !errorText.isEmpty && hub.ready && panel == nil { warning }
            if !hub.ready || !isAuthorized {
                ScrollView {
                    landing.padding(.horizontal, 24).padding(.vertical, 36)
                }
            } else {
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
        .frame(maxWidth: 820, maxHeight: .infinity)
        .tint(Color.cream)
        .privacySensitive()
        .task(id: "\(listening)-\(visible)-\(selected ?? "")") {
            if listening { await monitor() }
        }
        .onChange(of: hub.ready) { _, ready in
            if !ready {
                revision += 1
                panel = nil
                account = nil
                networkIssue = ""
            }
        }
        .onChange(of: hub.tab) { _, tab in if tab != 2 { composing = false } }
        .sheet(item: $panel, onDismiss: { key = ""; manualKey = false }) { item in
            sheet(item)
        }
        .fileImporter(isPresented: $importFile, allowedContentTypes: [.data]) { result in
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
        } message: { _ in Text("已写入工作副本的更改会保留。") }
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
                    }.accessibilityLabel("任务历史")
                }
                Button { panel = .account } label: {
                    Image(systemName: "person.crop.circle").font(.title2).frame(height: 44)
                }.accessibilityLabel("Codex 授权与通知")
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
                }.buttonStyle(Gilt())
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
            if let job {
                HStack {
                    Text(job.label).foregroundStyle(job.color).fontWeight(.semibold)
                    Text(job.summary).lineLimit(1).minimumScaleFactor(0.7)
                    Spacer(minLength: 4)
                    if ["running", "queued"].contains(job.state) {
                        Button("停止", role: .destructive) { stopJob = job }.disabled(busy)
                    }
                }
                .font(.caption).foregroundStyle(Color.dusk)
                .padding(.horizontal, 18).padding(.vertical, 10)
            }
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        if job == nil { suggestions }
                        ForEach(entries) { entry in StudioLine(entry: entry) }
                        if job != nil && !drained && entries.isEmpty {
                            ProgressView().frame(maxWidth: .infinity)
                        }
                        Color.clear.frame(height: 4).id("bottom")
                    }.padding(.horizontal, 18).padding(.top, 10)
                }
                .scrollDismissesKeyboard(.interactively)
                .simultaneousGesture(DragGesture(minimumDistance: 16).onChanged {
                    if $0.translation.height > 8 { following = false }
                })
                .overlay(alignment: .bottomTrailing) {
                    if !following && !entries.isEmpty {
                        Button {
                            following = true
                            proxy.scrollTo("bottom", anchor: .bottom)
                        } label: {
                            Image(systemName: "arrow.down").padding(12).background(.regularMaterial, in: Circle())
                        }.padding().accessibilityLabel("跟随最新消息")
                    }
                }
                .onChange(of: cursor) { _, _ in
                    if following { proxy.scrollTo("bottom", anchor: .bottom) }
                }
                .onChange(of: composing) { _, focused in
                    if focused && following { proxy.scrollTo("bottom", anchor: .bottom) }
                }
            }
        }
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
            if prompt.isEmpty {
                ForEach(["检查项目依赖，列出部署前的风险", "检查流式输出为什么可能延迟", "梳理登录流程和失败任务清理逻辑"], id: \.self) { suggestion in
                    Button {
                        prompt = suggestion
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

    private func approval(_ task: Job) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(task.approval ?? "允许修改工作副本并进行测试？")
                .font(.callout).foregroundStyle(Color.cream)
            HStack {
                Button("拒绝", role: .destructive) { control(task, "approve", allow: false) }
                Spacer()
                Button("同意准备变更") { control(task, "approve", allow: true) }
                    .buttonStyle(.borderedProminent).foregroundStyle(Color.ink)
            }.disabled(busy || task.nonce == nil || !drained)
        }.padding(18).background(Color.lilac.opacity(0.08))
    }

    private var actionName: String {
        if let job { return job.state == "running" ? "追加指令" : "继续会话" }
        return "发送指令"
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 9) {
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
            TextField(job == nil ? "向 Codex 描述任务…" : actionName + "…", text: $prompt, axis: .vertical)
                .focused($composing).lineLimit(1...5).textInputAutocapitalization(.never)
                .autocorrectionDisabled().disabled(busy).padding(.vertical, 7)
            HStack(spacing: 14) {
                Button { importFile = true } label: {
                    Image(systemName: "paperclip").frame(width: 30, height: 40)
                }
                .disabled(busy || files.count >= 12 || jobs.contains { $0.state == "running" })
                .accessibilityLabel("上传附件，每个最多 24 MiB")
                if job == nil {
                    Button { composing = false; panel = .settings } label: {
                        Label(taskModes[mode] ?? mode, systemImage: "slider.horizontal.3")
                    }.font(.subheadline).disabled(busy)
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
                .disabled(busy || prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                .opacity(busy || prompt.isEmpty ? 0.48 : 1)
                .accessibilityLabel(actionName)
            }
        }
        .padding(.horizontal, 15).padding(.vertical, 10)
        .background(Color.ink.opacity(0.85), in: RoundedRectangle(cornerRadius: 20))
        .overlay(RoundedRectangle(cornerRadius: 20).stroke(Color.lilac.opacity(0.30), lineWidth: 0.75))
        .padding(.horizontal, 12).padding(.vertical, 8)
    }

    private func sheet(_ item: StudioPanel) -> some View {
        NavigationStack {
            VStack(spacing: 0) {
                if !errorText.isEmpty { warning }
                Form {
                    switch item {
                    case .history: historyPanel
                    case .account: accountPanel
                    case .settings: optionsPanel
                    }
                }
                .scrollDismissesKeyboard(.interactively)
                .scrollContentBackground(.hidden)
            }
            .background(Color.ink.ignoresSafeArea())
            .navigationTitle(item == .history ? "任务历史" : item == .account ? "授权与通知" : "任务设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("完成") { panel = nil } }
            }
            .alert("在服务器上退出 Codex？", isPresented: $confirmLogout) {
                Button("退出登录", role: .destructive) { authenticate(.logout) }
                Button("取消", role: .cancel) {}
            } message: { Text("任务历史和工作副本会保留。") }
        }
        .tint(Color.cream).preferredColorScheme(.dark)
        .presentationDetents([.large])
    }

    @ViewBuilder private var historyPanel: some View {
        Section {
            if jobs.isEmpty { Text("暂无任务").foregroundStyle(Color.dusk) }
            ForEach(jobs) { row in
                Button {
                    select(row)
                    panel = nil
                } label: {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(row.title.isEmpty ? "未命名任务" : row.title)
                            .font(.body).lineLimit(2).foregroundStyle(.white)
                        HStack {
                            Text(row.label).foregroundStyle(row.color)
                            Text(taskModes[row.mode] ?? row.mode)
                            Spacer()
                            Text(Date(timeIntervalSince1970: row.created), format: .dateTime.month().day().hour().minute())
                        }.font(.caption).foregroundStyle(Color.dusk)
                    }
                }.disabled(busy)
            }
        } footer: {
            Text("服务器保留最近 160 条任务。打开记录后可查看过程，并在可用的会话中继续。")
        }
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
        Section {
            Toggle("任务完成提醒", isOn: Binding(get: { notify }, set: setAlerts))
        } footer: {
            Text("仅当 App 正在检查任务并发现状态变化时发送本地通知。iOS 暂停 App 时无法实时提醒。")
        }
    }

    @ViewBuilder private var optionsPanel: some View {
        Section {
            Picker("任务模式", selection: $mode) {
                ForEach(["read","write","deploy"], id: \.self) { Text(taskModes[$0] ?? $0).tag($0) }
            }
            Text(mode == "read" ? "检查项目，不修改文件。" :
                 mode == "write" ? "允许修改工作副本和执行测试。" :
                 "每次需确认，允许修改副本与测试。生产发布仍需另行执行。")
                .font(.footnote).foregroundStyle(Color.dusk)
            TextField("项目目录，留空使用工作区根目录", text: $project)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
        } header: { Text("工作范围") } footer: {
            Text("填写服务器工作副本中已有的相对目录。附件最多 12 个，每个 24 MiB，选择后会立即上传至工作副本，移除引用不会删除文件。请勿上传凭据。")
        }
        Section("推理设置") {
            Picker("模型", selection: $model) {
                Text("服务器默认").tag("")
                ForEach(Array(Set(account?.models ?? []).union(model.isEmpty ? [] : [model])).sorted(),
                        id: \.self) { Text($0).tag($0) }
            }
            TextField("也可手动填写模型 ID", text: $model)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
            Picker("推理强度", selection: $effort) {
                ForEach(["", "none", "minimal", "low", "medium", "high", "xhigh"], id: \.self) {
                    Text(effortNames[$0] ?? $0).tag($0)
                }
            }
            Text("可用模型和强度由当前 Codex 账号决定。继续会话时沿用原设置。")
                .font(.footnote).foregroundStyle(Color.dusk)
        }
    }

    private func select(_ task: Job?) {
        revision += 1
        selected = task?.id
        entries = []
        cursor = 0
        drained = false
        following = true
        composing = false
        problem = ""
    }

    private func newJob() { select(nil) }

    private func ask<T: Decodable>(_ link: Channel, _ request: [String: Any]) async throws -> T {
        let reply = try await link.agent(request)
        guard hub.channel === link, hub.ready else { throw CancellationError() }
        if reply["ok"] as? Bool == false {
            throw StudioError(reply["error"] as? String ?? "请求失败，请检查工作台。")
        }
        do { return try JSONDecoder().decode(T.self, from: JSONSerialization.data(withJSONObject: reply)) }
        catch { throw StudioError("工作台回复格式不兼容，请检查服务版本。") }
    }

    private func perform(_ body: @escaping @MainActor (Channel) async throws -> Void) {
        guard !busy else { return }
        guard let link = hub.channel, hub.ready else { problem = "请先连接服务器。"; return }
        busy = true
        revision += 1
        problem = ""
        Task {
            defer { busy = false; revision += 1 }
            do { try await body(link); networkIssue = "" }
            catch is CancellationError { }
            catch { problem = error.localizedDescription }
        }
    }

    private enum LoginAction { case refresh, device, api, logout }

    private func authenticate(_ action: LoginAction) {
        var packet: [String: Any] = ["op": "status"]
        switch action {
        case .refresh: break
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
            account = info
            key = ""
            if action == .logout {
                model = ""
                newJob()
            }
            if info.ready && action != .refresh { panel = nil }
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
            guard hub.channel === link, hub.ready else { throw CancellationError() }
            let blob = try await link.putBlob(data)
            struct Attachment: Decodable { let file: String }
            let saved: Attachment = try await ask(link, ["op": "upload", "blob": blob, "name": name])
            files.append(saved.file)
        }
    }

    private func send() {
        let text = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.unicodeScalars.count <= 64000 else {
            problem = "请输入 1 至 64000 个字符。"; return
        }
        var request: [String: Any] = ["op":"start", "prompt": text, "files": files]
        let append = job?.state == "running"
        if let task = job {
            guard append || task.resumable else { return }
            request["op"] = append ? "steer" : "resume"
            request["id"] = task.id
            if append { request["after"] = cursor }
        } else {
            request["mode"] = mode
            request["model"] = model.trimmingCharacters(in: .whitespacesAndNewlines)
            request["effort"] = effort
            request["project"] = project.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        composing = false
        perform { link in
            let reply: Job = try await ask(link, request)
            if !append { select(reply) }
            merge(reply)
            prompt = ""
            files = []
            following = true
        }
    }

    private func control(_ task: Job, _ operation: String, allow: Bool? = nil) {
        guard selected == task.id else { return }
        var request: [String: Any] = ["op": operation, "id": task.id, "after": cursor]
        if let allow {
            guard let nonce = task.nonce, !nonce.isEmpty else { return }
            request["allow"] = allow
            request["nonce"] = nonce
        }
        perform { link in
            let reply: Job = try await ask(link, request)
            merge(reply)
        }
    }

    private func merge(_ task: Job) {
        guard task.id == selected else { return }
        if let index = jobs.firstIndex(where: { $0.id == task.id }) {
            observed(jobs[index], task)
            jobs[index] = task
        } else { jobs.insert(task, at: 0) }
        for entry in task.events where entry.seq > cursor {
            cursor = entry.seq
            if entry.kind == "message", entries.last?.kind == "message",
               let last = entries.indices.last, entries[last].text.count < 8000 {
                entries[last].text += entry.text
            } else { entries.append(entry) }
        }
        drained = task.more != true
    }

    // A single poller handles cursor pagination, device authorization and other jobs.
    // The revision guard discards replies overtaken by explicit actions or task changes.
    private func monitor() async {
        var statusAt = Date.distantPast
        var historyAt = Date.distantPast
        while !Task.isCancelled && listening {
            guard let link = hub.channel else { return }
            let epoch = revision
            @MainActor func current() -> Bool { !Task.isCancelled && epoch == revision && !busy }
            do {
                if current(), Date() >= statusAt {
                    let info: StudioAccount = try await ask(link, ["op": "status"])
                    if current() {
                        if info.code != account?.code { copied = false }
                        if info.ready && account?.code != nil && panel == .account { panel = nil }
                        account = info
                        statusAt = Date().addingTimeInterval(info.ready ? 55 : 6)
                    }
                }
                if current(), account?.code != nil {
                    statusAt = .distantPast
                }
                if current(), account?.installed == true, Date() >= historyAt {
                    let reply: HistoryReply = try await ask(link, ["op": "history"])
                    if current() {
                        for row in reply.tasks {
                            if let previous = jobs.first(where: { $0.id == row.id }) {
                                // History carries metadata only. Read the terminal tail even
                                // if a history refresh won the race with our cursor poll.
                                if selected == row.id && previous.live && !row.live { drained = false }
                                observed(previous, row)
                            }
                        }
                        if let selected, !reply.tasks.contains(where: { $0.id == selected }) {
                            newJob()
                            problem = "此任务已不在服务器历史中。"
                        }
                        jobs = reply.tasks
                        historyAt = Date().addingTimeInterval(anyActive ? 6 : 24)
                    }
                }
                if current(), let task = job, !drained || task.live {
                    let reply: Job = try await ask(link, ["op": "poll", "id": task.id, "after": cursor])
                    if current() {
                        merge(reply)
                        if !drained { continue }
                    }
                }
                if current() { networkIssue = "" }
            } catch is CancellationError { return }
            catch {
                if current() { networkIssue = error.localizedDescription }
            }
            let pause = !networkIssue.isEmpty ? 6.0 : (job?.live == true ? 1.1 : 2.2)
            do { try await Task.sleep(for: .seconds(pause)) } catch { return }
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

private struct StudioLine: View {
    let entry: Entry

    var body: some View {
        switch entry.kind {
        case "user":
            Text(verbatim: entry.text).textSelection(.enabled)
                .padding(.horizontal, 15).padding(.vertical, 11)
                .background(Color.lilac.opacity(0.17), in: RoundedRectangle(cornerRadius: 17))
                .frame(maxWidth: .infinity, alignment: .trailing)
        case "status", "error":
            Label(entry.text, systemImage: entry.kind == "error" ? "exclamationmark.triangle" : "circle.dotted")
                .font(.footnote).foregroundStyle(entry.kind == "error" ? Color.pink : Color.dusk)
        case "command", "change":
            DisclosureGroup {
                ScrollView(.horizontal) {
                    Text(verbatim: entry.text).font(.caption.monospaced()).textSelection(.enabled)
                        .padding(.vertical, 6)
                }
            } label: {
                Label(entry.text.components(separatedBy: .newlines).first ?? "",
                      systemImage: entry.kind == "change" ? "doc.badge.gearshape" : "terminal")
                    .font(.caption.monospaced()).lineLimit(1).foregroundStyle(Color.lilac)
            }
        default:
            Text(verbatim: entry.text).lineSpacing(5).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}
