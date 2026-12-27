#if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
import Foundation

/// Offline transport for the simulator only. It has no network connections,
/// does not accept saved hosts, and holds no production credentials.
actor GrantFixture {
    static let manual = ProcessInfo.processInfo.environment["YUNDU_MANUAL_TAP"] == "1"
    static let enabled = ProcessInfo.processInfo.environment["YUNDU_GRANT_CHECK"] == "1"
    static let host = Server(name: "离线验收", host: "grant-check.invalid", pin: "fixture")
    static let shared = GrantFixture()

    static func mark(_ value: String) {
        let path = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Documents/grant-check")
        try? FileManager.default.createDirectory(at: path.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? Data(value.utf8).write(to: path, options: .atomic)
    }

    // 64,000 scalar values, including multi-byte characters and trailing
    // whitespace. An unintentional trim changes the exact request.
    static let longPrompt = String(repeating: "云渡🌙test\n", count: 8_000)
    private var deliveries = 0
    private var testHistory: [[String:Any]] = []

    func receivedExactlyTwice() -> Bool { deliveries == 2 }

    private var attempts = 0
    private var prepared = 0
    private var accepted = 0
    private var revoked = 0
    private var started = ContinuousClock.now
    private var nonce = ""
    private var persistentId = ""

    func simulateVerification() async -> Bool {
        attempts += 1
        try? await Task.sleep(for: .milliseconds(220))
        return attempts == 2
    }

    func correct(_ pass: Int) -> Bool {
        switch pass {
        case 1: return prepared == 1 && attempts == 1 && accepted == 0 && revoked == 0
        case 2: return prepared == 2 && attempts == 2 && accepted == 1 && revoked == 0
        default: return prepared == 2 && attempts == 2 && accepted == 1 && revoked == 1 && persistentId.isEmpty
        }
    }

    func answer(_ req: [String: Any]) throws -> Data {
        let result: [String: Any]
        switch req["op"] as? String {
        case "status":
            result = ["apiVersion":"4.2", "authenticated":true, "installed":true,
                      "auth":"Offline", "fullAccess":true, "models":[String](),
                      "persistentId":persistentId, "persistentSupported":true]
        case "history":
            result = ["tasks": testHistory]
        case "start":
            let bytes = try JSONSerialization.data(withJSONObject: req)
            guard !Self.manual, req["mode"] as? String == "read",
                  let record = try JSONSerialization.jsonObject(with: bytes) as? [String:Any],
                  let prompt = record["prompt"] as? String,
                  prompt.utf8.elementsEqual(Self.longPrompt.utf8) else { throw Notice("Invalid long command") }
            deliveries += 1
            if deliveries == 1 { throw Notice("离线重试验证") }
            var task: [String:Any] = [
                "id": UUID().uuidString, "state": "completed", "mode": "read",
                "title": "离线验收", "events": [[String:Any]](), "model": "", "effort": "",
                "project": "", "created": Date().timeIntervalSince1970, "can_resume": true,
                "more": false
            ]
            testHistory = [task]
            var events: [[String:Any]] = []
            let chars = prompt.unicodeScalars
            var cursor = chars.startIndex
            while cursor < chars.endIndex {
                let end = chars.index(cursor, offsetBy: 4096, limitedBy: chars.endIndex) ?? chars.endIndex
                events.append(["seq": events.count + 1, "kind": "user", "text": String(chars[cursor..<end])])
                cursor = end
            }
            task["events"] = events
            result = task
        case "grant_prepare":
            prepared += 1
            started = .now
            nonce = UUID().uuidString
            result = ["nonce":nonce, "waitSeconds":5]
        case "grant_confirm":
            accepted += 1
            guard started.duration(to: .now) >= .seconds(5), req["biometric"] as? Bool == true,
                  req["nonce"] as? String == nonce, let token = req["token"] as? String,
                  token.count == 64, accepted == 1 else { throw Notice("Invalid confirmation") }
            persistentId = GrantToken.identifier(token)
            result = ["persistentId":persistentId]
        case "grant_revoke":
            revoked += 1
            guard !persistentId.isEmpty, req["persistentId"] as? String == persistentId else {
                throw Notice("Invalid revocation")
            }
            persistentId = ""
            result = ["persistentId":""]
        default:
            throw Notice("Unexpected request in offline test")
        }
        return try JSONSerialization.data(withJSONObject: result)
    }
}
#endif
