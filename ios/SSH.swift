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

actor RemoteSSH {
    private let config: SSHConfig
    private var channel: SSHClient?
    private var opening: Task<SSHClient, Error>?
    private var generation = 0

    init(_ config: SSHConfig) { self.config = config }

    private static func open(_ config: SSHConfig) async throws -> SSHClient {
        guard (1...65535).contains(config.port), !config.host.isEmpty, !config.user.isEmpty,
              !config.secret.isEmpty,
              config.host.rangeOfCharacter(from: .whitespacesAndNewlines) == nil,
              !config.host.contains("/"), !config.host.contains("@"),
              !config.user.contains("\u{0}"), !config.host.contains("\u{0}") else {
            throw SSHFailure.invalidConfig
        }
        let authentication: @Sendable () -> SSHAuthenticationMethod
        if config.useKey {
            let pem = config.secret.replacingOccurrences(of: "\r", with: "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard pem.utf8.count <= 16384,
                  let key = try? Curve25519.Signing.PrivateKey(sshEd25519: pem) else {
                throw SSHFailure.invalidKey
            }
            authentication = { .ed25519(username: config.user, privateKey: key) }
        } else {
            authentication = { .passwordBased(username: config.user, password: config.secret) }
        }
        let validator = PinValidator(config.pin)
        var settings = SSHClientSettings(host: config.host, port: config.port,
                                         authenticationMethod: authentication,
                                         hostKeyValidator: .custom(validator))
        settings.connectTimeout = .seconds(15)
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

    private func connected() async throws -> SSHClient {
        try Task.checkCancellation()
        if let channel, channel.isConnected { return channel }
        let epoch = generation
        if let opening {
            let client = try await opening.value
            guard epoch == generation else { throw SSHFailure.expired }
            return client
        }
        let task = Task { [config] in try await Self.open(config) }
        opening = task
        defer { if generation == epoch { opening = nil } }
        let client = try await task.value
        guard generation == epoch else {
            try? await client.close()
            throw SSHFailure.expired
        }
        channel = client
        return client
    }

    // Never replay a failed command. Callers should inspect the task ID on reconnect.
    // Each command is a fixed launcher or a status request. User text travels via SFTP.
    func run(_ command: String) async throws -> String {
        let client = try await connected()
        try Task.checkCancellation()
        let expiry = Task {
            try await Task.sleep(nanoseconds: 120_000_000_000)
            try Task.checkCancellation()
            try? await client.close()
        }
        defer { expiry.cancel() }
        do {
            let result = try await client.executeCommand("(\n" + command + "\n) 2>/dev/null",
                                                         maxResponseSize: 8 * 1024 * 1024)
            guard client.isConnected else { throw SSHFailure.expired }
            return String(decoding: result.readableBytesView, as: UTF8.self)
        } catch {
            if Task.isCancelled { throw CancellationError() }
            if !client.isConnected { throw SSHFailure.expired }
            throw SSHFailure.command
        }
    }

    // Restrict file transfer to paths under the SSH login directory. Temporary
    // staging plus rename avoids exposing a partial request or following a
    // pre-existing destination symlink. The app creates the parent directory.
    func upload(_ data: Data, to path: String) async throws {
        guard data.count <= 128 * 1024 * 1024 else { throw SSHFailure.dataLimit }
        let parts = path.split(separator: "/", omittingEmptySubsequences: false)
        guard !parts.isEmpty, path.utf8.count <= 1024,
              parts.allSatisfy({ !$0.isEmpty && $0 != "." && $0 != ".." && $0.utf8.count < 240 }),
              path.range(of: "^[a-zA-Z0-9_.@/+\\-]+$", options: .regularExpression) != nil,
              !path.contains("\n"), !path.contains("\r") else { throw SSHFailure.path }
        let client = try await connected()
        let prefix = parts.dropLast().map(String.init).joined(separator: "/")
        let tmp = (prefix.isEmpty ? "" : prefix + "/") + ".incoming-" + UUID().uuidString
        let expiry = Task {
            try await Task.sleep(nanoseconds: 900_000_000_000)
            try Task.checkCancellation()
            try? await client.close()
        }
        defer { expiry.cancel() }
        do {
            try await client.withSFTP { sftp in
                var attributes = SFTPFileAttributes()
                attributes.permissions = 0o600
                do {
                    try await sftp.withFile(filePath: tmp, flags: [.write, .create, .forceCreate],
                                            attributes: attributes) { file in
                        var cursor = 0
                        while cursor < data.count {
                            try Task.checkCancellation()
                            let length = min(512 * 1024, data.count - cursor)
                            let start = data.startIndex + cursor
                            var buffer = ByteBufferAllocator().buffer(capacity: length)
                            buffer.writeBytes(data[start..<(start + length)])
                            try await file.write(buffer, at: UInt64(cursor))
                            cursor += length
                        }
                    }
                    try Task.checkCancellation()
                    try await sftp.rename(at: tmp, to: path)
                } catch {
                    try? await sftp.remove(at: tmp)
                    throw error
                }
            }
        } catch {
            if Task.isCancelled { throw CancellationError() }
            if !client.isConnected { throw SSHFailure.expired }
            throw SSHFailure.upload
        }
    }

    func close() async {
        generation &+= 1
        opening?.cancel()
        opening = nil
        let old = channel
        channel = nil
        try? await old?.close()
    }
}
