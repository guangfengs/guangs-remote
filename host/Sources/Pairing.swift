import Foundation
import AppKit

// MARK: - 已配对设备存储（~ /Library/Application Support/MCodeRemote/trusted_devices.json）

final class DeviceStore {
    let hostId: String
    let hostName: String
    private let fileURL: URL
    private let lock = NSLock()
    private var devices: [String: [String: String]] = [:]

    init() {
        let fm = FileManager.default
        let dir: URL
        if let env = ProcessInfo.processInfo.environment["MCR_DATA_DIR"], !env.isEmpty {
            dir = URL(fileURLWithPath: env, isDirectory: true)
        } else {
            let base = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first ?? URL(fileURLWithPath: NSTemporaryDirectory())
            dir = base.appendingPathComponent("MCodeRemote", isDirectory: true)
        }
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        fileURL = dir.appendingPathComponent("trusted_devices.json")
        var loadedHostId: String? = nil
        if let data = try? Data(contentsOf: fileURL),
           let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
            loadedHostId = obj["hostId"] as? String
            if let devs = obj["devices"] as? [String: [String: String]] {
                devices = devs
            }
        }
        hostId = loadedHostId ?? hexEncode(randomBytes(16))
        var cn = Host.current().localizedName ?? ProcessInfo.processInfo.hostName
        if cn.isEmpty { cn = "Mac" }
        hostName = cn
        if loadedHostId == nil { saveLocked() }
    }

    private func saveLocked() {
        let obj: [String: Any] = ["hostId": hostId, "devices": devices]
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys]) else { return }
        do {
            try data.write(to: fileURL, options: [.atomic])
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: fileURL.path)
        } catch {
            dlog("trusted devices save failed: \(error.localizedDescription)")
        }
    }

    func count() -> Int {
        lock.lock()
        defer { lock.unlock() }
        return devices.count
    }

    func secret(for clientId: String) -> Data? {
        lock.lock()
        defer { lock.unlock() }
        guard let s = devices[clientId]?["secret"] else { return nil }
        return hexDecode(s)
    }

    func remember(clientId: String, name: String, secret: Data) {
        lock.lock()
        defer { lock.unlock() }
        devices[clientId] = ["name": name, "secret": hexEncode(secret), "added": String(Int(Date().timeIntervalSince1970))]
        saveLocked()
    }

    func touch(clientId: String, name: String) {
        lock.lock()
        defer { lock.unlock() }
        if var d = devices[clientId] {
            d["name"] = name
            d["lastSeen"] = String(Int(Date().timeIntervalSince1970))
            devices[clientId] = d
            saveLocked()
        }
    }

    func forgetAll() {
        lock.lock()
        defer { lock.unlock() }
        devices = [:]
        saveLocked()
    }
}

// MARK: - 6 位配对码提示面板（主线程显示，控制线程轮询状态）

final class PairingPrompt {
    let code: String
    let clientName: String
    let ip: String
    let deadline: Date
    private let lock = NSLock()
    private var attemptsLeft = 3
    private var cancelled = false
    private var panel: NSPanel?
    private var codeLabel: NSTextField?

    init(code: String, clientName: String, ip: String, timeout: TimeInterval = 120) {
        self.code = code
        self.clientName = clientName
        self.ip = ip
        self.deadline = Date().addingTimeInterval(timeout)
    }

    func show() {
        DispatchQueue.main.async { [self] in
            NSApp.activate(ignoringOtherApps: true)
            let p = NSPanel(
                contentRect: NSRect(x: 0, y: 0, width: 460, height: 270),
                styleMask: [.titled, .closable, .nonactivatingPanel, .utilityWindow],
                backing: .buffered,
                defer: false
            )
            p.title = "guang's 远程 · 配对确认"
            p.level = .floating
            p.isFloatingPanel = true
            p.hidesOnDeactivate = false
            p.isReleasedWhenClosed = false
            p.center()

            let v = NSView(frame: NSRect(x: 0, y: 0, width: 460, height: 270))
            let l1 = NSTextField(labelWithString: "来自 \(ip) 的设备“\(clientName)”请求连接")
            l1.frame = NSRect(x: 24, y: 214, width: 412, height: 22)
            l1.font = NSFont.systemFont(ofSize: 14, weight: .semibold)
            let l2 = NSTextField(labelWithString: "请在 Windows 客户端输入下面的 6 位配对码（2 分钟内有效）：")
            l2.frame = NSRect(x: 24, y: 188, width: 412, height: 20)
            l2.font = NSFont.systemFont(ofSize: 12)
            l2.textColor = .secondaryLabelColor
            let lc = NSTextField(labelWithString: code)
            lc.frame = NSRect(x: 24, y: 96, width: 412, height: 76)
            lc.font = NSFont.monospacedDigitSystemFont(ofSize: 54, weight: .bold)
            lc.alignment = .center
            lc.isSelectable = true
            let tip = NSTextField(labelWithString: "这是你本人正在发起的连接才输入；否则请点「拒绝连接」")
            tip.frame = NSRect(x: 24, y: 66, width: 412, height: 18)
            tip.font = NSFont.systemFont(ofSize: 11)
            tip.textColor = .secondaryLabelColor
            tip.alignment = .center
            let btn = NSButton(title: "拒绝连接", target: self, action: #selector(rejectTapped))
            btn.frame = NSRect(x: 170, y: 20, width: 120, height: 32)
            btn.bezelStyle = .rounded
            v.addSubview(l1)
            v.addSubview(l2)
            v.addSubview(lc)
            v.addSubview(tip)
            v.addSubview(btn)
            p.contentView = v
            self.panel = p
            self.codeLabel = lc
            p.makeKeyAndOrderFront(nil)
        }
    }

    func close() {
        DispatchQueue.main.async { [self] in
            panel?.orderOut(nil)
            panel?.close()
            panel = nil
            codeLabel = nil
        }
    }

    /// 记录一次输错，返回剩余次数
    func wrongAttempt() -> Int {
        lock.lock()
        defer { lock.unlock() }
        attemptsLeft -= 1
        NSSound.beep()
        return attemptsLeft
    }

    func isCancelled() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return cancelled
    }

    func isExpired() -> Bool {
        Date() > deadline
    }

    @objc func rejectTapped() {
        lock.lock()
        cancelled = true
        lock.unlock()
    }
}
