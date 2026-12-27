import Foundation
import LocalAuthentication
import SwiftUI
import UIKit
import WebKit

/// A fresh, server-scoped WebKit session for each approved console opening.
/// No webpage can invoke this type or learn the SSH or administrator password.
@MainActor final class ConsoleAccess: ObservableObject {
    @Published private(set) var expired = false
    private var generation = UUID()
    private var prompt: YDBiometricRequest?
    private var lifetime: Task<Void, Never>?
    private var active: (Session, WKWebsiteDataStore)?

    func cancel() {
        generation = UUID()
        prompt?.cancel()
        prompt = nil
        lifetime?.cancel()
        lifetime = nil
        if let (session, store) = active {
            active = nil
            session.close(store)
        }
    }

    func open(hub: Hub, server: Server) async throws -> WKWebsiteDataStore {
        cancel()
        expired = false
        let id = generation
        @MainActor func check(_ link: Channel? = nil) throws {
            guard !Task.isCancelled, id == generation, !hub.locked,
                  hub.active == server, UIApplication.shared.applicationState == .active else {
                throw CancellationError()
            }
            if let link {
                guard hub.ready, hub.channel === link, link.server == server else {
                    throw Notice("服务器连接已变化，请重新验证。")
                }
            }
        }
        try check()
        guard !server.pin.isEmpty, let origin = Session.origin(server.base) else {
            throw Notice("请先核验 SSH 主机指纹和 HTTPS 管理地址。")
        }
        if !hub.ready {
            await hub.refresh(force: true)
            // A concurrent refresh can already own the SSH handshake.
            for _ in 0..<120 {
                try check()
                if hub.ready || hub.issue != nil { break }
                try await Task.sleep(for: .milliseconds(100))
            }
        }
        guard let link = hub.channel, hub.ready else {
            throw Notice("请先连接服务器，再验证身份打开管理页。")
        }
        try check(link)
        if let reported = hub.health?.origin, !reported.isEmpty, Session.origin(reported) != origin {
            throw Notice("管理地址与服务器当前站点不一致，请核对 HTTPS 主机和端口。")
        }
        guard hub.grantIdentity.idle else { throw Notice("请先完成正在进行的身份验证。") }
        try await verify(origin)
        try check(link)
        let reply = try await link.deploy("console")
        let session = try Session(origin: origin, reported: reply.consoleOrigin, value: reply.consoleSession)
        let store = WKWebsiteDataStore.nonPersistent()
        do {
            try check(link)
            try await session.install(store)
            try check(link)
        } catch {
            // The server may have created the session just as the user switched
            // devices or closed this page. Retire only that response.
            session.close(store)
            throw error
        }
        active = (session, store)
        lifetime = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(Session.seconds)) } catch { return }
            guard let self, id == self.generation else { return }
            self.cancel()
            self.expired = true
        }
        return store
    }

    private func verify(_ origin: URL) async throws {
        guard DeviceIdentity.hasUsage else { throw Notice(DeviceIdentity.missingUsage) }
        // Use the same one-shot, biometrics-only Objective-C callback as the
        // grant flow. The private LA reply queue never enters Swift or WebKit.
        let request = YDBiometricRequest()
        let marker = URL.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        prompt = request
        defer {
            request.cancel()
            if prompt === request { prompt = nil }
            try? FileManager.default.removeItem(at: marker)
        }
        request.begin(reason: "登录 \(origin.absoluteString) 的云渡管理页", marker: marker, interactive: true)
        let deadline = ContinuousClock.now.advanced(by: .seconds(85))
        while request.outcome == nil {
            guard prompt === request else { throw CancellationError() }
            guard ContinuousClock.now < deadline else { throw Notice("身份验证超时，请重试。") }
            try await Task.sleep(for: .milliseconds(80))
        }
        guard prompt === request, let code = request.outcome?.intValue else { throw CancellationError() }
        let foreground = ContinuousClock.now.advanced(by: .seconds(8))
        while ContinuousClock.now < foreground {
            try Task.checkCancellation()
            guard prompt === request else { throw CancellationError() }
            if UIApplication.shared.applicationState == .active {
                try await Task.sleep(for: .milliseconds(200))
                if UIApplication.shared.applicationState == .active { break }
            }
            try await Task.sleep(for: .milliseconds(80))
        }
        guard prompt === request, UIApplication.shared.applicationState == .active else { throw CancellationError() }
        switch code {
        case 0: return
        case LAError.Code.biometryLockout.rawValue, LAError.Code.biometryNotAvailable.rawValue,
             LAError.Code.biometryNotEnrolled.rawValue:
            throw Notice(DeviceIdentity.availabilityMessage(code))
        default:
            throw Notice("身份验证未通过或已取消，管理页仍锁定。")
        }
    }

    private struct Session {
        static let seconds = 1800
        let base: URL
        let cookie: HTTPCookie

        // Accept only canonical HTTPS hosts with an optional explicit port.
        // In particular, never send a session to a host supplied by a redirect.
        static func origin(_ text: String) -> URL? {
            guard text.utf8.count <= 275, text.utf8.allSatisfy({ $0 > 32 && $0 < 127 }),
                  let url = URL(string: text, encodingInvalidCharacters: false),
                  url.scheme?.lowercased() == "https", let host = url.host?.lowercased(),
                  host.range(of: #"\A[a-z0-9][a-z0-9.\-]*[a-z0-9]\z"#, options: .regularExpression) != nil,
                  !host.contains(".."), (1...65535).contains(url.port ?? 443),
                  url.user == nil, url.password == nil, url.query == nil, url.fragment == nil,
                  url.path.isEmpty || url.path == "/" else { return nil }
            let exact = "https://" + host + (url.port.map { ":\($0)" } ?? "")
            guard text.lowercased() == exact || text.lowercased() == exact + "/" else { return nil }
            return URL(string: url.port == 443 ? "https://" + host : exact)
        }

        init(origin: URL, reported: String?, value: String?) throws {
            guard let reported, Self.origin(reported) == origin, let token = value,
                  token.range(of: #"\A[A-Za-z0-9_-]{16,192}\z"#, options: .regularExpression) != nil else {
                throw Notice("服务器未返回匹配的管理会话，请核对站点地址并重新连接。")
            }
            let formatter = DateFormatter()
            formatter.locale = Locale(identifier: "en_US_POSIX")
            formatter.calendar = Calendar(identifier: .gregorian)
            formatter.timeZone = TimeZone(secondsFromGMT: 0)
            formatter.dateFormat = "EEE, dd MMM yyyy HH:mm:ss 'GMT'"
            let deadline = Date().addingTimeInterval(TimeInterval(Self.seconds))
            let fields = ["Set-Cookie": "aistudio_admin=\(token); Path=/api; Secure; HttpOnly; SameSite=Strict; Expires=\(formatter.string(from: deadline))"]
            // Omitting Domain creates a host-only cookie. The web view's own
            // navigation policy independently checks the exact HTTPS port.
            let endpoint = origin.appendingPathComponent("api/auth/login")
            guard let item = HTTPCookie.cookies(withResponseHeaderFields: fields, for: endpoint).first,
                  item.value == token, item.domain.lowercased() == origin.host?.lowercased(),
                  item.path == "/api", item.isSecure, item.isHTTPOnly,
                  let expires = item.expiresDate, abs(expires.timeIntervalSince(deadline)) < 2 else {
                throw Notice("无法建立受保护的临时会话，请稍后重试。")
            }
            base = origin
            cookie = item
        }

        @MainActor func install(_ store: WKWebsiteDataStore) async throws {
            guard !store.isPersistent else { throw Notice("管理页仅允许使用临时存储。") }
            await store.httpCookieStore.setCookie(cookie)
            let saved = await store.httpCookieStore.allCookies()
            guard saved.contains(where: {
                $0.name == cookie.name && $0.value == cookie.value && $0.isSecure && $0.isHTTPOnly
                    && $0.domain.lowercased() == cookie.domain.lowercased() && $0.path == "/api"
            }) else { throw Notice("未能建立网页会话，请重新验证。") }
        }

        var logout: URLRequest {
            var request = URLRequest(url: base.appendingPathComponent("api/auth/logout"),
                                     cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 6)
            request.httpMethod = "POST"
            request.httpShouldHandleCookies = false
            request.httpBody = Data("{}".utf8)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue(base.absoluteString, forHTTPHeaderField: "Origin")
            request.setValue("1", forHTTPHeaderField: "X-Yundu")
            request.setValue("aistudio_admin=" + cookie.value, forHTTPHeaderField: "Cookie")
            return request
        }

        @MainActor func close(_ store: WKWebsiteDataStore) {
            // Local deletion never waits on a network response.
            store.removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast) {}
            let options = URLSessionConfiguration.ephemeral
            options.httpCookieStorage = nil
            options.urlCredentialStorage = nil
            options.urlCache = nil
            options.httpShouldSetCookies = false
            options.timeoutIntervalForResource = 8
            let session = URLSession(configuration: options, delegate: LogoutPolicy(), delegateQueue: nil)
            session.dataTask(with: logout).resume()
            session.finishTasksAndInvalidate()
        }
    }

    #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
    static func checkSession() async throws {
        let value = String(repeating: "A0_-", count: 8)
        let address = "https://console.example.invalid:8443"
        guard let origin = Session.origin(address),
              Session.origin("https://Console.Example.INVALID:8443/") == origin,
              Session.origin("https://console.example.invalid:443") == Session.origin("https://console.example.invalid")
        else { throw Notice("console-origin") }
        for other in ["http://console.example.invalid:8443", address + "/nebula/", address + "?x", address + "#x",
                      "https://console.example.invalid:8444", "https://other.invalid:8443", address + "@other.invalid"] {
            if (try? Session(origin: origin, reported: other, value: value)) != nil { throw Notice("console-host") }
        }
        for invalid in ["", "short", value + "; Domain=invalid", value + "\r\nX: 1", String(repeating: "B", count: 193)] {
            if (try? Session(origin: origin, reported: address, value: invalid)) != nil { throw Notice("console-value") }
        }
        for endpoint in [address, "https://192.0.2.1:8443"] {
            guard let url = Session.origin(endpoint) else { throw Notice("console-address") }
            let session = try Session(origin: url, reported: endpoint, value: value)
            let logout = session.logout
            guard session.cookie.expiresDate.map({ (1790.0...1801.0).contains($0.timeIntervalSinceNow) }) == true,
                  logout.url?.absoluteString == endpoint + "/api/auth/logout",
                  logout.value(forHTTPHeaderField: "Origin") == endpoint, !logout.httpShouldHandleCookies
            else { throw Notice("console-limits") }
            let store = WKWebsiteDataStore.nonPersistent()
            try await session.install(store)
            let otherStore = WKWebsiteDataStore.nonPersistent()
            let unrelated = await otherStore.httpCookieStore.allCookies()
            guard unrelated.isEmpty else { throw Notice("console-isolation") }
            await store.removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast)
            let remaining = await store.httpCookieStore.allCookies()
            guard remaining.isEmpty else { throw Notice("console-erasure") }
        }
    }
    #endif
}

private final class LogoutPolicy: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}
