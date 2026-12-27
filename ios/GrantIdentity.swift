import Foundation
import LocalAuthentication
import Security

// Only a fixed stage code survives an interrupted request. No host, token,
// identity, prompt or task content is written to the diagnostic file.
enum GrantStep: String {
    case button = "G01", context = "G02", create = "G03", prompt = "G04"
    case returned = "G05", save = "G06", submit = "G07", receipt = "G08"
    case test = "T01", checkProtection = "G09"

    var title: String {
        switch self {
        case .button: return "确认风险"
        case .context: return "初始化系统验证"
        case .create: return "创建本机验证项"
        case .prompt: return "请求面容 ID 或触控 ID"
        case .returned: return "等待验证结果返回前台"
        case .save: return "写入本机授权"
        case .submit: return "等待服务器授权回执"
        case .receipt: return "更新授权状态"
        case .checkProtection: return "检查本机验证保护"
        case .test: return "启动本机验证测试"
        }
    }

    private static let location = URL.applicationSupportDirectory.appendingPathComponent("grant-stage-422")
    static func previous() -> GrantStep? {
        guard let data = try? Data(contentsOf: location) else { return nil }
        return GrantStep(rawValue: String(decoding: data, as: UTF8.self))
    }
    func mark() {
        try? FileManager.default.createDirectory(at: Self.location.deletingLastPathComponent(),
                                                 withIntermediateDirectories: true)
        try? Data(rawValue.utf8).write(to: Self.location, options: [.atomic, .completeFileProtection])
    }
    static func clear() { try? FileManager.default.removeItem(at: location) }
}

// Auth state is not SwiftUI state. A single owner cancels the active request
// on a real background transition, never on transient system prompt inactivity.
@MainActor final class GrantIdentity {
    private var current: LAContext?
    var idle: Bool { current == nil }
    let interrupted = GrantStep.previous()
    func cancel() {
        current?.invalidate()
        current = nil
    }

    func verify(_ reason: String) async throws {
        guard idle, !Task.isCancelled else { throw CancellationError() }
        guard DeviceIdentity.hasUsage else { throw Notice(DeviceIdentity.missingUsage) }
        GrantStep.context.mark()
        let context = LAContext()
        current = context
        context.localizedReason = reason
        defer {
            if current === context { cancel() }
        }
        let status = await Self.readChallenge(using: context)
        guard current === context, !Task.isCancelled else { throw CancellationError() }
        GrantStep.returned.mark()
        try Self.check(status)
    }

    private static func check(_ status: OSStatus) throws {
        switch status {
        case errSecSuccess: return
        case Self.unprotected:
            throw Notice("系统未要求生物识别即可读取验证项，已停止授权。请在启用面容 ID 或触控 ID 的真机上重试。")
        case errSecUserCanceled, errSecAuthFailed:
            throw Notice("已取消或未通过身份验证。请检查面容 ID 或触控 ID 设置后重试。")
        case errSecInteractionNotAllowed:
            throw Notice("系统无法显示验证窗口。请解锁设备，回到云渡后重试。")
        case errSecMissingEntitlement:
            throw Notice("当前签名缺少钥匙串权限，请检查签名团队和应用标识。")
        default:
            throw Notice("设备验证不可用（\(status)）。请检查锁屏密码、生物识别、应用权限和签名。")
        }
    }

    // Blocking Security calls belong on a separate serial queue. A fresh
    // context is provided only to the read; the write cannot pre-authorize it.
    private static let queue = DispatchQueue(label: "YunDu.grant.keychain", qos: .userInitiated)

    private static func readChallenge(using context: LAContext) async -> OSStatus {
        await withCheckedContinuation { reply in
            queue.async {
                let status = performRead(context)
                reply.resume(returning: status)
            }
        }
    }

    nonisolated private static let unprotected: OSStatus = -70422

    nonisolated private static func performRead(_ context: LAContext) -> OSStatus {
        GrantStep.create.mark()
        guard let acl = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenPasscodeSetThisDeviceOnly,
                                                        .biometryCurrentSet, nil)
        else { return errSecParam }
        let identity: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: (Bundle.main.bundleIdentifier ?? "YunDu") + ".oneShotBiometry",
            kSecAttrAccount as String: "temporary"
        ]
        // Purge only an interrupted one-time check, never SSH or grant records.
        let previous = SecItemDelete(identity as CFDictionary)
        guard previous == errSecSuccess || previous == errSecItemNotFound else { return previous }
        let challenge = Data(UUID().uuidString.utf8)
        var create = identity
        create[kSecAttrAccessControl as String] = acl
        create[kSecValueData as String] = challenge
        let added = SecItemAdd(create as CFDictionary, nil)
        guard added == errSecSuccess else { return added }
        defer { SecItemDelete(identity as CFDictionary) }
        var read = identity
        read[kSecMatchLimit as String] = kSecMatchLimitOne
        read[kSecReturnData as String] = true
        // The item must not be readable without an interactive challenge.
        // Use a separate context and never send its result to the server.
        GrantStep.checkProtection.mark()
        let probe = LAContext()
        probe.interactionNotAllowed = true
        var silent = read
        silent[kSecUseAuthenticationContext as String] = probe
        var ignored: CFTypeRef?
        let initial = SecItemCopyMatching(silent as CFDictionary, &ignored)
        probe.invalidate()
        guard initial != errSecSuccess else { return unprotected }
        guard initial == errSecInteractionNotAllowed || initial == errSecAuthFailed else { return initial }
        read[kSecUseAuthenticationContext as String] = context
        var value: CFTypeRef?
        GrantStep.prompt.mark()
        let status = SecItemCopyMatching(read as CFDictionary, &value)
        guard status == errSecSuccess else { return status }
        return value as? Data == challenge ? errSecSuccess : errSecAuthFailed
    }

    #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
    // Exercise the real protected-item path without a human gesture.
    // The simulator may reject creation if no biometry is enrolled.
    static func negativeCheck() async -> Bool {
        defer { GrantStep.clear() }
        let context = LAContext()
        context.localizedReason = "仅测试本机验证"
        context.interactionNotAllowed = true
        defer { context.invalidate() }
        let result = await readChallenge(using: context)
        let stage = GrantStep.previous()
        GrantFixture.mark("protected-item-\(stage?.rawValue ?? "unknown")-\(result)")
        let path = URL.documentsDirectory.appendingPathComponent("biometry-negative")
        let row = "Protected Keychain check " + (stage?.rawValue ?? "unknown") + " " + String(result)
        try? Data(row.utf8).write(to: path, options: .atomic)
        if result == errSecSuccess || (stage != .create && stage != .checkProtection && stage != .prompt) { return false }
        do { try check(result); return false } catch { return true }
    }
    #endif
}
