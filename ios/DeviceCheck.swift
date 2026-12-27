import SwiftUI

/// A local check only. No credentials, server requests, grant token or
/// retained result can be used to authorize a subsequent operation.
@MainActor struct DeviceCheck: View {
    let identity: GrantIdentity
    @Environment(\.scenePhase) private var phase
    @State private var message = ""
    @State private var testing = false
    @State private var finished = false

    var body: some View {
        Kicker("本机身份验证")
        if let step = identity.interrupted {
            Label("上次验证中断 · \(step.rawValue) · \(step.title)", systemImage: "exclamationmark.triangle")
                .font(.footnote.bold()).foregroundStyle(.orange)
            if step == .submit || step == .receipt {
                Text("请先去「Codex → 授权与通知」刷新授权状态，避免重复提交。")
                    .font(.footnote).foregroundStyle(Color.dusk)
            }
        }
        Button { runTest() } label: {
            Label(testing ? "正在验证…" : "测试面容 ID 或触控 ID", systemImage: "faceid")
                .font(.headline).frame(maxWidth: .infinity, minHeight: 46)
        }
        .buttonStyle(.bordered).disabled(testing || phase != .active)
        Text(message.isEmpty ? "只检查本机验证，不会开启完全访问或向服务器发送指令。" : message)
            .font(.footnote).foregroundStyle(finished ? Color.mint : Color.dusk)
        .onDisappear { if testing { identity.cancel() } }
    }

    private func runTest() {
        guard identity.idle, !testing, phase == .active else { return }
        testing = true
        message = ""
        finished = false
        GrantStep.test.mark()
        Task {
            defer {
                testing = false
                GrantStep.clear()
            }
            do {
                try await identity.verify("仅测试本机身份验证，不开启任何授权")
                finished = true
                message = "本机验证通过。未开启任何授权。"
            } catch is CancellationError {
                message = "本机测试已中断，请重试。"
            } catch { message = error.localizedDescription }
        }
    }
}
