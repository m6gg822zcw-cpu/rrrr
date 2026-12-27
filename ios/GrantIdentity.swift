import Foundation
import LocalAuthentication
import UIKit

// Only a fixed stage code survives an interrupted request. No host, token,
// identity, prompt or task content is written to the diagnostic file.
enum GrantStep: String {
    case button = "G01", context = "G02", prompt = "G04"
    case returned = "G05", save = "G06", submit = "G07", receipt = "G08"
    case test = "T01", callback = "G10", result = "G11", active = "G12"

    var title: String {
        switch self {
        case .button: return "确认风险"
        case .context: return "初始化系统验证"
        case .prompt: return "等待系统生物识别回复"
        case .callback: return "系统验证已经回复"
        case .result: return "主线程读取验证结果"
        case .returned: return "等待应用回到前台"
        case .active: return "前台核对授权状态"
        case .save: return "写入本机授权"
        case .submit: return "等待服务器授权回执"
        case .receipt: return "更新授权状态"
        case .test: return "启动本机验证测试"
        }
    }
    // Do not mistake a 4.2.2 G04 marker for an interruption in this build.
    static let location = URL.applicationSupportDirectory.appendingPathComponent("grant-stage-424")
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

// No auth callback mutates view state. Only this owner consumes a single-use
// outcome, after the application is active. No Keychain operations are part
// of the prompt. Saving a server grant is a distinct operation after success.
@MainActor final class GrantIdentity {
    private var current: YDBiometricRequest?
    var idle: Bool { current == nil }
    let interrupted = GrantStep.previous()

    func cancel() {
        let request = current
        current = nil
        request?.cancel()
    }

    func verify(_ reason: String) async throws {
        guard idle, !Task.isCancelled, UIApplication.shared.applicationState == .active else {
            throw CancellationError()
        }
        guard DeviceIdentity.hasUsage else { throw Notice(DeviceIdentity.missingUsage) }
        GrantStep.context.mark()
        let request = YDBiometricRequest()
        current = request
        defer { if current === request { cancel() } }
        GrantStep.prompt.mark()
        request.begin(reason: reason, marker: GrantStep.location, interactive: true)
        let code = try await Self.wait(for: request, timeout: .seconds(85))
        guard current === request, !Task.isCancelled else { throw CancellationError() }
        GrantStep.returned.mark()
        try await Self.waitForForeground()
        guard current === request, !Task.isCancelled else { throw CancellationError() }
        GrantStep.active.mark()
        try Self.check(code)
    }

    private static func wait(for request: YDBiometricRequest, timeout: Duration) async throws -> Int {
        let limit = ContinuousClock.now.advanced(by: timeout)
        while ContinuousClock.now < limit {
            try Task.checkCancellation()
            if let result = request.outcome {
                GrantStep.result.mark()
                return result.intValue
            }
            try await Task.sleep(for: .milliseconds(80))
        }
        throw Notice("系统验证超时，未提交授权。请在应用前台重试。")
    }

    private static func waitForForeground() async throws {
        let limit = ContinuousClock.now.advanced(by: .seconds(8))
        while ContinuousClock.now < limit {
            if UIApplication.shared.applicationState == .active {
                // Require a stable foreground after the Face ID animation.
                try await Task.sleep(for: .milliseconds(200))
                if UIApplication.shared.applicationState == .active { return }
            }
            try await Task.sleep(for: .milliseconds(80))
        }
        throw Notice("云渡未返回前台，验证已取消。")
    }

    private static func check(_ code: Int) throws {
        guard code != 0 else { return }
        switch code {
        case LAError.Code.biometryLockout.rawValue,
             LAError.Code.biometryNotAvailable.rawValue,
             LAError.Code.biometryNotEnrolled.rawValue:
            throw Notice(DeviceIdentity.availabilityMessage(code))
        case LAError.Code.authenticationFailed.rawValue, LAError.Code.userCancel.rawValue,
             LAError.Code.systemCancel.rawValue, LAError.Code.appCancel.rawValue,
             LAError.Code.userFallback.rawValue:
            throw Notice("已取消或未通过身份验证，未提交授权。")
        default:
            throw Notice("设备验证未完成（\(code)），未提交授权。")
        }
    }

    #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
    // Use the production callback without permitting an interactive prompt.
    // Require an actual error from LocalAuthentication, never a timeout or
    // a positive result from a simulator without biometric hardware.
    static func negativeCheck() async -> Bool {
        let request = YDBiometricRequest()
        defer { request.cancel(); GrantStep.clear() }
        GrantStep.prompt.mark()
        request.begin(reason: "仅测试本机验证", marker: GrantStep.location, interactive: false)
        do {
            let code = try await wait(for: request, timeout: .seconds(12))
            guard code < 0, code > -10000, GrantStep.previous() == .result else { return false }
            do { try check(code); return false } catch {
                let row = "Biometry callback rejected " + String(code)
                try Data(row.utf8).write(to: URL.documentsDirectory.appendingPathComponent("biometry-negative"),
                                         options: .atomic)
            }
            return true
        } catch { return false }
    }
    #endif
}
