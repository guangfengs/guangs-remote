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

// MARK: - SAS 数字比对确认面板（主线程显示，控制线程轮询状态）
// 双方各自根据握手会话密钥算出 6 位数字；只有两端都点了确认才完成配对。

final class PairingPrompt: NSObject, NSWindowDelegate {
    let sas: String
    let clientName: String
    let ip: String
    let deadline: Date
    private let lock = NSLock()
    private var cancelled = false
    private var allowed = false
    private var panel: NSPanel?

    init(sas: String, clientName: String, ip: String, timeout: TimeInterval = 120) {
        self.sas = sas
        self.clientName = clientName
        self.ip = ip
        self.deadline = Date().addingTimeInterval(timeout)
        super.init()
    }

    func show() {
        DispatchQueue.main.async { [self] in
            NSApp.activate(ignoringOtherApps: true)
            let p = NSPanel(
                contentRect: NSRect(x: 0, y: 0, width: 460, height: 300),
                styleMask: [.titled, .closable, .nonactivatingPanel, .utilityWindow],
                backing: .buffered,
                defer: false
            )
            p.title = "guang's 远程 · 配对确认"
            p.level = .floating
            p.isFloatingPanel = true
            p.hidesOnDeactivate = false
            p.isReleasedWhenClosed = false
            p.delegate = self
            p.center()

            let v = NSView(frame: NSRect(x: 0, y: 0, width: 460, height: 300))
            let l1 = NSTextField(labelWithString: "来自 \(ip) 的设备“\(clientName)”请求连接")
            l1.frame = NSRect(x: 24, y: 250, width: 412, height: 22)
            l1.font = NSFont.systemFont(ofSize: 14, weight: .semibold)
            let l2 = NSTextField(labelWithString: "请核对 Windows 客户端显示的 6 位数字与下方一致；不一致或不是你本人发起的连接，请点「拒绝连接」")
            l2.frame = NSRect(x: 24, y: 200, width: 412, height: 44)
            l2.font = NSFont.systemFont(ofSize: 12)
            l2.textColor = .secondaryLabelColor
            l2.maximumNumberOfLines = 2
            l2.lineBreakMode = .byWordWrapping
            let ls = NSTextField(labelWithString: sas)
            ls.frame = NSRect(x: 24, y: 108, width: 412, height: 84)
            ls.font = NSFont.monospacedDigitSystemFont(ofSize: 56, weight: .bold)
            ls.alignment = .center
            ls.isSelectable = true
            let tip = NSTextField(labelWithString: "这串数字由本次加密握手派生，不在网络上传输；两端一致才说明连接未被中间人篡改")
            tip.frame = NSRect(x: 24, y: 70, width: 412, height: 32)
            tip.font = NSFont.systemFont(ofSize: 11)
            tip.textColor = .secondaryLabelColor
            tip.alignment = .center
            tip.maximumNumberOfLines = 2
            tip.lineBreakMode = .byWordWrapping
            let reject = NSButton(title: "拒绝连接", target: self, action: #selector(rejectTapped))
            reject.frame = NSRect(x: 106, y: 22, width: 120, height: 32)
            reject.bezelStyle = .rounded
            reject.keyEquivalent = "\u{1b}"
            // 不把「允许连接」设为回车默认按钮，避免误按回车直接放行
            let allow = NSButton(title: "允许连接", target: self, action: #selector(allowTapped))
            allow.frame = NSRect(x: 234, y: 22, width: 120, height: 32)
            allow.bezelStyle = .rounded
            v.addSubview(l1)
            v.addSubview(l2)
            v.addSubview(ls)
            v.addSubview(tip)
            v.addSubview(reject)
            v.addSubview(allow)
            p.contentView = v
            self.panel = p
            p.makeKeyAndOrderFront(nil)
        }
    }

    func close() {
        DispatchQueue.main.async { [self] in
            panel?.orderOut(nil)
            panel?.close()
            panel = nil
        }
    }

    func isCancelled() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return cancelled
    }

    func isAllowed() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return allowed
    }

    func isExpired() -> Bool {
        Date() > deadline
    }

    @objc func allowTapped() {
        lock.lock()
        allowed = true
        lock.unlock()
    }

    @objc func rejectTapped() {
        lock.lock()
        cancelled = true
        lock.unlock()
    }

    // 点窗口关闭按钮等同于拒绝，避免连接一直等到超时
    func windowWillClose(_ notification: Notification) {
        lock.lock()
        cancelled = true
        lock.unlock()
    }
}
