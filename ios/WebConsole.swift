import SwiftUI
import WebKit

/// The existing console owns sign-in, sessions, key issuance and the remote keyboard.
/// No web content can call the app's SSH client, Keychain, clipboard or command runner.
@MainActor
struct WebConsole: View {
    let serverID: UUID
    let origin: String
    let destination: Int
    let store: WKWebsiteDataStore
    let expired: () -> Void
    let onClose: () -> Void

    @State private var attempt = UUID()
    @State private var failure: String?
    @State private var isLoading = true
    @State private var external: URL?
    @State private var recoveryPending = false
    @State private var recoveredOnce = false
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var phase

    private var route: ConsoleRoute? {
        ConsoleRoute(id: serverID, origin: origin, tab: destination)
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Button(action: onClose) {
                    Label("退出管理", systemImage: "lock")
                        .font(.subheadline.weight(.medium))
                        .frame(minHeight: 44)
                }
                Spacer(minLength: 0)
                if let route {
                    Label(route.authority, systemImage: "lock.fill")
                        .font(.caption.monospaced())
                        .lineLimit(1).truncationMode(.middle)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
                if isLoading && failure == nil && route != nil {
                    ProgressView().controlSize(.small).frame(width: 44, height: 44)
                } else if route != nil {
                    Button(action: retry) {
                        Image(systemName: "arrow.clockwise").frame(width: 44, height: 44)
                    }.accessibilityLabel("重新载入控制台")
                }
            }
            .padding(.leading, 14).padding(.trailing, 6)
            Divider()
            if let route {
                if let failure {
                    ContentUnavailableView {
                        Label("未能打开控制台", systemImage: "exclamationmark.triangle")
                    } description: {
                        Text(failure)
                    } actions: {
                        Button("重新连接", action: retry).buttonStyle(.bordered)
                    }
                } else {
                    ConsolePage(route: route, store:store, expired:expired, attempt: attempt, current: $attempt, failure: $failure,
                                loading: $isLoading, external: $external, recoveryPending: $recoveryPending)
                        .id(route).id(attempt)
                        .privacySensitive()
                }
            } else {
                ContentUnavailableView(
                    "地址无效", systemImage: "lock.trianglebadge.exclamationmark",
                    description: Text("请在服务器设置中填写 HTTPS 地址和端口。")
                )
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .foregroundStyle(.white)
        .tint(Color(red: 1, green: 0.87, blue: 0.65))
        .background(Color(red: 0.06, green: 0.075, blue: 0.165).ignoresSafeArea())
        .preferredColorScheme(.dark)
        .onChange(of: route) { _, _ in retry() }
        .onChange(of: recoveryPending) { _, _ in recoverWhenVisible() }
        .onChange(of: phase) { _, _ in recoverWhenVisible() }
        .task(id: attempt) {
            let token = attempt
            do { try await Task.sleep(for: .seconds(50)) } catch { return }
            guard token == attempt, isLoading, failure == nil, !recoveryPending else { return }
            isLoading = false
            failure = "控制台未完成加载，请确认网络后重新连接。"
        }
        .alert("在系统浏览器中打开？", isPresented: Binding(
            get: { external != nil },
            set: { if !$0 { external = nil } }
        ), presenting: external) { url in
            Button("取消", role: .cancel) {}
            Button("打开") { openURL(url) }
        } message: { url in
            Text(verbatim: url.absoluteString)
        }
    }

    private func recoverWhenVisible() {
        guard phase == .active, recoveryPending else { return }
        recoveryPending = false
        guard !recoveredOnce else {
            isLoading = false
            failure = "系统已释放网页进程。请关闭其他页面后重新连接。"
            return
        }
        // Reload a new GET for the trusted landing page. Don't resubmit a form,
        // refill the clipboard or repeat any user-initiated operation.
        recoveredOnce = true
        beginLoad()
    }

    private func retry() {
        recoveredOnce = false
        recoveryPending = false
        beginLoad()
    }

    private func beginLoad() {
        attempt = UUID()
        external = nil
        failure = nil
        isLoading = true
    }

    /// Called on profile removal, after dismissing all open consoles for this ID.
    static func clear(id: UUID) async {
        guard ConsoleRoute.valid(id) else { return }
        do {
            try await WKWebsiteDataStore.remove(forIdentifier: id)
        } catch {
            // WebKit can still be releasing a dismissed view. Clear the isolated
            // store even when its container cannot yet be removed.
            let store = WKWebsiteDataStore(forIdentifier: id)
            await store.removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(),
                                   modifiedSince: .distantPast)
            try? await WKWebsiteDataStore.remove(forIdentifier: id)
        }
    }
}

private struct ConsoleRoute: Hashable {
    let id: UUID
    let tab: Int
    let url: URL
    let authority: String

    static func valid(_ id: UUID) -> Bool {
        !["00000000-0000-0000-0000-000000000000", "FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF"]
            .contains(id.uuidString)
    }

    init?(id: UUID, origin: String, tab: Int) {
        guard Self.valid(id), (0...11).contains(tab),
              let base = URL(string: origin, encodingInvalidCharacters: false),
              base.scheme?.lowercased() == "https", let host = base.host, !host.isEmpty,
              base.user == nil, base.password == nil, base.query == nil, base.fragment == nil,
              (1...65535).contains(base.port ?? 443),
              base.path == "/" || base.path.isEmpty else { return nil }
        self.id = id
        self.tab = tab
        self.url = base.appendingPathComponent("nebula", isDirectory: true)
        self.authority = host + (base.port.map { ":\($0)" } ?? "")
    }

    func allows(_ candidate: URL?) -> Bool {
        guard let candidate, candidate.scheme?.lowercased() == "https",
              candidate.host?.lowercased() == url.host?.lowercased(),
              (candidate.port ?? 443) == (url.port ?? 443),
              candidate.user == nil, candidate.password == nil,
              let path = URLComponents(url: candidate, resolvingAgainstBaseURL: false)?.percentEncodedPath
        else { return false }
        return ["/nebula/", "/nebula/index.html"].contains(path)
    }
}

@MainActor
private struct ConsolePage: UIViewRepresentable {
    let route: ConsoleRoute
    let store: WKWebsiteDataStore
    let expired: () -> Void
    let attempt: UUID
    @Binding var current: UUID
    @Binding var failure: String?
    @Binding var loading: Bool
    @Binding var external: URL?
    @Binding var recoveryPending: Bool

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = store
        let script = """
        document.documentElement.dataset.yunduApp = '1';
        const gate = new MutationObserver(() => {
           const login = document.getElementById('adminForm');
           if (login) {
               gate.disconnect();
               login.hidden = true;
               window.webkit.messageHandlers.yunduExpired.postMessage('expired');
           }
        });
        gate.observe(document.documentElement, {childList:true, subtree:true});
        """
        config.userContentController.addUserScript(WKUserScript(source:script,injectionTime:.atDocumentStart,forMainFrameOnly:true))
        config.userContentController.add(context.coordinator,name:"yunduExpired")
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let view = WKWebView(frame: .zero, configuration: config)
        view.navigationDelegate = context.coordinator
        view.uiDelegate = context.coordinator
        view.isOpaque = false
        view.backgroundColor = .clear
        view.scrollView.backgroundColor = .clear
        view.scrollView.keyboardDismissMode = .interactive
        view.scrollView.contentInsetAdjustmentBehavior = .never
        view.allowsLinkPreview = false
        var request = URLRequest(url: route.url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 35)
        request.httpMethod = "GET"
        context.coordinator.navigation = view.load(request)
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {
        // Preserve focused inputs and the live authorization WebSocket across SwiftUI updates.
        context.coordinator.page = self
    }

    static func dismantleUIView(_ view: WKWebView, coordinator: Coordinator) {
        coordinator.active = false
        view.configuration.userContentController.removeScriptMessageHandler(forName:"yunduExpired")
        view.navigationDelegate = nil
        view.uiDelegate = nil
        view.stopLoading()
        view.endEditing(true)
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            guard current, message.frameInfo.isMainFrame, page.route.allows(message.webView?.url),
                  message.name == "yunduExpired", message.body as? String == "expired" else { return }
            active = false
            page.expired()
        }

        var page: ConsolePage
        var active = true
        var navigation: WKNavigation?
        private var current: Bool {
            active && page.current == page.attempt && page.failure == nil && !page.recoveryPending
        }
        private var routed = false

        init(_ page: ConsolePage) { self.page = page }

        private func fail(_ message: String) {
            guard current else { return }
            page.failure = message
            page.loading = false
        }

        func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            guard current else { return }
            self.navigation = navigation
            routed = false
        }

        func webView(_ webView: WKWebView,
                     decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
            guard current, let target = action.request.url else { return .cancel }
            if action.targetFrame?.isMainFrame == true && page.route.allows(target) {
                return .allow
            }
            if action.navigationType == .linkActivated, action.sourceFrame.isMainFrame,
               page.route.allows(webView.url), target.scheme?.lowercased() == "https",
               target.host?.isEmpty == false, target.user == nil, target.password == nil,
               page.external == nil {
                page.external = target
            } else if action.targetFrame?.isMainFrame == true && page.loading {
                fail("服务器返回了预期范围以外的地址，已停止跳转。请检查控制台地址。")
            }
            return .cancel
        }

        func webView(_ webView: WKWebView,
                     decidePolicyFor response: WKNavigationResponse) async -> WKNavigationResponsePolicy {
            guard current, response.isForMainFrame else { return .cancel }
            guard page.route.allows(response.response.url),
                  let http = response.response as? HTTPURLResponse else {
                fail("控制台跳转到了未授权的地址。")
                return .cancel
            }
            guard http.statusCode == 200, response.canShowMIMEType, http.mimeType == "text/html" else {
                fail("服务器未返回控制台页面（HTTP \(http.statusCode)）。请检查部署状态。")
                return .cancel
            }
            return .allow
        }

        func webView(_ webView: WKWebView, decideMediaCapturePermissionsFor origin: WKSecurityOrigin,
                     initiatedBy frame: WKFrameInfo, type: WKMediaCaptureType) async -> WKPermissionDecision {
            // The remote viewer uses a canvas and WebSocket. No local camera or microphone is needed.
            .deny
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            guard current, self.navigation === navigation, page.route.allows(webView.url) else { return }
            page.loading = false
            guard !routed else { return }
            routed = true
            // The document loads before the admin session check. Observe only the
            // console's public gate marker. Disconnect before go() re-renders it.
            let script = """
            if (window !== window.top || location.origin !== new URL(entry).origin ||
                !['/nebula/', '/nebula/index.html'].includes(location.pathname) ||
                !Number.isInteger(targetTab) || targetTab < 0 || targetTab > 11 ||
                typeof window.go !== 'function' || !document.body) return false;
            let done = false;
            const observer = new MutationObserver(routeIfReady);
            function routeIfReady() {
              if (done || location.origin !== new URL(entry).origin ||
                  !document.querySelector('nav:not([hidden])') ||
                  !/^[0-9]$/.test(document.body.dataset.page)) return;
              done = true;
              observer.disconnect();
              window.go(targetTab >= 10 ? 8 : targetTab);
              if (targetTab === 11) {
                const prompt = document.querySelector('main [data-do="conversationSettings"]');
                if (prompt) prompt.click();
                else if (typeof window.toast === 'function') window.toast('请先升级至云渡网关 3.3.0。');
              }
              if (targetTab === 10) {
                const trigger = document.querySelector('main [data-do="modelCatalog"]');
                if (trigger) trigger.click();
                else if (typeof window.toast === 'function') {
                  window.toast('请先在部署与备份中更新网关至 3.2.4，再进入密钥页');
                }
              }
            }
            observer.observe(document.body, {attributes: true, attributeFilter: ['data-page']});
            routeIfReady();
            return true;
            """
            webView.callAsyncJavaScript(script, arguments: ["entry": page.route.url.absoluteString,
                                                          "targetTab": page.route.tab],
                                        in: nil, in: .page) { [weak self] result in
                guard let self, self.current, self.navigation === navigation else { return }
                guard case .success(let value) = result, value as? Bool == true else {
                    self.fail("页面加载不完整，请重新连接并检查网页版本。")
                    return
                }
            }
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                     withError error: Error) {
            if navigation === self.navigation { handle(error) }
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!,
                     withError error: Error) {
            if navigation === self.navigation { handle(error) }
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            guard current else { return }
            page.external = nil
            page.loading = true
            page.recoveryPending = true
        }

        private func handle(_ error: Error) {
            switch (error as? URLError)?.code {
            case .cancelled: return
            case .serverCertificateUntrusted, .serverCertificateHasUnknownRoot,
                 .serverCertificateHasBadDate, .serverCertificateNotYetValid, .secureConnectionFailed:
                fail("HTTPS 校验失败。请核对服务器地址、证书和设备时间。")
            case .timedOut: fail("控制台连接超时，请检查网络和 HTTPS 端口。")
            default: fail("暂时无法连接，请检查网络、服务状态和控制台地址。")
            }
        }
    }
}
