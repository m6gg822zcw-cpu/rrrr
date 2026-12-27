import SwiftUI
import LocalAuthentication
import UserNotifications
@MainActor final class Alerts: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application:UIApplication,didFinishLaunchingWithOptions options:[UIApplication.LaunchOptionsKey:Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate=self
        let bus=NotificationCenter.default
        bus.addObserver(self,selector:#selector(cover(_:)),name:UIScene.willDeactivateNotification,object:nil)
        bus.addObserver(self,selector:#selector(uncover(_:)),name:UIScene.didActivateNotification,object:nil)
        return true
    }
    // Mask the app's existing content without opening another window over
    // authentication, or changing the key scene during willDeactivate.
    private var veils: [UIView] = []
    @objc private func cover(_ n:Notification) {
        guard let scene = n.object as? UIWindowScene, veils.isEmpty else { return }
        for window in scene.windows where !window.isHidden && window.windowLevel == .normal &&
            window.rootViewController != nil {
            let shield = UIView(frame: window.bounds)
            shield.autoresizingMask = [.flexibleWidth, .flexibleHeight]
            shield.backgroundColor = UIColor(red: 0.045, green: 0.055, blue: 0.12, alpha: 1)
            shield.isUserInteractionEnabled = false
            shield.accessibilityElementsHidden = true
            window.addSubview(shield)
            veils.append(shield)
        }
    }
    @objc private func uncover(_ n:Notification) {
        guard let scene = n.object as? UIWindowScene else { return }
        veils.removeAll { view in
            guard view.window == nil || view.window?.windowScene === scene else { return false }
            view.removeFromSuperview()
            return true
        }
    }
    nonisolated func userNotificationCenter(_ center:UNUserNotificationCenter,willPresent notification:UNNotification) async -> UNNotificationPresentationOptions { [.banner,.sound] }
}

@main
struct YunDuApp:App {
    @UIApplicationDelegateAdaptor(Alerts.self) var delegate
    @StateObject private var hub=Hub()
    var body:some Scene {
        WindowGroup { Console().environmentObject(hub).preferredColorScheme(.dark).tint(Color.cream) }
    }
}
struct Console:View {
    @EnvironmentObject var hub:Hub
    @Environment(\.scenePhase) private var phase
    @Environment(\.accessibilityReduceMotion) private var reduce
    @State private var intro=true
    @State private var covered=false
    @State private var visitedCodex=false
    @State private var unlockOnReturn=false
    var body:some View {
        ZStack {
            Aurora()
            VStack(spacing:0) {
                ZStack {
                    if hub.tab==0 { Home() }
                    if hub.tab==4 { More() }
                    if hub.tab==2 || visitedCodex {
                        Workbench().id(hub.selected).opacity(hub.tab==2 ? 1:0)
                            .allowsHitTesting(hub.tab==2 && !hub.locked).accessibilityHidden(hub.tab != 2 || hub.locked)
                    }
                }.frame(maxWidth:.infinity,maxHeight:.infinity)
                BottomBar()
            }
            .disabled(hub.locked || covered)
            .allowsHitTesting(!hub.locked && !covered)
            .accessibilityHidden(hub.locked || covered)
            if hub.locked {
                ZStack {
                    Aurora()
                    VStack(spacing:24) {
                        Image(systemName:"lock.shield").font(.largeTitle)
                        Button("解锁云渡") { Task { await hub.unlock() } }.buttonStyle(Gilt())
                        if !DeviceIdentity.hasUsage {
                            Text(DeviceIdentity.missingUsage).font(.caption).foregroundStyle(.orange)
                        }
                    }.frame(maxWidth:250)
                }
            }
            if intro { Intro().transition(.opacity) }
            if covered { Color.ink.ignoresSafeArea() }
        }
        .sheet(isPresented:$hub.showList) { ServerList() }
        .sheet(isPresented:$hub.showEditor) { ServerEditor(initial:hub.editor).id(hub.editor?.id) }
        .sheet(isPresented:$hub.showDeploy) { DeployPage() }
        .fullScreenCover(item:$hub.web) { dest in
            WebConsole(serverID:dest.server.id,origin:dest.server.base,destination:dest.tab) { hub.web=nil }
                .overlay { if covered || hub.locked { Color.ink.ignoresSafeArea() } }
        }
        .task {
            if !reduce { try? await Task.sleep(for:.milliseconds(860)) }
            withAnimation(.easeOut(duration:0.25)) { intro=false }
            if hub.locked { await hub.unlock() }
            #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
            if GrantFixture.enabled && hub.servers.isEmpty {
                let server = GrantFixture.host
                hub.servers = [server]
                hub.selected = server.id
                hub.channel = Channel(server, entry: VaultEntry())
                hub.ready = true
                hub.tab = 2
                GrantFixture.mark("connected-offline")
            }
            if ProcessInfo.processInfo.environment["YUNDU_RUN_NAVIGATION_CHECK"] == "1" && hub.servers.isEmpty {
                await checkEmptyNavigation()
            }
            #endif
        }
        .onChange(of:hub.tab) { _,page in if page==2 { visitedCodex=true } }
        .onChange(of:hub.selected) { _,_ in visitedCodex=false }
        .task(id:phase) {
            guard phase == .active else { return }
            while !Task.isCancelled {
                if !hub.locked && ((hub.tab != 2 && hub.web==nil) || !hub.ready || hub.showDeploy || hub.job?.busy==true) {
                    await hub.refresh(full:hub.job?.busy != true)
                }
                try? await Task.sleep(for:.seconds(1))
            }
        }
        .onChange(of:phase) { _,value in
            covered=value != .active
            if value == .background {
                unlockOnReturn=true
                hub.enterBackground()
                UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder),to:nil,from:nil,for:nil)
            }
            if value == .active {
                hub.enterForeground()
                if unlockOnReturn {
                    unlockOnReturn=false
                    if hub.locked { Task { await hub.unlock() } }
                }
            }
        }
    }
    #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
    @MainActor private func checkEmptyNavigation() async {
        guard !hub.locked, hub.servers.isEmpty else { return }
        let path=URL(fileURLWithPath:NSHomeDirectory()).appendingPathComponent("Documents/navigation-check")
        func mark(_ text:String) throws {
            try Data(text.utf8).write(to:path,options:.atomic)
        }
        do {
            try FileManager.default.createDirectory(at:path.deletingLastPathComponent(),withIntermediateDirectories:true)
            try mark("launching")
            var timer = GrantCountdown()
            let start = ContinuousClock.now
            timer.restart(at: start)
            guard timer.remaining(at: start) == 5,
                  timer.remaining(at: start.advanced(by: .milliseconds(4999))) == 1,
                  timer.remaining(at: start.advanced(by: .seconds(5))) == 0 else {
                try mark("countdown-failed"); return
            }
            timer.restart(at: nil)
            guard timer.remaining(at: start.advanced(by: .seconds(10))) == 5 else {
                try mark("countdown-reset-failed"); return
            }
            let token = try GrantToken.create()
            guard token.count == 64, GrantToken.identifier(String(repeating:"a",count:64)) == "ffe054fe7ae0cb6dc65c3af9b61d5209" else {
                try mark("grant-id-failed"); return
            }
            for _ in 0..<120 {
                if UIApplication.shared.applicationState == .active { break }
                try await Task.sleep(for:.milliseconds(250))
            }
            guard UIApplication.shared.applicationState == .active else { try mark("not-active"); return }
            for cycle in 0..<5 {
                for screen in [2,4,0] {
                    hub.tab=screen
                    try await Task.sleep(for:.milliseconds(425))
                    guard hub.tab==screen && UIApplication.shared.applicationState == .active else {
                        try mark("tab-interrupted"); return
                    }
                }
                try mark("cycle-" + String(cycle+1))
            }
            hub.edit()
            try await Task.sleep(for:.seconds(2))
            guard hub.showEditor else { try mark("editor-not-present"); return }
            hub.showEditor=false
            try await Task.sleep(for:.seconds(1))
            guard !hub.showEditor, hub.tab==0, hub.servers.isEmpty else { try mark("dismiss-failed"); return }
            try mark("passed")
        } catch { try? mark("interrupted") }
    }
    #endif
}
struct BottomBar:View {
    @EnvironmentObject var hub:Hub
    let labels=["概览","账号","Codex","密钥","我的"]
    let icons=["square.grid.2x2","person.2","chevron.left.forwardslash.chevron.right","key","person.crop.circle"]
    var body:some View {
        HStack(spacing:0) {
            ForEach(0..<5,id:\.self) { i in
                let selected=hub.tab==i
                Button {
                    if i==1 || i==3 { hub.open(i==1 ? 1:8) }
                    else { hub.tab=i }
                } label: {
                    VStack(spacing:4) {
                        ZStack {
                            if i==2 {
                                RoundedRectangle(cornerRadius:13).fill(LinearGradient(colors:[.cream,Color(red:0.92,green:0.67,blue:0.58)],startPoint:.topLeading,endPoint:.bottomTrailing))
                                    .frame(width:43,height:34).shadow(color:.cream.opacity(0.22),radius:9)
                            }
                            Image(systemName:icons[i]).font(.system(size:19,weight:i==2 ? .bold:.regular)).foregroundStyle(i==2 ? Color.ink:(selected ? .cream:.dusk))
                        }.frame(height:34)
                        Text(labels[i]).font(.caption2.weight(.medium)).foregroundStyle(selected ? Color.cream:.dusk)
                    }.frame(maxWidth:.infinity).padding(.vertical,6)
                        .contentShape(Rectangle()).overlay(alignment:.top) {
                            if selected {
                                Rectangle().fill(Color.cream).frame(width:33,height:1).shadow(color:.cream,radius:3)
                            }
                        }
                }.buttonStyle(.plain).accessibilityAddTraits(selected ? .isSelected:[])
            }
        }.background(Color.ink.opacity(0.97).ignoresSafeArea()).overlay(alignment:.top) { Divider() }
    }
}
struct Home:View {
    @EnvironmentObject var hub:Hub

    var body:some View {
        GeometryReader { geo in
            let top=geo.safeAreaInsets.top
            let coverHeight=min(435,max(305,geo.size.width*0.66))+top
            ScrollView(showsIndicators:false) {
                VStack(spacing:0) {
                    ZStack(alignment:.topLeading) {
                        Art(height:coverHeight)
                        VStack(alignment:.leading,spacing:14) {
                            HStack {
                                Button { hub.showList=true } label: {
                                    HStack(spacing:8) {
                                        Image(systemName:"server.rack")
                                        Text(hub.active?.name ?? "服务器").lineLimit(1)
                                        Image(systemName:"chevron.down").font(.caption2)
                                    }.font(.subheadline.weight(.medium)).foregroundStyle(.white).padding(.horizontal,14).frame(height:38).background(.ultraThinMaterial,in:Capsule())
                                }
                                Spacer(minLength:16)
                                Button {
                                    if hub.active==nil { hub.edit() } else { Task { await hub.refresh(force:true) } }
                                } label: {
                                    Image(systemName:hub.active==nil ? "plus":"arrow.clockwise").frame(width:40,height:40).background(.ultraThinMaterial,in:Circle())
                                }.accessibilityLabel("添加服务器或刷新状态")
                            }
                            Spacer()
                            Text("Y U N D U    ✦    4 . 1").font(.system(size:11,weight:.semibold)).foregroundStyle(Color.cream)
                            Text("云渡").font(.system(size:47,weight:.semibold,design:.serif)).tracking(6).shadow(radius:12)
                            HStack(spacing:8) {
                                Circle().fill(hub.active==nil ? Color.dusk:hub.issue != nil ? .orange:hub.ready ? .mint:.cream).frame(width:7,height:7)
                                Text(stateLabel).font(.subheadline).foregroundStyle(.white)
                            }
                        }.padding(.top,top+7).padding(.bottom,21).padding(.horizontal,23)
                    }.frame(height:coverHeight)
                    VStack(alignment:.leading,spacing:23) {
                        if let issue=hub.issue {
                            Label(issue,systemImage:"exclamationmark.triangle").font(.footnote).foregroundStyle(.orange).fixedSize(horizontal:false,vertical:true)
                        }
                        if hub.active == nil { welcome } else { connected }
                    }.frame(maxWidth:760,alignment:.leading).padding(.horizontal,20).padding(.bottom,28)
                }
            }.ignoresSafeArea(edges:.top)
        }
    }
    var stateLabel:String {
        if hub.active==nil { return "连接你的第一台服务器" }
        if hub.issue != nil { return "状态待确认" }
        if hub.job?.busy==true { return "部署中 · \(hub.job?.progress ?? 0)%" }
        if !hub.ready { return "正在连接 SSH" }
        if let r=hub.health { return r.site.isEmpty ? "已连接 · 等待部署":"已连接 · \(r.containers.filter{$0.state=="running"}.count) 个容器运行中" }
        return "已连接 · 正在读取状态"
    }
    var welcome:some View {
        VStack(alignment:.leading,spacing:23) {
            Button { hub.edit() } label: { Label("连接服务器",systemImage:"plus") }.buttonStyle(Gilt())
            Kicker("第一次使用")
            FirstStep(n:"01",title:"连接自己的主机",note:"填写 SSH 地址和凭据，核对服务器指纹。")
            FirstStep(n:"02",title:"一键部署或接入旧站",note:"识别已有云渡，保留账号、密钥和住宅 IP 绑定。新站支持用公网 IPv4 签发证书。")
            FirstStep(n:"03",title:"在手机上指挥 Codex",note:"授权后输入指令，查看进度和改动。离开应用后，服务器仍会继续运行任务。")
            Button("查看支持的环境") { hub.tab=4 }.font(.footnote)
        }
    }
    @ViewBuilder var connected:some View {
        if let j=hub.job, j.busy || j.state=="failed" {
            Button { hub.showDeploy=true } label: { JobTile(job:j) }
        }
        if let r=hub.health {
            HStack(spacing:9) {
                Dial(label:"处理器",amount:r.cpu,color:.cream)
                Dial(label:"内存",amount:r.memory,color:.lilac)
                Dial(label:"磁盘",amount:r.disk,color:.mint)
            }.slab()
            HStack {
                Text("运行 \(r.uptime/86400) 天 \(r.uptime/3600%24) 时")
                Spacer()
                Text("↓ \(rate(r.rx))    ↑ \(rate(r.tx))")
            }.font(.caption.monospacedDigit()).foregroundStyle(Color.dusk)
        }
        if hub.health?.codex.isEmpty != false || hub.health?.site.isEmpty != false {
            Button { hub.showDeploy=true } label: { Label("一键部署",systemImage:"shippingbox") }.buttonStyle(Gilt())
        } else if hub.health?.bridge != "4.2" {
            Button { hub.showDeploy=true } label: { Label("更新 Codex 工作台至 4.2",systemImage:"arrow.down.circle") }.buttonStyle(Gilt())
        }
        VStack(alignment:.leading,spacing:6) {
            Kicker("常用操作").padding(.bottom,5)
            LineItem(icon:"safari",title:"网页控制台",detail:hub.active?.base ?? "") { hub.open(0) }
            Divider()
            LineItem(icon:"chevron.left.forwardslash.chevron.right",title:"Codex 工作台",detail:hub.health?.codex ?? "") { hub.tab=2 }
            Divider()
            LineItem(icon:"square.stack.3d.up",title:"模型管理",detail:"改名与开放范围") { hub.open(10) }
            Divider()
            LineItem(icon:"shippingbox",title:"部署与备份",detail:hub.health?.backup==true ? "有可用备份":"") { hub.showDeploy=true }
            Divider()
            LineItem(icon:"point.3.connected.trianglepath.dotted",title:"住宅 IP 与出口") { hub.open(9) }
        }
        if let h=hub.health, !h.site.isEmpty {
            VStack(alignment:.leading,spacing:16) {
                Kicker("服务状态")
                ForEach(Array(h.containers.enumerated()),id:\.offset) { _, service in
                    HStack {
                        Text(service.name).font(.body.monospaced())
                        Spacer()
                        Text(service.state=="running" ? "运行中":service.state).font(.caption).foregroundStyle(service.state=="running" ? Color.mint:.orange)
                    }
                }
                if h.containers.isEmpty { Text("未读取到运行容器").foregroundStyle(Color.dusk) }
                Divider()
                HStack {
                    Label("HTTPS 证书",systemImage:"lock.shield")
                    Spacer()
                    Text(h.tlsDays < 0 ? "待核实":"剩余 \(h.tlsDays) 天").font(.caption)
                }.foregroundStyle(Color.cream)
                if h.origin != hub.active?.base && !h.origin.isEmpty {
                    Text("站点报告的地址为 \(h.origin)。请在服务器设置中核对网页地址。").font(.footnote).textSelection(.enabled)
                }
            }.slab()
        }
    }
    func rate(_ b:Int)->String { ByteCountFormatter.string(fromByteCount:Int64(b),countStyle:.file)+"/s" }
}
struct FirstStep:View {
    let n,title,note:String
    var body:some View {
        HStack(alignment:.top,spacing:19) {
            Text(n).font(.system(size:22,weight:.light,design:.serif)).foregroundStyle(Color.cream)
            VStack(alignment:.leading,spacing:6) {
                Text(title).font(.headline)
                Text(note).font(.subheadline).foregroundStyle(Color.dusk).lineSpacing(3).fixedSize(horizontal:false,vertical:true)
            }
        }
    }
}
struct More:View {
    @EnvironmentObject var hub:Hub
    @State private var lockError=false
    var body:some View {
        ScrollView {
            VStack(alignment:.leading,spacing:18) {
                Text("我的").font(.largeTitle.bold())
                Kicker("服务器")
                LineItem(icon:"server.rack",title:"服务器列表",detail:hub.active?.name ?? "添加") { hub.showList=true }
                if let s=hub.active {
                    LineItem(icon:"slider.horizontal.3",title:"连接设置",detail:s.host) { hub.edit(s) }
                    LineItem(icon:"shippingbox",title:"部署、备份与回滚") { hub.showDeploy=true }
                    Toggle(isOn:Binding(get:{hub.lockOn},set:{ value in
                        guard !hub.locked else { return }
                        if value {
                            if DeviceIdentity.canUnlock() { hub.lockOn=true } else { lockError=true }
                        } else { hub.lockOn=false }
                    })) { Label("返回时验证身份",systemImage:"faceid") }
                    if lockError { Text(DeviceIdentity.hasUsage ? "请先给设备设置锁屏密码。" : DeviceIdentity.missingUsage).font(.caption) }
                    Kicker("云渡管理").padding(.top,5)
                    VStack(spacing:2) {
                        LineItem(icon:"safari",title:"完整网页") { hub.open(0) }
                        LineItem(icon:"person.2",title:"账号与授权") { hub.open(1) }
                        LineItem(icon:"key",title:"创建和管理 Key") { hub.open(8) }
                        LineItem(icon:"square.stack.3d.up",title:"模型管理",detail:"网关 3.2.4") { hub.open(10) }
                        LineItem(icon:"arrow.triangle.swap",title:"调度") { hub.open(3) }
                        LineItem(icon:"network",title:"网络诊断") { hub.open(2) }
                        LineItem(icon:"lock.shield",title:"住宅 IP 锁定") { hub.open(9) }
                        LineItem(icon:"chart.bar.xaxis",title:"用量统计") { hub.open(6) }
                        LineItem(icon:"waveform.path.ecg",title:"请求透视") { hub.open(7) }
                        LineItem(icon:"bell",title:"站内消息") { hub.open(5) }
                        LineItem(icon:"gearshape",title:"站点设置") { hub.open(4) }
                    }
                    Text("客户端 Base URL").foregroundStyle(Color.dusk).font(.caption)
                    Text(s.base+"/v1").font(.footnote.monospaced()).textSelection(.enabled)
                }
                Kicker("运行环境")
                Text("建议使用 Ubuntu 22.04、24.04 或 Debian 12，需 systemd、Python 3.10 及以上、SSH、SFTP 和管理员权限。新站需提前在云防火墙放行 TCP 80 与 HTTPS 端口，默认 8443。请保留 SSH 登录端口。").font(.footnote).foregroundStyle(Color.dusk).lineSpacing(4)
                Text("云渡 4.2.1   ·   内置网关 3.2.4").font(.caption).foregroundStyle(Color.cream)
            }.frame(maxWidth:740).padding(22)
        }
    }
}
