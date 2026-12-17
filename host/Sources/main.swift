import AppKit
import CoreGraphics
import ApplicationServices

func localIPv4Addresses() -> [String] {
    var results: [String] = []
    var ifaddr: UnsafeMutablePointer<ifaddrs>? = nil
    if getifaddrs(&ifaddr) == 0 {
        var ptr = ifaddr
        while let p = ptr {
            defer { ptr = p.pointee.ifa_next }
            let flags = Int32(p.pointee.ifa_flags)
            if (flags & IFF_UP) == 0 || (flags & IFF_LOOPBACK) != 0 { continue }
            guard let addr = p.pointee.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET) else { continue }
            let name = String(cString: p.pointee.ifa_name)
            if !name.hasPrefix("en") && !name.hasPrefix("bridge") { continue }
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            if getnameinfo(addr, socklen_t(addr.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 {
                let ip = String(cString: host)
                if !ip.hasPrefix("169.254.") && !ip.hasPrefix("127.") {
                    results.append(ip)
                }
            }
        }
        freeifaddrs(ifaddr)
    }
    return results
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    var statusItem: NSStatusItem!
    var server: HostServer!
    var shareWC: ShareWindowController?
    let portBase: UInt16 = UInt16(ProcessInfo.processInfo.environment["MCR_PORT"] ?? "") ?? 47800

    func applicationDidFinishLaunching(_ notification: Notification) {
        signal(SIGPIPE, SIG_IGN)

        let sink = VideoSink()
        let audioSink = AudioSink()
        let capture = CaptureEngine(sink: sink, audioSink: audioSink)
        let clipboard = ClipboardManager()
        let micPlayer = MicPlayer()
        let deviceStore = DeviceStore()
        server = HostServer(sink: sink, audioSink: audioSink, capture: capture, clipboard: clipboard, micPlayer: micPlayer, deviceStore: deviceStore, portBase: portBase)

        let env = ProcessInfo.processInfo.environment
        let noPrompt = env["MCR_NO_PROMPT"] == "1"
        if env["MCR_AUTO_APPROVE"] == "1" {
            server.setAutoApprove(true)
        }
        // Permission prompts (system shows each prompt only once)
        if !noPrompt {
            let axOpts = ["AXTrustedCheckOptionPrompt": true] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(axOpts)
            if !CGPreflightScreenCaptureAccess() {
                _ = CGRequestScreenCaptureAccess()
            }
        }

        if !server.start() {
            let alert = NSAlert()
            alert.messageText = "无法启动 guang's 远程被控端"
            alert.informativeText = "端口 \(portBase)-\(portBase + 3)（以及发现端口 \(portBase + 99)）被占用，或没有网络权限。请确认没有另一个被控端正在运行。"
            alert.runModal()
            NSApp.terminate(nil)
            return
        }

        dlog("host started: screenRecording=\(CGPreflightScreenCaptureAccess()) accessibility=\(AXIsProcessTrusted()) autoApprove=\(server.autoApprove) hostId=\(deviceStore.hostId)")
        setupMenu()
        server.onStateChange = { [weak self] in
            self?.rebuildMenu()
            self?.shareWC?.refreshStatus()
        }
        rebuildMenu()
        installTestShareHookIfNeeded()
    }

    /// 仅测试用：MCR_TEST_SHARE_HOOK=/path/file 时轮询该文件，把其中的 JSON 指令交给互传接口执行
    /// （测试脚本据此在不依赖 UI 自动化的情况下触发 Mac → Windows 的发送）
    private func installTestShareHookIfNeeded() {
        guard let hook = ProcessInfo.processInfo.environment["MCR_TEST_SHARE_HOOK"], !hook.isEmpty else { return }
        let timer = Timer(timeInterval: 0.15, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            let url = URL(fileURLWithPath: hook)
            guard let data = try? Data(contentsOf: url) else { return }
            try? FileManager.default.removeItem(at: url)
            guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                  let op = obj["op"] as? String else { return }
            var result: [String: Any] = ["op": op, "ok": true]
            switch op {
            case "text":
                if let err = self.server.sendShareText(obj["text"] as? String ?? "") {
                    result["ok"] = false
                    result["msg"] = err
                }
            case "files":
                let paths = obj["paths"] as? [String] ?? []
                if let err = self.server.sendShareFiles(paths.map { URL(fileURLWithPath: $0) }) {
                    result["ok"] = false
                    result["msg"] = err
                }
            case "open_share":
                self.openShareWindow(NSMenuItem())
            case "snapshot_share":
                if let p = obj["path"] as? String { self.shareWC?.snapshot(to: p) }
            default:
                result["ok"] = false
                result["msg"] = "unknown op"
            }
            if let out = try? JSONSerialization.data(withJSONObject: result),
               let s = String(data: out, encoding: .utf8) {
                try? s.write(toFile: hook + ".result", atomically: true, encoding: .utf8)
            }
        }
        RunLoop.main.add(timer, forMode: .common)
    }

    func applicationWillTerminate(_ notification: Notification) {
        server?.stop()
    }

    func setupMenu() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let btn = statusItem.button {
            var icon: NSImage? = nil
            if let p = Bundle.main.path(forResource: "tray_mac", ofType: "png"), let img = NSImage(contentsOfFile: p) {
                img.isTemplate = true
                img.size = NSSize(width: 18, height: 18)
                icon = img
            }
            if icon == nil {
                icon = NSImage(systemSymbolName: "display", accessibilityDescription: "guang's 远程")
                icon?.isTemplate = true
            }
            btn.image = icon
            btn.title = " guang's 远程"
            btn.font = NSFont.systemFont(ofSize: 12, weight: .medium)
        }
        let menu = NSMenu()
        menu.delegate = self
        statusItem.menu = menu
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        rebuildMenu()
    }

    private func addInfo(_ menu: NSMenu, _ title: String) {
        let it = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        it.isEnabled = false
        menu.addItem(it)
    }

    func rebuildMenu() {
        guard let menu = statusItem.menu else { return }
        menu.removeAllItems()

        let info = server.currentSessionInfo()
        if let info = info {
            addInfo(menu, "● 被控中：\(info.name)（\(info.ip)）")
            let disc = NSMenuItem(title: "断开当前连接", action: #selector(disconnectCurrent(_:)), keyEquivalent: "")
            disc.target = self
            menu.addItem(disc)
        } else {
            addInfo(menu, "等待 Windows 端连接…")
        }

        let ips = localIPv4Addresses()
        let primary = ips.first ?? "127.0.0.1"
        let addrTitle = ips.isEmpty ? "未发现局域网 IP（点击复制 127.0.0.1）" : "本机地址：\(primary):\(portBase)（点击复制）"
        let addrItem = NSMenuItem(title: addrTitle, action: #selector(copyAddress(_:)), keyEquivalent: "")
        addrItem.target = self
        addrItem.representedObject = "\(primary):\(portBase)"
        menu.addItem(addrItem)
        for ip in ips.dropFirst() {
            let it = NSMenuItem(title: "其他地址：\(ip):\(portBase)（点击复制）", action: #selector(copyAddress(_:)), keyEquivalent: "")
            it.target = self
            it.representedObject = "\(ip):\(portBase)"
            menu.addItem(it)
        }

        let shareItem = NSMenuItem(title: "打开互传窗口（文件 / 文字）…", action: #selector(openShareWindow(_:)), keyEquivalent: "")
        shareItem.target = self
        menu.addItem(shareItem)

        menu.addItem(.separator())

        let approveItem = NSMenuItem(title: "每次连接需确认（新设备输入 6 位配对码）", action: #selector(toggleApprove(_:)), keyEquivalent: "")
        approveItem.target = self
        approveItem.state = server.autoApprove ? .off : .on
        menu.addItem(approveItem)

        let n = server.pairedDeviceCount()
        addInfo(menu, "已配对设备：\(n) 台（已配对设备再次连接免配对码）")
        let clearItem = NSMenuItem(title: "清除所有已配对设备…", action: #selector(clearPaired(_:)), keyEquivalent: "")
        clearItem.target = self
        clearItem.isEnabled = n > 0
        menu.addItem(clearItem)

        menu.addItem(.separator())

        let clipItem = NSMenuItem(title: "同步剪贴板（文字 / 图片 / 文件）", action: #selector(toggleClipboard(_:)), keyEquivalent: "")
        clipItem.target = self
        clipItem.state = server.clipboard.enabled ? .on : .off
        menu.addItem(clipItem)

        let hasBH = server.hasBlackHole()
        let micTitle = hasBH
            ? "Windows 麦克风播放到：\(server.micUseBlackHole ? "BlackHole 虚拟声卡" : "系统默认输出")"
            : "Windows 麦克风播放到：系统默认输出（未安装 BlackHole）"
        let micItem = NSMenuItem(title: micTitle, action: #selector(toggleMicRouting(_:)), keyEquivalent: "")
        micItem.target = self
        micItem.isEnabled = hasBH
        micItem.state = server.micUseBlackHole ? .on : .off
        menu.addItem(micItem)

        menu.addItem(.separator())

        let axOk = AXIsProcessTrusted()
        let axItem = NSMenuItem(title: axOk ? "辅助功能权限：已授权 ✓" : "辅助功能权限：未授权（点击开启）", action: #selector(openAccessibility(_:)), keyEquivalent: "")
        axItem.target = self
        menu.addItem(axItem)

        let scOk = CGPreflightScreenCaptureAccess()
        let scItem = NSMenuItem(title: scOk ? "屏幕录制权限：已授权 ✓" : "屏幕录制权限：未授权（点击开启）", action: #selector(openScreenRecording(_:)), keyEquivalent: "")
        scItem.target = self
        menu.addItem(scItem)

        menu.addItem(.separator())

        let refreshItem = NSMenuItem(title: "刷新显示器列表", action: #selector(refreshDisplays(_:)), keyEquivalent: "")
        refreshItem.target = self
        menu.addItem(refreshItem)

        let quitItem = NSMenuItem(title: "退出 guang's 远程", action: #selector(quitApp(_:)), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        if let btn = statusItem.button {
            btn.title = info != nil ? " ● guang's 远程" : " guang's 远程"
        }
    }

    @objc func copyAddress(_ sender: NSMenuItem) {
        guard let s = sender.representedObject as? String else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(s, forType: .string)
        server.clipboard.resetBaseline()
    }

    @objc func openShareWindow(_ sender: NSMenuItem) {
        if shareWC == nil {
            let wc = ShareWindowController(server: server)
            shareWC = wc
            server.shareStore.onChange = { [weak wc] in wc?.reload() }
        }
        shareWC?.show()
    }

    @objc func disconnectCurrent(_ sender: NSMenuItem) {
        server.disconnectCurrent()
        rebuildMenu()
    }

    @objc func toggleApprove(_ sender: NSMenuItem) {
        server.setAutoApprove(!server.autoApprove)
        rebuildMenu()
    }

    @objc func clearPaired(_ sender: NSMenuItem) {
        let alert = NSAlert()
        alert.messageText = "清除所有已配对设备？"
        alert.informativeText = "清除后，Windows 电脑再次连接时需要重新输入 6 位配对码。"
        alert.addButton(withTitle: "清除")
        alert.addButton(withTitle: "取消")
        alert.alertStyle = .warning
        NSApp.activate(ignoringOtherApps: true)
        if alert.runModal() == .alertFirstButtonReturn {
            server.forgetAllPairedDevices()
        }
        rebuildMenu()
    }

    @objc func toggleClipboard(_ sender: NSMenuItem) {
        server.clipboard.enabled = !server.clipboard.enabled
        rebuildMenu()
    }

    @objc func toggleMicRouting(_ sender: NSMenuItem) {
        server.setMicUseBlackHole(!server.micUseBlackHole)
        rebuildMenu()
    }

    @objc func openAccessibility(_ sender: NSMenuItem) {
        let opts = ["AXTrustedCheckOptionPrompt": true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(opts)
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
            NSWorkspace.shared.open(url)
        }
        rebuildMenu()
    }

    @objc func openScreenRecording(_ sender: NSMenuItem) {
        if !CGPreflightScreenCaptureAccess() {
            _ = CGRequestScreenCaptureAccess()
        }
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") {
            NSWorkspace.shared.open(url)
        }
        rebuildMenu()
    }

    @objc func refreshDisplays(_ sender: NSMenuItem) {
        server.refreshDisplays {}
    }

    @objc func quitApp(_ sender: NSMenuItem) {
        NSApp.terminate(nil)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
