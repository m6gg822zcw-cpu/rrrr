import Foundation
import SwiftUI
import CryptoKit
import Security
import LocalAuthentication

struct Server: Codable, Identifiable, Equatable {
    var id = UUID()
    var name = ""
    var host = ""
    var port = 22
    var user = "ubuntu"
    var pin = ""
    var useKey = false
    var site = ""
    var origin = ""
    var base: String { origin.isEmpty ? "https://\(host):8443" : origin }
}
struct VaultEntry: Codable {
    var secret = ""
    var sudo = ""
}
struct Notice: LocalizedError {
    let message: String
    init(_ m: String) { message = m }
    var errorDescription: String? { message }
}
actor Vault {
    static let shared = Vault()
    private func query(_ id: UUID) -> [String:Any] {
        [kSecClass as String:kSecClassGenericPassword, kSecAttrService as String:(Bundle.main.bundleIdentifier ?? "YunDu") + ".servers",kSecAttrAccount as String:id.uuidString]
    }
    func save(_ id: UUID, _ item: VaultEntry) throws {
        var q = query(id)
        let fields: [String:Any] = [kSecValueData as String:try JSONEncoder().encode(item),
                                    kSecAttrAccessible as String:kSecAttrAccessibleWhenUnlockedThisDeviceOnly]
        var status = SecItemUpdate(q as CFDictionary,fields as CFDictionary)
        if status == errSecItemNotFound {
            q.merge(fields) { _,b in b }
            status = SecItemAdd(q as CFDictionary,nil)
        }
        guard status == errSecSuccess else { throw Notice("钥匙串写入失败。请检查应用签名及设备解锁状态。") }
    }
    func read(_ id: UUID) throws -> VaultEntry {
        var q=query(id)
        q[kSecReturnData as String]=true
        var obj: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary,&obj)==errSecSuccess, let b=obj as? Data
        else { throw Notice("未读到登录凭据，请解锁手机或重新编辑服务器。") }
        return try JSONDecoder().decode(VaultEntry.self,from:b)
    }
    func remove(_ id: UUID) { SecItemDelete(query(id) as CFDictionary) }
}
struct SystemReading: Decodable {
    struct Service: Decodable { let name, state: String }
    let site, origin, codex: String
    let bridge: String?
    let codexReady: Bool?
    let codexIssue: String?
    let cpu, memory, disk: Double
    let uptime, rx, tx, tlsDays: Int
    let backup: Bool
    let containers: [Service]
}
struct InstallJob: Decodable {
    let id, action, state: String
    let progress: Int
    let logs: [String]
    var busy: Bool { state == "running" }
}
struct Response: Decodable {
    let job: InstallJob?
    let health: SystemReading?
    let consoleSession: String?
    let consoleOrigin: String?
}
actor Channel {
    let ssh: RemoteSSH
    let server: Server
    private let sudo: String
    init(_ server: Server, entry: VaultEntry) {
        self.server=server
        sudo=entry.sudo
        ssh=RemoteSSH(SSHConfig(host:server.host, port:server.port, user:server.user, secret:entry.secret, pin:server.pin, useKey:server.useKey))
    }
    private var closed=false
    func close() async { closed=true; await ssh.close() }
    func ensureActive() throws {
        try Task.checkCancellation()
        if closed { throw CancellationError() }
    }
    func asset(_ file:String) throws -> Data {
        try ensureActive()
        guard let url=Bundle.main.url(forResource:file,withExtension:nil) else { throw Notice("安装资源缺失，请检查应用包。") }
        return try Data(contentsOf:url)
    }
    @discardableResult
    private func sync(_ file: String, to path: String) async throws -> String {
        let bytes=try asset(file)
        let sha=SHA256.hash(data:bytes).map { String(format:"%02x",$0) }.joined()
        let tmp=".yundu4/inbox/\(UUID().uuidString).tmp"
        let final=".yundu4/"+path
        let exists = try await ssh.run("cd \"$HOME\" && if test -f \(final) && ! test -L \(final) && echo '\(sha)  \(final)' | sha256sum -c --status; then printf same; else printf new; fi")
        if !exists.hasSuffix("same") {
            try await ssh.upload(bytes,to:tmp)
            _ = try await ssh.run("set -eu; cd \"$HOME\"; echo '\(sha)  \(tmp)' | sha256sum -c --status && mv -Tf \(tmp) \(final)")
        }
        return sha
    }
    func prepare() async throws {
        let check = try await ssh.run("""
        set -eu
        cd "$HOME"
        umask 077
        for d in .yundu4 .yundu4/inbox; do
          test ! -L "$d"
          mkdir -p "$d"
          test -O "$d"
          chmod 700 "$d"
        done
        find .yundu4/inbox -maxdepth 1 -type f -mmin +60 -delete
        if /usr/bin/python3 -I -c 'import sys; assert sys.version_info >= (3,10)' >/dev/null 2>&1; then printf ready; else printf python; fi
        """)
        guard check.hasSuffix("ready") else { throw Notice("需要 Python 3.10 以上版本。建议使用 Ubuntu 22.04、24.04 或 Debian 12 系统镜像。") }
        try await sync("deploy.py.txt",to:"deploy.py")
        try await sync("agent.py.txt",to:"agent.py")
    }
    private struct Envelope: Decodable {
        let ok: Bool
        let error: String?
    }
    private func rpc(_ name: String,_ request:[String:Any]) async throws -> Data {
        try ensureActive()
        guard JSONSerialization.isValidJSONObject(request) else {
            throw Notice("请求参数无效，请检查任务设置。")
        }
        let id=UUID().uuidString
        let inbox=".yundu4/inbox/"+id+".json"
        let payload=try JSONSerialization.data(withJSONObject:request)
        try await ssh.upload(payload,to:inbox)
        let answer: String
        do {
            try ensureActive()
            answer=try await ssh.run("cd \"$HOME\" && /usr/bin/python3 -I .yundu4/\(name).py \(id)")
        } catch {
            // Never replay a mutation or reopen a retired host to clean up an inbox.
            if !closed && !Task.isCancelled {
                _ = try? await ssh.run("cd \"$HOME\" && rm -f \(inbox)")
            }
            if !closed && !Task.isCancelled {
                if name=="agent", let op=request["op"] as? String, ["start","steer","resume","approve","stop","grant_confirm","grant_revoke"].contains(op) {
                    throw Notice("未收到操作回执。服务器可能已执行，请先刷新授权和会话状态，避免重复提交。")
                }
                if name=="deploy", let op=request["action"] as? String, !["health","status","console"].contains(op) {
                    throw Notice("未收到操作回执。请先刷新部署进度，避免重复提交。")
                }
            }
            throw error
        }
        try ensureActive()
        let bytes=answer.utf8
        let end=bytes.lastIndex(where: { $0 != 10 && $0 != 13 })
        guard let end else { throw Notice("未收到服务器回复，请刷新后核实任务状态。") }
        let start=bytes[..<end].lastIndex(of:10).map { bytes.index(after:$0) } ?? bytes.startIndex
        let data=Data(bytes[start...end])
        guard let flag=try? JSONDecoder().decode(Envelope.self,from:data) else {
            throw Notice("服务器未返回有效结果，请刷新后核实任务状态。")
        }
        guard flag.ok else { throw Notice(flag.error ?? "服务器未能完成操作。") }
        return data
    }
    func agentBytes(_ q: [String:Any]) async throws -> Data {
        #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
        if GrantFixture.enabled && server == GrantFixture.host {
            return try await GrantFixture.shared.answer(q)
        }
        #endif
        return try await rpc("agent",q)
    }
    func agent(_ q: [String:Any]) async throws -> [String:Any] {
        let data=try await agentBytes(q)
        return (try JSONSerialization.jsonObject(with:data) as? [String:Any]) ?? [:]
    }
    func putBlob(_ data: Data) async throws -> String {
        let id=UUID().uuidString
        try await ssh.upload(data,to:".yundu4/inbox/"+id+".bin")
        return id
    }
    func deploy(_ action: String, extra: [String:Any] = [:], package: VerifiedSite? = nil,
                progress: (@Sendable (Int) async -> Void)? = nil) async throws -> Response {
        var data=extra
        data["action"]=action
        if action != "status" {
            data["site"]=server.site
            data["origin"]=server.base
            if !sudo.isEmpty && server.user != "root" { data["sudoPassword"]=sudo }
        }
        data.removeValue(forKey:"sha256")
        data.removeValue(forKey:"packageId")
        if action=="upgrade" || action=="install" {
            guard let package else { throw Notice("请先选择并核对站点部署包。") }
            try ensureActive()
            let id = UUID().uuidString
            try await ssh.upload(package.archive.bytes, to:".yundu4/inbox/"+id+".bin", progress:progress)
            try ensureActive()
            data["packageId"] = id
            data["sha256"] = package.archive.digest
        } else if package != nil { throw Notice("此操作不使用站点部署包。") }
        let bytes=try await rpc("deploy",data)
        return try JSONDecoder().decode(Response.self,from:bytes)
    }
}
struct WebTarget: Identifiable {
    let id=UUID()
    let server: Server
    let tab:Int
}
@MainActor final class Hub: ObservableObject {
    @Published var servers: [Server] = []
    @Published var selected: UUID?
    @Published var showEditor=false
    @Published var showDeploy=false
    @Published var showList=false
    @Published var editor: Server?
    @Published var web: WebTarget?
    @Published var issue: String?
    @Published var health: SystemReading?
    @Published var job: InstallJob?
    @Published var tab=0
    @Published var channel: Channel?
    @Published var ready=false
    @Published var busy=false
    @Published private(set) var uploadPercent: Int?
    @Published var locked=false
    @Published var lockOn=UserDefaults.standard.bool(forKey:"lock") {
        didSet { UserDefaults.standard.set(lockOn,forKey:"lock") }
    }
    private var generation=UUID()
    private var polling: UUID?
    let grantIdentity = GrantIdentity()
    private var unlockContext: LAContext?
    private var suspended=false
    private var forceNext=false
    private var tick=Date.distantPast
    private var unlocking=false
    var active: Server? { servers.first(where:{$0.id==selected}) }
    init() {
        if let bytes=UserDefaults.standard.data(forKey:"nodes"),let saved=try? JSONDecoder().decode([Server].self,from:bytes) {
            servers=saved
            selected=UUID(uuidString:UserDefaults.standard.string(forKey:"node") ?? "") ?? saved.first?.id
            if active==nil { selected=saved.first?.id }
        }
        locked=lockOn && !servers.isEmpty
    }
    func unlock() async {
        guard DeviceIdentity.hasUsage, locked, !unlocking, !suspended else { return }
        unlocking=true
        let context=LAContext()
        unlockContext=context
        defer {
            if unlockContext === context { unlockContext=nil; unlocking=false }
        }
        let valid = await DeviceIdentity.evaluate(context, reason: "访问云渡服务器", policy: .deviceOwnerAuthentication)
        if valid && !suspended && unlockContext === context { locked=false }
    }
    func enterBackground() {
        suspended=true
        if web != nil { web=nil; tab=0 }
        grantIdentity.cancel()
        unlockContext?.invalidate()
        unlockContext=nil; unlocking=false
        polling=nil
        if lockOn && active != nil {
            locked=true
            showList=false;showEditor=false;showDeploy=false;web=nil
        }
    }
    func enterForeground() {
        if suspended { tick = .distantPast }
        suspended=false
    }
    func persist() {
        UserDefaults.standard.set(try? JSONEncoder().encode(servers),forKey:"nodes")
        UserDefaults.standard.set(selected?.uuidString,forKey:"node")
    }
    func pick(_ s: Server?) {
        guard !locked && !suspended else { return }
        let previous=channel
        generation=UUID();polling=nil;forceNext=false
        selected=s?.id; channel=nil; health=nil; job=nil; ready=false; busy=false; uploadPercent=nil; issue=nil
        tab=0; web=nil; tick = .distantPast; persist()
        Task { await previous?.close() }
    }
    func erase(_ s: Server) async {
        guard !locked && !suspended else { return }
        servers.removeAll(where:{$0.id==s.id})
        if selected==s.id { pick(servers.first) }
        persist()
        UserDefaults.standard.removeObject(forKey:"yundu.codex.selection." + s.id.uuidString)
        await Vault.shared.removeGrant(s.id)
        await Vault.shared.remove(s.id)
        await WebConsole.clear(id:s.id)
    }
    func save(_ s: Server, entry:VaultEntry, link:Channel) async throws {
        guard !locked && !suspended else { throw CancellationError() }
        let revision=generation
        try await Vault.shared.save(s.id,entry)
        guard !locked && !suspended && revision==generation else { throw CancellationError() }
        if let i=servers.firstIndex(where:{$0.id==s.id}) { servers[i]=s }
        else { servers.append(s) }
        pick(s)
        channel=link; ready=true; showEditor=false
    }
    func edit(_ s: Server? = nil) {
        guard !locked && !suspended else { return }
        editor=s; showList=false
        showEditor=true
    }
    func open(_ n:Int) {
        guard !locked && !suspended else { return }
        guard let s=active else { edit();return }
        tab = n == 8 || n == 10 ? 3 : 1
        web=WebTarget(server:s,tab:n)
    }
    func refresh(full:Bool = true, force:Bool = false) async {
        guard !suspended, !locked, !busy, let s=active else { return }
        guard polling==nil else { if force { forceNext=true }; return }
        if !force && !forceNext && Date().timeIntervalSince(tick)<(job?.busy==true ? 2 : 16) { return }
        forceNext=false
        let token=UUID()
        polling=token
        defer {
            if polling == token {
                polling=nil
                if !Task.isCancelled && !forceNext { tick=Date() }
            }
        }
        do {
            let link:Channel
            if let previous=channel { link=previous }
            else {
                let entry=try await Vault.shared.read(s.id)
                guard !Task.isCancelled, polling==token, !locked, !suspended else { return }
                link=Channel(s,entry:entry)
                channel=link
            }
            if !ready {
                try await link.prepare()
                guard !Task.isCancelled, polling==token else { return }
                ready=true
            }
            let result=try await link.deploy(full ? "health" : "status")
            guard polling==token, !busy, !Task.isCancelled else { return }
            let finished=job?.busy==true && result.job?.busy != true
            if job?.id != result.job?.id || job?.state != result.job?.state || job?.progress != result.job?.progress || job?.logs != result.job?.logs {
                job=result.job
            }
            if let reading=result.health { health=reading }
            if issue != nil { issue=nil }
            if finished && !full {
                let final=try await link.deploy("health")
                if polling==token && !Task.isCancelled { health=final.health }
            }
        } catch is CancellationError { return }
        catch { if polling == token && !Task.isCancelled { issue=error.localizedDescription } }
    }
    private func progress(_ percent: Int, for link: Channel) {
        if channel === link && busy { uploadPercent = percent }
    }
    func run(_ action:String,extra:[String:Any],target:Server,package:VerifiedSite?) async {
        guard !locked, !suspended, !busy, job?.busy != true, let link=channel, ready else { return }
        guard active == target, link.server == target else { issue="服务器已切换，请重新确认。"; return }
        polling=nil; busy=true; issue=nil
        uploadPercent = package == nil ? nil : 0
        defer { if channel === link { busy=false; uploadPercent=nil } }
        do {
            let r=try await link.deploy(action,extra:extra,package:package) { [weak self] value in
                await self?.progress(value, for:link)
            }
            guard channel === link else { return }
            forceNext=true; job=r.job; tick = .distantPast
        } catch {
            if channel === link {
                forceNext=true
                tick = .distantPast
                issue=error.localizedDescription
            }
        }
    }
}
