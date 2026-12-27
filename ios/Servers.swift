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
struct DeployPage:View {
    @EnvironmentObject var hub:Hub
    @Environment(\.dismiss) private var dismiss
    @State private var email=""
    @State private var password=""
    @State private var agreed=false
    @State private var action:String?
    var fresh:Bool { hub.health?.site.isEmpty==true }
    let labels=["install":"一键部署","codex":"仅安装或更新 Codex 工作台","backup":"创建私有备份","restart":"重启云渡服务","upgrade":"应用内置网关版本","rollback":"回滚站点代码","publish":"发布 Codex 修改"]
    var unavailable:Bool { !hub.ready || hub.busy || hub.job?.busy==true }
    var body:some View {
        NavigationStack {
            ScrollView {
                VStack(alignment:.leading,spacing:20) {
                    Text(hub.active?.name ?? "未连接").font(.title2.bold())
                    Text(hub.active?.base ?? "").font(.caption.monospaced()).foregroundStyle(Color.dusk).textSelection(.enabled)
                    if let issue=hub.issue { Text(issue).foregroundStyle(.orange).font(.footnote) }
                    if hub.busy { ProgressView("校验并提交安装资源…") }
                    if let job=hub.job {
                        JobTile(job:job)
                        DisclosureGroup("查看全部步骤") {
                            VStack(alignment:.leading,spacing:9) {
                                ForEach(Array(job.logs.enumerated()),id:\.offset) { i,line in
                                    Text("\(i+1)   \(line)").frame(maxWidth:.infinity,alignment:.leading)
                                }
                            }.font(.footnote).foregroundStyle(Color.dusk).padding(.top,9)
                        }
                    }
                    if hub.health != nil {
                        if fresh { create }
                        else {
                            Kicker("接入现有云渡")
                            Text(hub.health?.site ?? "").font(.footnote.monospaced()).textSelection(.enabled)
                            Text("保留现有站点、账号、Key 和住宅 IP 绑定，安装或更新独立的 Codex 服务。").font(.subheadline).foregroundStyle(Color.dusk)
                        }
                        Button { action="install" } label: { Label(fresh ? "一键部署云渡和 Codex":"接入旧站并部署 Codex",systemImage:"shippingbox") }
                            .buttonStyle(Gilt()).disabled(unavailable || (fresh && (!agreed || email.isEmpty || password.count<12)))
                        VStack(spacing:4) {
                            operation("codex","terminal")
                            if !fresh {
                                operation("backup","externaldrive")
                                operation("restart","arrow.triangle.2.circlepath")
                                operation("publish","arrow.up.doc")
                                operation("upgrade","shippingbox")
                                operation("rollback","clock.arrow.circlepath").disabled(hub.health?.backup != true)
                            }
                        }.disabled(unavailable)
                        Text("发布只替换工作副本中允许的代码文件。回滚仅恢复站点代码，数据库和账号数据保持原状。").font(.footnote).foregroundStyle(Color.dusk)
                    } else if !hub.ready { Text("请先连接服务器。") }
                    else if hub.issue==nil { ProgressView("正在识别站点") }
                }.padding(21).frame(maxWidth:710)
            }.scrollDismissesKeyboard(.interactively).background(Aurora())
            .navigationTitle("部署与维护").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement:.cancellationAction) { Button("关闭") { dismiss() } }
                ToolbarItem(placement:.confirmationAction) { Button("刷新") { Task { await hub.refresh(force:true) } } }
            }
            .confirmationDialog("确认操作",isPresented:Binding(get:{action != nil},set:{if !$0 { action=nil }}),titleVisibility:.visible,presenting:action) { op in
                Button(labels[op] ?? "继续",role:["restart","rollback","publish","upgrade"].contains(op) ? .destructive:nil) {
                    let opts:[String:Any] = op=="install" && fresh ? ["agree":agreed,"adminPassword":password,"email":email] : [:]
                    password=""
                    Task { await hub.run(op,extra:opts) }
                }
                Button("取消",role:.cancel) {}
            } message:{ op in Text(explanation(op)) }
        }.privacySensitive().task { await hub.refresh(force:true) }
    }
    func operation(_ op:String,_ symbol:String)->some View {
        LineItem(icon:symbol,title:labels[op] ?? op) { action=op }
    }
    func explanation(_ op:String)->String {
        let name=hub.active?.host ?? ""
        switch op {
        case "install","codex":
            return op=="install" && fresh ? "将在 \(name) 安装 Docker、配置站点与证书并启动 Codex。请确认云防火墙已放行证书和网页端口。":"将在 \(name) 安装或更新 4.2 工作台服务。已有的 Codex CLI 会复用，站点和账号数据保持不变。请等运行中的任务完成后再更新。"
        case "publish":return "将工作副本发布到 \(name)。请先在 Codex 中核对修改内容。服务会短暂中断，发布失败将尝试恢复原代码。"
        case "backup":return "在 \(name) 创建本地备份，包含私有设置和数据库。请确保磁盘空间充足。"
        case "upgrade":return "使用随 App 提供的 3.2.4 网关源文件更新 \(name)，请等待现有任务完成，并先备份自定义改动。"
        case "rollback":return "恢复 \(name) 上最近备份的代码并重启。当前改动可能丢失。旧网关可能不执行模型权限，请先暂停对外服务。"
        default:return "即将重启 \(name) 上的云渡，正在进行的请求可能中断。"
        }
    }
    var create:some View {
        VStack(alignment:.leading,spacing:14) {
            Kicker("未找到现有站点")
            Text("已有站点请先在连接设置中指定目录。新建站点需放行 TCP 80 和网页端口，使用公网 IPv4 或已解析到本机的域名。").font(.footnote).foregroundStyle(Color.dusk)
            TextField("证书联系邮箱",text:$email).keyboardType(.emailAddress).inputLook()
            SecureField("为 admin 设置网页密码",text:$password).inputLook()
            Text("12 至 128 位，支持英文字母、数字及 !%+_,.=@:-  请自行保存，App 不保存站点初始密码。").font(.caption).foregroundStyle(Color.dusk)
            Link("查看 Let's Encrypt 订户协议",destination:URL(string:"https://letsencrypt.org/repository/")!)
            Toggle("同意订户协议、公开证书记录和自动续期",isOn:$agreed).font(.footnote)
        }
    }
}
