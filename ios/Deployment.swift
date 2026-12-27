import SwiftUI
import UniformTypeIdentifiers

struct DeployPage: View {
    @EnvironmentObject private var hub: Hub
    @Environment(\.dismiss) private var dismiss
    @State private var email = ""
    @State private var password = ""
    @State private var agreed = false
    @State private var picking = false
    @State private var selected: SitePackage?
    @State private var expected = ""
    @State private var importing: Task<Void,Never>?
    @State private var importID = UUID()
    @State private var inputError = ""
    @State private var order: Order?

    private struct Order: Identifiable {
        let id = UUID()
        let target: Server
        let action: String
        let site: String
        let file: VerifiedSite?
        var dangerous: Bool { ["install","upgrade","publish","rollback","restart"].contains(action) }
    }

    private var pending: Bool { !hub.ready || hub.busy || hub.job?.busy == true || importing != nil }
    private var verified: VerifiedSite? { VerifiedSite(selected,expected:expected) }
    private var credentialsOK: Bool {
        agreed && email.contains("@") && (12...128).contains(password.utf8.count)
        && password.range(of:"^[A-Za-z0-9!%+_,.=@:-]+$",options:.regularExpression) != nil
    }

    private func title(_ action: String) -> String {
        switch action {
        case "environment": return "准备服务器环境"
        case "codex": return "安装或修复 Codex"
        case "install": return "上传并部署新站"
        case "upgrade": return "上传并更新站点"
        case "publish": return "发布 Codex 修改"
        case "rollback": return "回滚站点代码"
        case "restart": return "重启云渡服务"
        default: return "创建私有备份"
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment:.leading,spacing:22) {
                    Text(hub.active?.name ?? "未连接").font(.title2.bold())
                    Text(hub.active?.base ?? "").font(.caption.monospaced()).foregroundStyle(Color.dusk).textSelection(.enabled)
                    if let issue = hub.issue { Text(issue).foregroundStyle(.orange).font(.footnote) }
                    progressSection
                    if let state = hub.health {
                        runtime(state)
                        packageSection(state)
                        if !state.site.isEmpty { maintenance(state) }
                    } else if !hub.ready { Text("请先连接服务器。") }
                    else if hub.issue == nil { ProgressView("正在识别站点") }
                }.padding(21).frame(maxWidth:710)
            }.scrollDismissesKeyboard(.interactively)
            .background(Aurora())
            .navigationTitle("部署与维护").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement:.cancellationAction) { Button("关闭") { dismiss() } }
                ToolbarItem(placement:.confirmationAction) {
                    Button("刷新") { Task { await hub.refresh(force:true) } }.disabled(hub.busy)
                }
            }
            .fileImporter(isPresented:$picking,allowedContentTypes:[.data],allowsMultipleSelection:false) { result in
                do {
                    if let url = try result.get().first { read(url) }
                } catch { inputError = "未读到部署包，请在「文件」中确认文件已经下载。" }
            }
            .confirmationDialog("确认操作",isPresented:Binding(get:{order != nil},set:{if !$0 { order=nil }}),
                                titleVisibility:.visible,presenting:order) { item in
                Button(title(item.action),role:item.dangerous ? .destructive:nil) { submit(item) }
                Button("取消",role:.cancel) {}
            } message: { item in Text(explanation(item)) }
        }
        .privacySensitive()
        .task { await hub.refresh(force:true) }
        .onChange(of:hub.active?.id) { _,_ in clearFile(); password=""; agreed=false; order=nil }
        .onDisappear { clearFile(); password=""; order=nil }
    }

    @ViewBuilder private var progressSection: some View {
        if hub.busy {
            if let percent=hub.uploadPercent, percent<100 {
                ProgressView("正在上传部署包 · \(percent)%",value:Double(percent),total:100).tint(Color.cream)
            } else { ProgressView("提交并核验操作…") }
        } else if let job=hub.job {
            JobTile(job:job)
            DisclosureGroup("查看全部步骤") {
                VStack(alignment:.leading,spacing:9) {
                    ForEach(Array(job.logs.enumerated()),id:\.offset) { i,line in
                        Text("\(i+1)   \(line)").frame(maxWidth:.infinity,alignment:.leading)
                    }
                }.font(.footnote).foregroundStyle(Color.dusk).padding(.top,9)
            }
        }
    }

    private func runtime(_ state: SystemReading) -> some View {
        VStack(alignment:.leading,spacing:12) {
            Kicker("工作台与环境")
            if !state.site.isEmpty {
                Text(state.site).font(.caption.monospaced()).foregroundStyle(Color.dusk).textSelection(.enabled)
            }
            if state.codexReady == true {
                Label(state.codex + " · 执行组件已核验",systemImage:"checkmark.seal").foregroundStyle(.mint).font(.subheadline)
            } else if let issue=state.codexIssue, !issue.isEmpty {
                Label(issue,systemImage:"wrench.and.screwdriver").foregroundStyle(Color.cream).font(.subheadline)
            }
            Button { confirm("codex",state) } label: {
                Label(title("codex"),systemImage:"terminal")
            }.buttonStyle(Gilt()).accessibilityIdentifier("external.codex.repair")
            if state.site.isEmpty { operation("environment","server.rack",state) }
            Text("以上操作无需站点包。修复会核验 Codex 主程序和配套执行组件，保留工作副本、授权与站点数据。")
                .font(.footnote).foregroundStyle(Color.dusk)
        }.disabled(pending)
    }

    private func packageSection(_ state:SystemReading) -> some View {
        let fresh = state.site.isEmpty
        let op = fresh ? "install" : "upgrade"
        return VStack(alignment:.leading,spacing:14) {
            Kicker(fresh ? "从文件部署新站" : "从文件更新站点")
            Text("选择未解压的云渡站点包（.tar.gz 或 .tgz，最大 64 MB）。只在你确认后上传。")
                .font(.footnote).foregroundStyle(Color.dusk)
            if importing != nil {
                HStack { ProgressView("正在读取并校验…"); Spacer(); Button("取消") { clearFile() } }
            } else {
                Button { picking=true } label: {
                    Label(selected == nil ? "从「文件」选择部署包" : "重新选择部署包",systemImage:"folder.badge.plus")
                        .font(.headline).frame(maxWidth:.infinity,minHeight:44)
                }.buttonStyle(.bordered).accessibilityIdentifier("external.package.choose").disabled(pending)
            }
            if !inputError.isEmpty { Text(inputError).foregroundStyle(.orange).font(.footnote) }
            if let file=selected {
                details(file)
                if fresh { create }
                Button { confirm(op,state) } label: { Label(title(op),systemImage:"arrow.up.doc") }
                    .buttonStyle(Gilt()).disabled(pending || verified == nil || (fresh && !credentialsOK))
            }
        }
    }

    private func details(_ file:SitePackage) -> some View {
        VStack(alignment:.leading,spacing:10) {
            HStack {
                Text(file.name).font(.headline).lineLimit(2)
                Spacer()
                Button("移除") { clearFile() }.disabled(pending)
            }
            Text(ByteCountFormatter.string(fromByteCount:Int64(file.bytes.count),countStyle:.file))
                .font(.caption).foregroundStyle(Color.dusk)
            if !file.known {
                Text("未内置此版本的校验值。请从可信发布方单独取得完整的 SHA-256，核对后才可上传。")
                    .font(.footnote).foregroundStyle(Color.cream)
                TextField("粘贴发布方的 64 位 SHA-256",text:$expected).font(.footnote.monospaced()).inputLook()
                    .onChange(of:expected) { _,s in if s.count>128 { expected=String(s.prefix(128)) } }
                if !expected.isEmpty && verified == nil { Text("校验值不匹配，已阻止上传。").font(.footnote).foregroundStyle(.orange) }
            }
            if verified != nil {
                Label(file.known ? "云渡站点 \(file.release) · 校验一致" : "与输入的 SHA-256 一致",systemImage:"checkmark.shield")
                    .font(.footnote.bold()).foregroundStyle(.mint)
                Text(file.digest).font(.caption2.monospaced()).textSelection(.enabled).foregroundStyle(Color.dusk)
            }
        }.slab()
    }

    private var create: some View {
        VStack(alignment:.leading,spacing:12) {
            Text("未识别到站点。已有云渡请先在连接设置中核对目录。新站需放行 TCP 80 和网页端口。")
                .font(.footnote).foregroundStyle(Color.dusk)
            TextField("证书联系邮箱",text:$email).keyboardType(.emailAddress).inputLook()
            SecureField("设置 admin 网页密码",text:$password).inputLook()
            Text("12 至 128 位，限英文字母、数字及 !%+_,.=@:-。请自行保存，App 不保存初始密码。")
                .font(.caption).foregroundStyle(Color.dusk)
            Link("查看 Let's Encrypt 订户协议",destination:URL(string:"https://letsencrypt.org/repository/")!)
            Toggle("同意订户协议、公开证书记录和自动续期",isOn:$agreed).font(.subheadline)
        }
    }

    private func maintenance(_ state:SystemReading) -> some View {
        VStack(alignment:.leading,spacing:5) {
            Kicker("已部署站点").padding(.bottom,6)
            operation("backup","externaldrive",state)
            operation("publish","arrow.up.doc",state)
            operation("restart","arrow.triangle.2.circlepath",state)
            operation("rollback","clock.arrow.circlepath",state).disabled(!state.backup)
            Text("发布仅替换工作副本中允许的代码。回滚只恢复代码，不会回退账号和数据库。")
                .font(.footnote).foregroundStyle(Color.dusk)
        }.disabled(pending)
    }

    private func operation(_ op:String,_ symbol:String,_ state:SystemReading) -> some View {
        LineItem(icon:symbol,title:title(op)) { confirm(op,state) }
    }

    private func read(_ url:URL) {
        clearFile()
        let id = importID
        importing=Task {
            defer { if importID==id { importing=nil } }
            do {
                let candidate = try await SitePackage.load(url)
                guard id==importID && !Task.isCancelled else { return }
                selected = candidate
            } catch {
                if id==importID && !Task.isCancelled { inputError=error.localizedDescription }
            }
        }
    }

    private func clearFile() {
        importID=UUID()
        importing?.cancel()
        importing=nil
        selected=nil
        expected=""
        inputError=""
    }

    private func confirm(_ op:String,_ state:SystemReading) {
        guard !pending, let server=hub.active else { return }
        let needsFile=op=="install" || op=="upgrade"
        guard !needsFile || verified != nil else { return }
        order=Order(target:server,action:op,site:state.site,file:needsFile ? verified:nil)
    }

    private func submit(_ item:Order) {
        guard !pending, hub.active==item.target, hub.health?.site==item.site else {
            inputError="部署目标已变化，请刷新后重新确认。"; return
        }
        var options:[String:Any]=[:]
        if item.action=="install" {
            guard credentialsOK, item.site.isEmpty else { return }
            options=["agree":agreed,"adminPassword":password,"email":email.trimmingCharacters(in:.whitespacesAndNewlines)]
            password=""; agreed=false
        }
        if item.file != nil { clearFile() }
        Task { await hub.run(item.action,extra:options,target:item.target,package:item.file) }
    }

    private func explanation(_ item:Order) -> String {
        let host=item.target.host
        let file=item.file.map { $0.archive.name+" · "+String($0.archive.digest.prefix(12)) } ?? ""
        switch item.action {
        case "codex": return "将在 \(host) 核验并补齐 Codex 与工作台依赖，必要时重启工作台。请先等运行中的任务结束。此操作不会发布站点代码。"
        case "environment": return "在 \(host) 检查或安装系统依赖、Docker 和 Compose，需要服务器管理员权限。不会部署站点。"
        case "install": return "上传 \(file) 至 \(host)，在新站安装环境、工作台和网关，并申请 HTTPS 证书。"
        case "upgrade": return "上传 \(file) 至 \(host)，核对清单、备份并更新站点代码。服务会短暂中断。请仅部署可信来源的包。"
        case "publish": return "将允许发布的工作副本改动全部应用到 \(host)。请先核对修改，服务会短暂中断。"
        case "backup": return "在 \(host) 创建包含私有设置和数据库的本地备份，请确保磁盘空间充足。"
        case "rollback": return "恢复 \(host) 最近备份的代码，当前改动可能丢失。请先暂停对外服务。"
        default: return "即将重启 \(host) 的云渡服务，正在进行的请求可能中断。"
        }
    }
}
