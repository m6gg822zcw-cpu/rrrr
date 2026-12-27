import Foundation
import LocalAuthentication

/// The installed bundle can differ from the archive after third-party signing.
/// Reject an incomplete privacy declaration before constructing the auth prompt.
enum DeviceIdentity {
    static var hasUsage: Bool {
        validUsage(Bundle.main.object(forInfoDictionaryKey: "NSFaceIDUsageDescription") as? String)
    }

    static func validUsage(_ description: String?) -> Bool {
        guard let text = description?.trimmingCharacters(in: .whitespacesAndNewlines) else { return false }
        return !text.isEmpty && !text.contains("$(")
    }

    static let missingUsage = "当前安装包缺少面容 ID 用途说明。请重新签名安装，保留 NSFaceIDUsageDescription。没有授予权限。"

    @MainActor static func canUnlock() -> Bool {
        guard hasUsage else { return false }
        var error: NSError?
        return LAContext().canEvaluatePolicy(.deviceOwnerAuthentication, error: &error)
    }

    // Apple's callback can run on a private queue. Only resume the awaiting
    // task there. The caller owns the context, lifecycle and all UI state.
    @MainActor
    static func evaluate(_ context: LAContext, reason: String, policy: LAPolicy) async -> Bool {
        guard hasUsage else { return false }
        return await withCheckedContinuation { result in
            context.evaluatePolicy(policy, localizedReason: reason) { @Sendable ok, _ in
                result.resume(returning: ok)
            }
        }
    }

    static func availabilityMessage(_ error: NSError?) -> String {
        guard let code = error?.code else { return "无法启动身份验证，请检查面容 ID 或触控 ID 设置。" }
        switch code {
        case LAError.Code.biometryLockout.rawValue:
            return "生物识别已锁定，请用锁屏密码解锁设备后再试。"
        case LAError.Code.biometryNotEnrolled.rawValue:
            return "请先在系统设置中录入面容 ID 或触控 ID。"
        case LAError.Code.biometryNotAvailable.rawValue:
            return "生物识别不可用，请检查系统设置中是否允许云渡使用面容 ID。"
        default:
            return "无法启动身份验证，请检查设备是否已解锁，并稍后再试。"
        }
    }
}
