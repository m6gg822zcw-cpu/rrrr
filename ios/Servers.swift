import SwiftUI
import UniformTypeIdentifiers

struct ServerList:View {
    @EnvironmentObject private var hub:Hub
    @Environment(\.dismiss) private var dismiss
    @State private var removing:Server?
    var body:some View {
        NavigationStack {
            List {
                Section {
                    ForEach(hub.servers) { s in
                        HStack {
                            Button {
                                hub.pick(s); dismiss()
                            } label: {
                                HStack {
                                    Image(systemName:s.id==hub.selected ? "checkmark.circle.fill":"server.rack")
                                    VStack(alignment:.leading,spacing:5) {
                                        Text(s.name).font(.headline).foregroundStyle(.white)
                                        Text(s.host).font(.caption.monospaced()).foregroundStyle(Color.dusk)
                                    }
                                    Spacer()
                                }.contentShape(Rectangle())
                            }.buttonStyle(.plain)
                            Menu {
                                Button("编辑连接") { edit(s) }
                                Button("从手机移除",role:.destructive) { removing=s }
                            } label: { Image(systemName:"ellipsis").padding(12) }
                        }
                    }
                    Button { edit(nil) } label: { Label("添加服务器",systemImage:"plus") }
                } footer:{
                    Text("每台主机独立保存登录信息与网页会话。移除连接不会卸载服务器上的云渡。")
                }.listRowBackground(Color.panel)
            }.scrollContentBackground(.hidden).background(Aurora())
            .navigationTitle("服务器").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement:.confirmationAction) { Button("完成") { dismiss() } } }
            .alert("从手机移除此连接和凭据？",isPresented:Binding(get:{removing != nil},set:{if !$0 { removing=nil }}),presenting:removing) { node in
                Button("移除",role:.destructive) { Task { await hub.erase(node) } }
                Button("取消",role:.cancel) { }
            }
        }
    }
    func edit(_ s:Server?) {
        dismiss()
        Task { try? await Task.sleep(for:.milliseconds(380)); if !hub.locked && !Task.isCancelled { hub.edit(s) } }
    }
}
struct ServerEditor:View {
    @EnvironmentObject private var hub:Hub
    @Environment(\.dismiss) private var dismiss
    let initial:Server?
    @State private var node:Server
    @State private var port:String
    @State private var entry=VaultEntry()
    @State private var busy=false
    @State private var importing=false
    @State private var errorText=""
    @State private var pendingPin:String?
    @State private var saved=false
    @State private var validating: Task<Void,Never>?
    @State private var importingFile: Task<Void,Never>?
    @State private var activeLink:Channel?
    @State private var loadingEntry=false
    init(initial:Server?) {
        self.initial=initial
        _node=State(initialValue:initial ?? Server())
        _port=State(initialValue:String(initial?.port ?? 22))
    }
    var body:some View {
        NavigationStack {
            ScrollView {
                VStack(alignment:.leading,spacing:17) {
                    Kicker("SSH 连接")
                    TextField("名称 · 可选",text:$node.name).inputLook()
                    HStack {
                        TextField("主机 IP 或域名",text:$node.host).keyboardType(.URL).inputLook()
                        TextField("端口",text:$port).keyboardType(.numberPad).inputLook().frame(width:88)
                    }
                    TextField("SSH 用户名",text:$node.user).inputLook()
                    Picker("验证方式",selection:$node.useKey) {
                        Text("密码").tag(false)
                        Text("Ed25519 私钥").tag(true)
                    }.pickerStyle(.segmented).onChange(of:node.useKey) { _,_ in entry.secret="" }
                    if node.useKey {
                        SecureField("粘贴未加密的 OpenSSH 私钥",text:$entry.secret).inputLook()
                        Button { importing=true } label: { Label("从文件导入私钥",systemImage:"doc.badge.plus") }
                    } else {
                        SecureField("SSH 登录密码",text:$entry.secret).textContentType(.password).inputLook()
                    }
                    if node.user != "root" { SecureField("sudo 密码 · 免密时留空",text:$entry.sudo).inputLook() }
                    Kicker("网站与部署")
                    TextField("https://服务器地址:8443",text:$node.origin).keyboardType(.URL).inputLook()
                    TextField("旧站绝对路径 · 默认自动识别",text:$node.site).inputLook()
                    Text("网页地址留空时使用 SSH 主机和 8443 端口。登录凭据保存在此设备的钥匙串。连接后会上传云渡管理程序到主目录，部署操作另行确认。").font(.footnote).foregroundStyle(Color.dusk).lineSpacing(3)
                    if !errorText.isEmpty { Text(errorText).font(.footnote).foregroundStyle(.orange).textSelection(.enabled) }
                    if let pin=initial?.pin, !pin.isEmpty {
                        Text(pin).font(.caption2.monospaced()).foregroundStyle(Color.dusk).textSelection(.enabled)
                    }
                    Button { startCheck() } label: {
                        if busy { ProgressView().tint(Color.ink) } else { Text("验证并连接") }
                    }.buttonStyle(Gilt())
                }.disabled(busy || loadingEntry).padding(21).frame(maxWidth:640)
            }.scrollDismissesKeyboard(.interactively).background(Aurora())
            .navigationTitle(initial==nil ? "添加服务器":"连接设置").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement:.cancellationAction) { Button("取消") { reset(); dismiss() } } }
            .fileImporter(isPresented:$importing,allowedContentTypes:[.data]) { result in
                importingFile?.cancel()
                importingFile=Task {
                    do {
                        let file=try result.get()
                        let pem=try await Task.detached(priority:.userInitiated) {
                            let opened=file.startAccessingSecurityScopedResource()
                            defer { if opened { file.stopAccessingSecurityScopedResource() } }
                            let handle=try FileHandle(forReadingFrom:file)
                            defer { try? handle.close() }
                            guard let data=try handle.read(upToCount:16385), data.count<=16384,
                                  let key=String(data:data,encoding:.utf8) else { throw Notice("请选择有效的 OpenSSH 私钥文件。") }
                            return key
                        }.value
                        if !Task.isCancelled && !busy && node.useKey { entry.secret=pem }
                    } catch { if !Task.isCancelled { errorText=error.localizedDescription } }
                }
            }
            .alert("核对 SSH 主机指纹",isPresented:Binding(get:{pendingPin != nil},set:{if !$0 { pendingPin=nil }}),presenting:pendingPin) { pin in
                Button("已核对，信任并连接") { startCheck(accepted:pin) }
                Button("取消",role:.cancel) {}
            } message:{ pin in Text("\(node.host)\n\n\(pin)\n\n请与云服务器控制台提供的主机公钥指纹逐字核对。") }
        }
        .privacySensitive().interactiveDismissDisabled(busy)
        .task {
            guard let s=initial,!saved else { return }
            loadingEntry=true
            defer { loadingEntry=false }
            let value=try? await Vault.shared.read(s.id)
            if !Task.isCancelled { entry=value ?? VaultEntry(); saved=true }
        }
        .onDisappear { if !importing { reset() } }
    }
    private func reset() {
        validating?.cancel(); importingFile?.cancel()
        if let link=activeLink { activeLink=nil; Task { await link.close() } }
    }
    private func startCheck(accepted:String?=nil) {
        guard !busy else { return }
        validating=Task { await check(accepted:accepted) }
    }
    @MainActor func check(accepted:String?=nil) async {
        guard !busy && !Task.isCancelled && !hub.locked else { return }
        busy=true; errorText=""
        defer { busy=false }
        var s=node
        s.host=s.host.trimmingCharacters(in:.whitespacesAndNewlines).lowercased()
        s.user=s.user.trimmingCharacters(in:.whitespacesAndNewlines)
        s.site=s.site.trimmingCharacters(in:.whitespacesAndNewlines)
        s.origin=s.origin.trimmingCharacters(in:.whitespacesAndNewlines)
        while s.origin.hasSuffix("/") { s.origin.removeLast() }
        if s.origin.hasSuffix("/nebula") { s.origin.removeLast(7) }
        guard let n=Int(port), (1...65535).contains(n), !s.host.isEmpty, !entry.secret.isEmpty, !s.user.isEmpty,
              s.host.range(of:"^[a-z0-9.-]+$",options:.regularExpression) != nil else { errorText="请检查 SSH 主机、端口、用户名和凭据。";return }
        s.port=n
        guard let url=URL(string:s.base,encodingInvalidCharacters:false),url.scheme=="https",url.host != nil,
              url.user==nil,url.password==nil,url.query==nil,url.fragment==nil,url.path.isEmpty,
              (1...65535).contains(url.port ?? 443) else { errorText="网页地址应为 HTTPS 域名或 IP，可带端口。"; return }
        if let old=initial, old.host != s.host || old.port != s.port || old.user != s.user {
            errorText="主机、端口或用户变化时，请添加新连接，避免把已有的登录凭据发送至其他主机。";return
        }
        s.pin=accepted ?? initial?.pin ?? ""
        if s.name.isEmpty { s.name=s.host }
        let link=Channel(s,entry:entry)
        activeLink=link
        do {
            try await link.prepare()
            try Task.checkCancellation()
            guard !s.pin.isEmpty else { throw Notice("未验证主机指纹。") }
            if let old=initial, old.base != s.base { await WebConsole.clear(id:old.id) }
            try Task.checkCancellation()
            activeLink=nil
            try await hub.save(s,entry:entry,link:link)
            dismiss()
        } catch let err as HostKeyChallenge {
            if !Task.isCancelled { pendingPin=err.fingerprint }
            activeLink=nil; await link.close()
        } catch {
            if !Task.isCancelled { errorText=error.localizedDescription }
            activeLink=nil; await link.close()
        }
    }
}
struct JobTile:View {
    let job:InstallJob
    var body:some View {
        VStack(alignment:.leading,spacing:11) {
            HStack {
                Text(job.busy ? "部署进行中":job.state=="done" ? "任务已完成":"操作未完成").font(.headline)
                Spacer()
                Text("\(job.progress)%").font(.footnote.monospacedDigit())
            }.foregroundStyle(job.state=="failed" ? Color.orange:Color.cream)
            ProgressView(value:Double(job.progress),total:100).tint(Color.cream)
            Text(job.logs.last ?? "读取任务中").font(.footnote).foregroundStyle(Color.dusk).multilineTextAlignment(.leading)
        }.slab()
    }
}
