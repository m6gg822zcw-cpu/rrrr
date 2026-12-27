import SwiftUI
import WebKit

/// The management tab stays in the native shell. Keys and management share a
/// foreground session. Leaving both, locking or changing hosts revokes it.
@MainActor
struct EmbeddedConsole: View {
    @EnvironmentObject private var hub: Hub
    @Environment(\.scenePhase) private var scene
    @StateObject private var access = ConsoleAccess()
    @State private var store: WKWebsiteDataStore?
    @State private var reason: String?
    @State private var request = UUID()
    let target: WebTarget

    var body: some View {
        // Keep a single lifecycle owner across the authentication → page
        // transition. Only leaving this container should retire the session.
        ZStack {
            if let store, !hub.locked, hub.active == target.server, hub.ready {
                WebConsole(serverID:target.server.id, origin:target.server.base, destination:target.tab,
                           store:store, expired:{ invalidate("管理会话已结束，请重新验证。") }) {
                    leave()
                }.id(target.id)
            } else {
                VStack(spacing:18) {
                    Image(systemName:"faceid").font(.system(size:47,weight:.light)).foregroundStyle(Color.cream)
                    Text("服务器管理").font(.title2.bold())
                    Text(target.server.name).font(.headline)
                    Text(target.server.base).font(.caption.monospaced()).foregroundStyle(Color.dusk)
                        .lineLimit(2).multilineTextAlignment(.center)
                    if let reason {
                        Text(reason).foregroundStyle(.orange).font(.subheadline).multilineTextAlignment(.center)
                        Button("重新验证身份") { self.reason=nil; request=UUID() }.buttonStyle(Gilt())
                    } else {
                        ProgressView("正在验证管理身份").tint(Color.cream)
                    }
                    Button("返回服务器概览") { leave() }.frame(minHeight:44)
                        .foregroundStyle(Color.cream)
                }.padding(26).frame(maxWidth:480)
            }
        }
        .frame(maxWidth:.infinity,maxHeight:.infinity)
        .privacySensitive()
        .task(id:request) {
            guard store == nil, reason == nil else { return }
            await authorize(request)
        }
        .onChange(of:access.expired) { _, expired in if expired { invalidate("临时会话已到期，请重新验证。") } }
        .onChange(of:hub.ready) { _, ready in
            if !ready && store != nil { invalidate("SSH 连接已断开，请重新连接后验证。") }
        }
        .onChange(of:scene) { _, value in if value == .background { leave() } }
        .onDisappear { access.cancel(); store=nil }
    }

    private func leave() {
        access.cancel(); store=nil
        if hub.web?.server == target.server { hub.web=nil;hub.tab=0 }
    }

    private func invalidate(_ reason:String) {
        store=nil
        access.cancel()
        self.reason=reason
    }

    private func authorize(_ token:UUID) async {
        guard !hub.locked, hub.active==target.server else { return }
        if !hub.ready || hub.health==nil { await hub.refresh(force:true) }
        for _ in 0..<120 {
            if hub.ready && hub.health != nil { break }
            if hub.issue != nil || Task.isCancelled { break }
            try? await Task.sleep(for:.milliseconds(100))
        }
        guard !Task.isCancelled, request==token, hub.active==target.server, !hub.locked else { return }
        guard hub.ready else { reason=hub.issue ?? "请先检查 SSH 连接。";return }
        guard let health=hub.health, !health.site.isEmpty else {
            reason=hub.issue ?? "未检测到站点。请检查部署目录，或在「我的」中选择独立站点包。"
            return
        }
        do {
            let result=try await access.open(hub:hub,server:target.server)
            guard !Task.isCancelled, request==token, hub.active==target.server, !hub.locked,
                  scene != .background, hub.ready else { access.cancel();return }
            store=result
        } catch {
            if !Task.isCancelled && request==token {
                reason = error is CancellationError ? "验证已取消。" : error.localizedDescription
            }
        }
    }
}
