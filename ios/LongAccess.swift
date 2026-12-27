import SwiftUI
import CryptoKit
import Security

// A grant is separate from the SSH credential. Bind it to both the saved
// server and the pinned SSH identity. No token goes into defaults or history.
enum GrantToken {
    static func create() throws -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        let result = bytes.withUnsafeMutableBytes { raw -> OSStatus in
            guard let address = raw.baseAddress else { return errSecParam }
            return SecRandomCopyBytes(kSecRandomDefault, raw.count, address)
        }
        guard result == errSecSuccess else { throw Notice("无法生成授权，请重试。") }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    static func identifier(_ token: String) -> String {
        SHA256.hash(data: Data(token.utf8)).prefix(16).map { String(format: "%02x", $0) }.joined()
    }

    static func scope(_ s: Server) -> String {
        identifier([s.host, String(s.port), s.user, s.pin].joined(separator: "\u{0}"))
    }
}

extension Vault {
    private func grantQuery(_ id: UUID) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: (Bundle.main.bundleIdentifier ?? "YunDu") + ".fullAccess",
         kSecAttrAccount as String: id.uuidString]
    }

    func saveGrant(_ token: String, for server: Server) throws {
        let blob = Data((GrantToken.scope(server) + "." + token).utf8)
        var query = grantQuery(server.id)
        let fields: [String: Any] = [kSecValueData as String: blob,
                                      kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly]
        var result = SecItemUpdate(query as CFDictionary, fields as CFDictionary)
        if result == errSecItemNotFound {
            query.merge(fields) { _, new in new }
            result = SecItemAdd(query as CFDictionary, nil)
        }
        guard result == errSecSuccess else { throw Notice("钥匙串不可用，未开启长期访问。") }
    }

    func grant(for server: Server, matching id: String) -> String? {
        guard id.count == 32 else { return nil }
        var q = grantQuery(server.id)
        q[kSecReturnData as String] = true
        var value: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &value) == errSecSuccess,
              let data = value as? Data, let text = String(data: data, encoding: .utf8),
              text.hasPrefix(GrantToken.scope(server) + "."), text.utf8.count == 97 else { return nil }
        let token = String(text.suffix(64))
        return GrantToken.identifier(token) == id ? token : nil
    }

    func removeGrant(_ id: UUID) { SecItemDelete(grantQuery(id) as CFDictionary) }
}

struct GrantChallenge: Decodable, Sendable {
    let nonce: String
    let waitSeconds: Int
}

struct GrantReceipt: Decodable, Sendable {
    let persistentId: String
}

struct GrantReview: Identifiable {
    let id = UUID()
    let nonce: String
    let server: Server
    let selection: String?
}

// Use elapsed foreground time, never the user-adjustable date. Losing the
// active scene invalidates the previous interval, even in the last second.
struct GrantCountdown {
    private var start: ContinuousClock.Instant?
    mutating func restart(at time: ContinuousClock.Instant?) { start = time }
    func remaining(at now: ContinuousClock.Instant = .now) -> Int {
        guard let start else { return 5 }
        let elapsed = start.duration(to: now)
        guard elapsed >= .zero else { return 5 }
        if elapsed >= .seconds(5) { return 0 }
        return 5 - Int(elapsed.components.seconds)
    }
}

struct GrantRiskPage: View {
    @Environment(\.scenePhase) private var scene
    let review: GrantReview
    let busy: Bool
    let confirm: () -> Bool
    let cancel: () -> Void
    @State private var timer = GrantCountdown()
    @State private var remaining = 5

    @State private var submitted = false

    private func submit() {
        guard !submitted, scene == .active, !busy, remaining == 0, timer.remaining() == 0 else { return }
        guard confirm() else { return }
        submitted = true
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Label("长期完全访问", systemImage: "exclamationmark.shield.fill")
                    .font(.title2.bold()).foregroundStyle(Color.orange)
                Text(review.server.name == review.server.host || review.server.name.isEmpty ? review.server.host : review.server.name + " · " + review.server.host)
                    .font(.footnote.monospaced()).foregroundStyle(Color.cream).lineLimit(3)
                risk("infinity", "持续有效，直到撤销",
                     "本机选择长期完全访问后，发送、续接和追加指令不再逐次验证身份。锁屏、关闭 App 或重启服务都不会自动撤销。")
                risk("folder.badge.gearshape", "可以修改文件和联网",
                     "Codex 可读写工作台用户有权访问的文件，可能接触授权凭据。错误指令或不可信附件可能导致数据丢失、泄露或产生费用。")
                risk("lock.shield", "仅向受信任的设备授权",
                     "其他人拿到已解锁的手机也可能执行指令。此授权不包含 root、sudo 和 Docker 管理权限。")
                risk("hand.raised", "随时可以撤销",
                     "在「Codex → 授权与通知」撤销，使用该授权的任务会停止，已完成的文件修改无法自动恢复。")
            }.padding(22).frame(maxWidth: 580, alignment: .leading)
        }
        .safeAreaInset(edge: .bottom) {
            VStack(spacing: 12) {
                Button(action: submit) {
                    HStack {
                        if busy { Image(systemName: "faceid") }
                        Text(busy ? "正在验证长期授权…" : remaining > 0 ? "请阅读风险 · \(remaining) 秒" : "确认风险并验证身份")
                            .font(.headline.monospacedDigit())
                    }.frame(maxWidth: .infinity, minHeight: 50)
                    .background(Color.cream, in: RoundedRectangle(cornerRadius: 15))
                    .foregroundStyle(Color.ink)
                }
                .disabled(submitted || busy || remaining > 0 || scene != .active)
                .opacity(remaining > 0 || busy ? 0.55 : 1)
                .accessibilityIdentifier("workbench.long.confirm")
                Button("取消，保持原设置", action: cancel)
                    .frame(minHeight: 40).disabled(busy).foregroundStyle(Color.dusk)
            }.padding(.horizontal, 22).padding(.top, 14).padding(.bottom, 4)
                .background(.ultraThinMaterial)
        }
        .background(Color.ink.ignoresSafeArea())
        .onChange(of: scene) { _, next in
            guard next != .active, !submitted else { return }
            timer.restart(at: nil)
            remaining = 5
        }
        .task(id: scene) {
            guard scene == .active, !submitted else { return }
            timer.restart(at: .now)
            remaining = 5
            #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
            if GrantFixture.enabled && review.server == GrantFixture.host {
                submit()
                if submitted { GrantFixture.mark("too-early"); return }
            }
            #endif
            while !Task.isCancelled && remaining > 0 {
                do { try await Task.sleep(for: .milliseconds(100)) } catch { return }
                guard scene == .active && !Task.isCancelled else { return }
                remaining = timer.remaining()
            }
            #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
            if GrantFixture.enabled && !GrantFixture.manual && review.server == GrantFixture.host && !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(200))
                if !Task.isCancelled { submit(); submit() }
            }
            #endif
        }
    }

    private func risk(_ icon: String, _ title: String, _ text: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(title, systemImage: icon).font(.headline).foregroundStyle(Color.cream)
            Text(text).font(.subheadline).lineSpacing(4).foregroundStyle(Color.dusk).fixedSize(horizontal: false, vertical: true)
        }
    }
}
