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
enum Vault {
    static func query(_ id: UUID) -> [String:Any] {
        [kSecClass as String:kSecClassGenericPassword, kSecAttrService as String:(Bundle.main.bundleIdentifier ?? "YunDu") + ".servers",kSecAttrAccount as String:id.uuidString]
    }
    static func save(_ id: UUID, _ item: VaultEntry) throws {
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
    static func read(_ id: UUID) throws -> VaultEntry {
        var q=query(id)
        q[kSecReturnData as String]=true
        var obj: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary,&obj)==errSecSuccess, let b=obj as? Data
        else { throw Notice("未读到登录凭据，请解锁手机或重新编辑服务器。") }
        return try JSONDecoder().decode(VaultEntry.self,from:b)
    }
    static func remove(_ id: UUID) { SecItemDelete(query(id) as CFDictionary) }
}
struct SystemReading: Decodable {
    struct Service: Decodable { let name, state: String }
    let site, origin, codex: String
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
    func close() async { await ssh.close() }
    func asset(_ file:String) throws -> Data {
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
    private func rpc(_ name: String,_ request:[String:Any]) async throws -> Data {
        let id=UUID().uuidString
        let inbox=".yundu4/inbox/"+id+".json"
        try await ssh.upload(JSONSerialization.data(withJSONObject:request),to:inbox)
        let answer: String
        do {
            answer=try await ssh.run("cd \"$HOME\" && /usr/bin/python3 -I .yundu4/\(name).py \(id)")
        } catch {
            _ = try? await ssh.run("cd \"$HOME\" && rm -f \(inbox)")
            throw error
        }
        guard let line=answer.split(separator:"\n").last, let data=String(line).data(using:.utf8),
              let dict=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any] else { throw Notice("服务器未返回有效结果，请刷新后核实任务状态。") }
        guard dict["ok"] as? Bool == true else { throw Notice(dict["error"] as? String ?? "服务器未能完成操作。") }
        return data
    }
    func agent(_ q: [String:Any]) async throws -> [String:Any] {
        let data=try await rpc("agent",q)
        return (try JSONSerialization.jsonObject(with:data) as? [String:Any]) ?? [:]
    }
    func putBlob(_ data: Data) async throws -> String {
        let id=UUID().uuidString
        try await ssh.upload(data,to:".yundu4/inbox/"+id+".bin")
        return id
    }
    func deploy(_ action: String, extra: [String:Any] = [:]) async throws -> Response {
        var data=extra
        data["action"]=action
        if action != "status" {
            data["site"]=server.site
            data["origin"]=server.base
            if !sudo.isEmpty && server.user != "root" { data["sudoPassword"]=sudo }
        }
        if action=="upgrade" || action=="install" {
            data["sha256"]=try await sync("site.tar.gz",to:"site.tar.gz")
        }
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
    @Published var locked=false
    @Published var lockOn=UserDefaults.standard.bool(forKey:"lock") {
        didSet { UserDefaults.standard.set(lockOn,forKey:"lock") }
    }
    private var working=false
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
        guard !unlocking else { return }
        unlocking=true
        defer { unlocking=false }
        if (try? await LAContext().evaluatePolicy(.deviceOwnerAuthentication,localizedReason:"访问云渡服务器")) == true { locked=false }
    }
    func persist() {
        UserDefaults.standard.set(try? JSONEncoder().encode(servers),forKey:"nodes")
        UserDefaults.standard.set(selected?.uuidString,forKey:"node")
    }
    func pick(_ s: Server?) {
        let previous=channel
        selected=s?.id; channel=nil; health=nil; job=nil; ready=false; busy=false; issue=nil
        tab=0; web=nil; tick = .distantPast; persist()
        Task { await previous?.close() }
    }
    func erase(_ s: Server) async {
        servers.removeAll(where:{$0.id==s.id})
        if selected==s.id { pick(servers.first) }
        Vault.remove(s.id); persist()
        await WebConsole.clear(id:s.id)
    }
    func save(_ s: Server, entry:VaultEntry, link:Channel) throws {
        try Vault.save(s.id,entry)
        if let i=servers.firstIndex(where:{$0.id==s.id}) { servers[i]=s }
        else { servers.append(s) }
        pick(s)
        channel=link; ready=true; showEditor=false
    }
    func edit(_ s: Server? = nil) {
        editor=s; showList=false
        showEditor=true
    }
    func open(_ n:Int) {
        guard let s=active else { edit();return }
        web=WebTarget(server:s,tab:n)
    }
    func refresh(full:Bool = true, force:Bool = false) async {
        guard !locked, !busy, !working, let s=active else { return }
        if !force && Date().timeIntervalSince(tick)<(job?.busy==true ? 2 : 16) { return }
        let link: Channel
        do {
            if let previous=channel { link=previous }
            else { link=Channel(s,entry:try Vault.read(s.id)); channel=link }
        } catch { issue=error.localizedDescription;tick=Date();return }
        working=true
        defer { working=false; if channel === link { tick=Date() } }
        do {
            if !ready {
                try await link.prepare()
                guard channel === link else { return }
                ready=true
            }
            let result=try await link.deploy(full ? "health" : "status")
            guard channel === link, !busy else { return }
            let finished=job?.busy==true && result.job?.busy==false
            job=result.job
            if let reading=result.health { health=reading }
            issue=nil
            if finished && !full {
                let final=try await link.deploy("health")
                if channel === link { health=final.health }
            }
        } catch is CancellationError { return }
        catch { if channel === link && !Task.isCancelled { issue=error.localizedDescription } }
    }
    func run(_ action:String,extra:[String:Any]) async {
        guard !busy, job?.busy != true, let link=channel, ready else { return }
        busy=true; issue=nil
        defer { if channel === link { busy=false } }
        do {
            let r=try await link.deploy(action,extra:extra)
            guard channel === link else { return }
            job=r.job; tick = .distantPast
        } catch { if channel === link { issue=error.localizedDescription } }
    }
}
