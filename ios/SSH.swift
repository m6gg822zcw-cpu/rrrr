import Foundation
import Crypto
import NIOCore
@preconcurrency import NIOSSH
@preconcurrency import Citadel

struct SSHConfig: Sendable {
    let host: String
    let port: Int
    let user: String
    let secret: String
    let pin: String
    let useKey: Bool
}

struct HostKeyChallenge: LocalizedError, Sendable {
    let fingerprint: String
    var errorDescription: String? { "首次连接。请向服务器控制台核对 SSH 主机指纹后再信任。" }
}

private enum SSHFailure: LocalizedError {
    case invalidConfig, invalidKey, hostChanged, badHostKey, connect
    case path, dataLimit, upload, command, expired
    var errorDescription: String? {
        switch self {
        case .invalidConfig: return "请检查 SSH 地址、端口、用户名和登录凭据。"
        case .invalidKey: return "请使用未加密的 OpenSSH Ed25519 私钥，或改用 SSH 密码。"
        case .hostChanged: return "SSH 主机指纹已变化，已阻止登录。请先在云服务器控制台核实主机身份。"
        case .badHostKey: return "无法识别服务器返回的 SSH 主机公钥。"
        case .connect: return "SSH 连接失败，请检查网络、端口、账号和登录方式。"
        case .path: return "上传路径无效，请使用登录用户目录内的独立文件名。"
        case .dataLimit: return "单个文件不能超过 128 MiB。"
        case .upload: return "文件上传失败，请检查 SFTP、目录权限和剩余空间。"
        case .command: return "远程操作未正常结束，请先检查服务器状态，避免重复执行。"
        case .expired: return "SSH 已断开或超时。请重新连接并核对任务进度。"
        }
    }
}

// This delegate runs on an NIO event loop, before the server can receive
// credentials. No trust decision is made while the socket is open.
private final class PinValidator: NIOSSHClientServerAuthenticationDelegate, @unchecked Sendable {
    private let expected: String
    private let lock = NSLock()
    private var rejected: Error?

    init(_ expected: String) {
        self.expected = expected.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var rejection: Error? {
        lock.lock()
        defer { lock.unlock() }
        return rejected
    }

    func validateHostKey(hostKey: NIOSSHPublicKey, validationCompletePromise: EventLoopPromise<Void>) {
        let fields = String(openSSHPublicKey: hostKey).split(separator: " ")
        guard fields.count >= 2, let bytes = Data(base64Encoded: String(fields[1])) else {
            reject(SSHFailure.badHostKey, validationCompletePromise)
            return
        }
        let hash = Data(SHA256.hash(data: bytes)).base64EncodedString()
            .replacingOccurrences(of: "=", with: "")
        let actual = "SHA256:" + hash
        if expected.isEmpty {
            reject(HostKeyChallenge(fingerprint: actual), validationCompletePromise)
        } else if expected != actual {
            reject(SSHFailure.hostChanged, validationCompletePromise)
        } else {
            validationCompletePromise.succeed(())
        }
    }

    private func reject(_ error: Error, _ promise: EventLoopPromise<Void>) {
        lock.lock()
        rejected = error
        lock.unlock()
        promise.fail(error)
    }
}

// The app only accepts unencrypted OpenSSH Ed25519 files. Reject an unsupported
// cipher, KDF, malformed size or mismatched key before opening any network socket.
private enum ImportedKey {
    private static func field(_ source: inout ByteBuffer) -> ByteBuffer? {
        guard let n = source.readInteger(as: UInt32.self), Int(n) <= source.readableBytes else { return nil }
        return source.readSlice(length: Int(n))
    }

    private static func string(_ source: inout ByteBuffer, equals value: String) -> Bool {
        guard let bytes = field(&source) else { return false }
        return bytes.readableBytesView.elementsEqual(value.utf8)
    }

    static func decode(_ input: String) throws -> Curve25519.Signing.PrivateKey {
        guard input.utf8.count <= 16_384 else { throw SSHFailure.invalidKey }
        let pem = input.replacingOccurrences(of: "\r", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
        let start = "-----BEGIN OPENSSH PRIVATE KEY-----"
        let end = "-----END OPENSSH PRIVATE KEY-----"
        guard pem.hasPrefix(start), pem.hasSuffix(end),
              let encoded = Data(base64Encoded: String(pem.dropFirst(start.count).dropLast(end.count))
                .replacingOccurrences(of: "\n", with: "")) else { throw SSHFailure.invalidKey }
        var bytes = ByteBufferAllocator().buffer(capacity: encoded.count)
        bytes.writeBytes(encoded)
        guard bytes.readString(length: 15) == "openssh-key-v1\u{0}",
              string(&bytes, equals: "none"), string(&bytes, equals: "none"),
              string(&bytes, equals: ""), bytes.readInteger(as: UInt32.self) == 1,
              var header = field(&bytes), string(&header, equals: "ssh-ed25519"),
              let publicBytes = field(&header), publicBytes.readableBytes == 32, header.readableBytes == 0,
              var body = field(&bytes), body.readableBytes % 8 == 0, bytes.readableBytes == 0,
              let check = body.readInteger(as: UInt32.self), body.readInteger(as: UInt32.self) == check,
              string(&body, equals: "ssh-ed25519"), let inner = field(&body), inner == publicBytes,
              let pair = field(&body), pair.readableBytes == 64,
              pair.readableBytesView.suffix(32).elementsEqual(publicBytes.readableBytesView),
              field(&body) != nil, body.readableBytes < 8,
              body.readableBytesView.enumerated().allSatisfy({ Int($0.element) == $0.offset + 1 }),
              let key = try? Curve25519.Signing.PrivateKey(sshEd25519: pem),
              key.publicKey.rawRepresentation.elementsEqual(publicBytes.readableBytesView)
        else { throw SSHFailure.invalidKey }
        return key
    }
}

private actor TransferActivity {
    private var last = ContinuousClock().now
    func mark() { last = ContinuousClock().now }
    func remaining(_ limit: Duration) -> Duration { limit - last.duration(to: ContinuousClock().now) }
}

actor RemoteSSH {
    private let config: SSHConfig
    private var channel: SSHClient?
    private var opening: Task<SSHClient, Error>?
    private var generation = 0
    private var closed = false
    private var files: SFTPClient?
    private var openingFiles: Task<SFTPClient, Error>?
    private var fileGeneration = 0

    init(_ config: SSHConfig) { self.config = config }

    private static func open(_ config: SSHConfig) async throws -> SSHClient {
        guard (1...65535).contains(config.port), (1...253).contains(config.host.utf8.count),
              (1...255).contains(config.user.utf8.count), (1...16_384).contains(config.secret.utf8.count),
              config.host.rangeOfCharacter(from: .whitespacesAndNewlines) == nil,
              !config.host.contains("/"), !config.host.contains("@"),
              !config.user.contains("\u{0}"), !config.host.contains("\u{0}"),
              !config.secret.contains("\u{0}") else {
            throw SSHFailure.invalidConfig
        }
        let authentication: @Sendable () -> SSHAuthenticationMethod
        if config.useKey {
            let key = try ImportedKey.decode(config.secret)
            authentication = { .ed25519(username: config.user, privateKey: key) }
        } else {
            authentication = { .passwordBased(username: config.user, password: config.secret) }
        }
        let validator = PinValidator(config.pin)
        var settings = SSHClientSettings(host: config.host, port: config.port,
                                         authenticationMethod: authentication,
                                         hostKeyValidator: .custom(validator))
        settings.connectTimeout = .seconds(12)
        do {
            let client = try await SSHClient.connect(to: settings)
            if Task.isCancelled {
                try? await client.close()
                throw CancellationError()
            }
            return client
        } catch {
            if let reason = validator.rejection { throw reason }
            if Task.isCancelled { throw CancellationError() }
            throw SSHFailure.connect
        }
    }

    private func clearTransfers() {
        fileGeneration &+= 1
        openingFiles?.cancel()
        openingFiles = nil
        files = nil
    }

    private func disconnect(_ client: SSHClient) {
        // A timer or completion from an old session must never close its replacement.
        guard channel === client else { return }
        generation &+= 1
        clearTransfers()
        channel = nil
        // The parent SSH connection owns every subsystem and command channel.
        Task { try? await client.close() }
    }

    private func check(_ client: SSHClient) throws {
        try Task.checkCancellation()
        guard !closed, channel === client, client.isConnected else { throw SSHFailure.expired }
    }

    private func connected() async throws -> SSHClient {
        try Task.checkCancellation()
        guard !closed else { throw CancellationError() }
        if let channel {
            if channel.isConnected { return channel }
            disconnect(channel)
        }
        let epoch = generation
        let client: SSHClient
        if let opening {
            client = try await opening.value
        } else {
            let task = Task { [config] in try await Self.open(config) }
            opening = task
            defer { opening = nil }
            client = try await task.value
            guard !closed else {
                Task { try? await client.close() }
                throw CancellationError()
            }
        }
        guard !closed, epoch == generation, client.isConnected, channel == nil || channel === client else {
            throw SSHFailure.expired
        }
        channel = client
        return client
    }

    // Citadel uses a distinct request ID for each operation and dispatches all
    // requests on the SFTP event loop. Keep the subsystem alive across polls.
    // Each upload still has its own exclusive file handle and unique path.
    private func subsystem(for client: SSHClient) async throws -> SFTPClient {
        try check(client)
        if let files, files.isActive { return files }
        let pending: Task<SFTPClient, Error>
        if let openingFiles {
            pending = openingFiles
        } else {
            clearTransfers()
            pending = Task { try await client.openSFTP() }
            openingFiles = pending
        }
        let id = fileGeneration
        defer { if id == fileGeneration { openingFiles = nil } }
        let opened = try await pending.value
        guard fileGeneration == id, channel === client, opened.isActive else { throw SSHFailure.expired }
        files = opened
        try check(client)
        return opened
    }

    private func monitor(_ client: SSHClient, limit: Duration, activity: TransferActivity? = nil) -> Task<Void, Never> {
        Task { [weak self] in
            do {
                var remaining = limit
                while remaining > .zero {
                    try await Task.sleep(for: remaining)
                    remaining = await activity?.remaining(limit) ?? .zero
                }
                try Task.checkCancellation()
                await self?.expire(client)
            } catch { /* completed, disconnected or cancelled */ }
        }
    }

    private func expire(_ client: SSHClient) {
        guard !Task.isCancelled else { return }
        disconnect(client)
    }

    // Never replay a failed command. Callers should inspect the task ID on reconnect.
    // Each command is a fixed launcher or a status request. User text travels via SFTP.
    func run(_ command: String) async throws -> String {
        let client = try await connected()
        try check(client)
        let expiry = monitor(client, limit: .seconds(120))
        defer { expiry.cancel() }
        do {
            let result = try await client.executeCommand("(\n" + command + "\n) 2>/dev/null",
                                                         maxResponseSize: 8 * 1024 * 1024)
            try check(client)
            return String(decoding: result.readableBytesView, as: UTF8.self)
        } catch {
            if Task.isCancelled || closed { throw CancellationError() }
            if channel !== client || !client.isConnected { throw SSHFailure.expired }
            throw SSHFailure.command
        }
    }

    // Restrict file transfer to paths under the SSH login directory. Temporary
    // staging plus rename avoids exposing a partial request or following a
    // pre-existing destination symlink. The app creates the parent directory.
    func upload(_ data: Data, to path: String, progress: (@Sendable (Int) async -> Void)? = nil) async throws {
        guard data.count <= 128 * 1024 * 1024 else { throw SSHFailure.dataLimit }
        let parts = path.split(separator: "/", omittingEmptySubsequences: false)
        guard !parts.isEmpty, path.utf8.count <= 1024,
              parts.allSatisfy({ !$0.isEmpty && $0 != "." && $0 != ".." && $0.utf8.count < 240 }),
              path.range(of: "^[a-zA-Z0-9_.@/+\\-]+$", options: .regularExpression) != nil,
              !path.contains("\n"), !path.contains("\r") else { throw SSHFailure.path }
        let client = try await connected()
        try check(client)
        let prefix = parts.dropLast().map(String.init).joined(separator: "/")
        let tmp = (prefix.isEmpty ? "" : prefix + "/") + ".incoming-" + UUID().uuidString
        let activity = TransferActivity()
        // A large attachment may take minutes, but individual writes must progress.
        let expiry = monitor(client, limit: .seconds(40), activity: activity)
        defer { expiry.cancel() }
        var transfer: SFTPClient?
        do {
            let sftp = try await subsystem(for: client)
            transfer = sftp
            try check(client)
            await activity.mark()
            var attributes = SFTPFileAttributes()
            attributes.permissions = 0o600
            let file = try await sftp.openFile(filePath: tmp, flags: [.write, .create, .forceCreate],
                                              attributes: attributes)
            // Remove only a file that we successfully created ourselves.
            do {
                let allocator = ByteBufferAllocator()
                var cursor = 0
                var lastPercentage = -1
                while cursor < data.count {
                    try check(client)
                    // Citadel sends 32,000-byte SFTP write packets. A bounded
                    // batch avoids retaining a second copy of an entire upload.
                    let length = min(128_000, data.count - cursor)
                    let start = data.startIndex + cursor
                    var buffer = allocator.buffer(capacity: length)
                    buffer.writeBytes(data[start..<(start + length)])
                    try await file.write(buffer, at: UInt64(cursor))
                    cursor += length
                    await activity.mark()
                    if let progress {
                        let percent = (100 * cursor) / data.count
                        if percent != lastPercentage {
                            lastPercentage = percent
                            await progress(percent)
                        }
                    }
                }
                try await file.close()
                try check(client)
                try await sftp.rename(at: tmp, to: path)
                try check(client)
            } catch {
                if sftp.isActive, file.isActive { try? await file.close() }
                if sftp.isActive { try? await sftp.remove(at: tmp) }
                throw error
            }
        } catch {
            if let transfer, transfer === files, !transfer.isActive { clearTransfers() }
            if Task.isCancelled || closed { throw CancellationError() }
            if channel !== client || !client.isConnected { throw SSHFailure.expired }
            throw SSHFailure.upload
        }
    }

    func close() async {
        guard !closed else { return }
        closed = true
        opening?.cancel()
        opening = nil
        if let channel { disconnect(channel) }
        else { clearTransfers() }
    }
}
