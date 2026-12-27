import Foundation
import CryptoKit

/// A bounded immutable snapshot, never a path supplied to a remote command.
/// The known package digest is public. No site source or archive is in the app.
struct SitePackage: Sendable {
    static let maximum = 64_000_000
    static let trusted324 = "a648b8471b4acb9347babb156227968cd22d1ad15cb4beb69dcf20de3b126f08"
    static let trusted330 = "29cade0de5870cef6e7a8588d495bac7359e292f1ac9c480dfe3feba93fb2ad7"
    let name: String
    let bytes: Data
    let digest: String
    var known: Bool { digest == Self.trusted324 || digest == Self.trusted330 }
    var release: String { digest == Self.trusted330 ? "3.3.0" : "3.2.4" }

    func matches(_ source: String) -> Bool {
        known || source.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == digest
    }

    private init(name: String, bytes: Data) throws {
        guard bytes.count >= 20, bytes.count <= Self.maximum,
              bytes.starts(with: [0x1f,0x8b,0x08]) else {
            throw Notice("请使用未解压的云渡站点 .tar.gz 部署包，最大 64 MB。")
        }
        self.name = String(name.prefix(128))
        self.bytes = bytes
        self.digest = SHA256.hash(data:bytes).map { String(format:"%02x",$0) }.joined()
    }

    static func load(_ url: URL) async throws -> SitePackage {
        let worker = Task.detached(priority: .userInitiated) { () throws -> SitePackage in
            try Task.checkCancellation()
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            let name = url.lastPathComponent
            guard url.isFileURL, name.lowercased().hasSuffix(".tar.gz") || name.lowercased().hasSuffix(".tgz") else {
                throw Notice("请选择 .tar.gz 或 .tgz 站点包。IPA、ZIP 和普通附件不能用于部署。")
            }
            var error: NSError?
            var result: Result<SitePackage,Error>?
            NSFileCoordinator().coordinate(readingItemAt: url, options: .withoutChanges, error: &error) { location in
                result = Result {
                    let props = try location.resourceValues(forKeys: [.isRegularFileKey,.isSymbolicLinkKey,.fileSizeKey])
                    guard props.isRegularFile == true, props.isSymbolicLink != true,
                          let size = props.fileSize, (20...Self.maximum).contains(size) else {
                        throw Notice("需要有效的站点包，压缩后不能超过 64 MB。")
                    }
                    let file = try FileHandle(forReadingFrom: location)
                    defer { try? file.close() }
                    var data = Data()
                    data.reserveCapacity(size)
                    while data.count <= size {
                        try Task.checkCancellation()
                        guard let block = try file.read(upToCount: min(256*1024, size+1-data.count)), !block.isEmpty else { break }
                        data.append(block)
                    }
                    guard data.count == size else { throw Notice("读取期间文件发生变化，请重新选择。") }
                    return try SitePackage(name:name,bytes:data)
                }
            }
            try Task.checkCancellation()
            guard error == nil, let result else { throw Notice("无法读取站点包，请先下载到本机再选择。") }
            return try result.get()
        }
        return try await withTaskCancellationHandler {
            try await worker.value
        } onCancel: { worker.cancel() }
    }
}

struct VerifiedSite: Sendable {
    let archive: SitePackage
    init?(_ package: SitePackage?, expected: String) {
        guard let package, package.matches(expected) else { return nil }
        archive = package
    }
}

#if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
extension SitePackage {
    static func checkImport() async throws {
        let dir = URL.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:dir,withIntermediateDirectories:false)
        defer { try? FileManager.default.removeItem(at:dir) }
        let file = dir.appendingPathComponent("unit.tar.gz")
        let sample = Data([0x1f,0x8b,0x08]+Array(repeating:UInt8(42),count:48))
        try sample.write(to:file)
        let original = try await SitePackage.load(file)
        try Data("invalid archive contents".utf8).write(to:file)
        guard original.bytes == sample, !original.known,
              VerifiedSite(original,expected:"") == nil,
              VerifiedSite(original,expected:String(repeating:"0",count:64)) == nil,
              VerifiedSite(original,expected:original.digest.uppercased()) != nil else {
            throw Notice("package-snapshot-failed")
        }
        do {
            _ = try await SitePackage.load(file)
        } catch { return }
        throw Notice("package-gzip-failed")
    }
}
#endif
