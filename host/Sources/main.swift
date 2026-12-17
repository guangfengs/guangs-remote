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
    var mainWC: MainWindowController?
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
        let forceMain = !(env["MCR_TEST_MAIN_SNAPSHOT"] ?? "").isEmpty
        if noPrompt && !forceMain {
            // 测试/无界面模式：不显示主窗口，保持纯菜单栏运行
            NSApp.setActivationPolicy(.accessory)
        } else {
            showMainWindow()
        }
        installTestMainWindowHookIfNeeded()
    }

    // MARK: - 主窗口

    func showMainWindow() {
        if mainWC == nil {
            let wc = MainWindowController(server: server, portBase: portBase)
            wc.delegate = self
            mainWC = wc
        }
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        mainWC?.show()
    }

    func mainWindowDidClose() {
        // 关闭主窗口后隐藏 Dock 图标，只保留菜单栏图标继续运行
        NSApp.setActivationPolicy(.accessory)
        dlog("main window closed: activationPolicy=accessory (raw=\(NSApp.activationPolicy().rawValue))")
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag { showMainWindow() }
        return true
    }

    /// 仅测试用：MCR_TEST_MAIN_SNAPSHOT=/path.png 时显示主窗口并渲染截图；
    /// 配 MCR_TEST_MAIN_AUTOSEQ=1 时自动执行「关窗口 → 重新打开」以验证 Dock 图标切换。
    private func installTestMainWindowHookIfNeeded() {
        let env = ProcessInfo.processInfo.environment
        guard let snap = env["MCR_TEST_MAIN_SNAPSHOT"], !snap.isEmpty else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
            self?.mainWC?.snapshot(to: snap)
            dlog("test: main window snapshot saved policy=\(NSApp.activationPolicy().rawValue)")
        }
        if env["MCR_TEST_MAIN_AUTOSEQ"] == "1" {
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) { [weak self] in
                self?.mainWC?.closeWindowForTest()
                dlog("test: main window close simulated policy=\(NSApp.activationPolicy().rawValue)")
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 5.0) { [weak self] in
                self?.showMainWindow()
                dlog("test: main window reopened policy=\(NSApp.activationPolicy().rawValue)")
            }
        }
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

        let mainItem = NSMenuItem(title: "打开主窗口", action: #selector(openMainWindow(_:)), keyEquivalent: "")
        mainItem.target = self
        menu.addItem(mainItem)
        menu.addItem(.separator())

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

        let approveItem = NSMenuItem(title: "每次连接需确认（新设备需两端核对数字）", action: #selector(toggleApprove(_:)), keyEquivalent: "")
        approveItem.target = self
        approveItem.state = server.autoApprove ? .off : .on
        menu.addItem(approveItem)

        let n = server.pairedDeviceCount()
        addInfo(menu, "已配对设备：\(n) 台（已配对设备再次连接免确认）")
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
        mainWC?.refresh()
    }

    @objc func openMainWindow(_ sender: NSMenuItem) {
        showMainWindow()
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
        alert.informativeText = "清除后，Windows 电脑再次连接时需要重新核对配对数字。"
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

/// 常规应用所需的最小主菜单（退出快捷键、窗口关闭与文本编辑快捷键）
func setupMainMenu(_ app: NSApplication, delegate: AppDelegate) {
    let main = NSMenu()

    let appItem = NSMenuItem()
    main.addItem(appItem)
    let appMenu = NSMenu()
    appMenu.addItem(withTitle: "关于 guang's 远程", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
    appMenu.addItem(.separator())
    appMenu.addItem(withTitle: "隐藏 guang's 远程", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
    let hideOthers = appMenu.addItem(withTitle: "隐藏其他", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
    hideOthers.keyEquivalentModifierMask = [.command, .option]
    appMenu.addItem(withTitle: "显示全部", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
    appMenu.addItem(.separator())
    appMenu.addItem(withTitle: "退出 guang's 远程", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    appItem.submenu = appMenu

    let windowItem = NSMenuItem()
    main.addItem(windowItem)
    let windowMenu = NSMenu(title: "窗口")
    windowMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
    windowMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
    let openMain = windowMenu.addItem(withTitle: "打开主窗口", action: #selector(AppDelegate.openMainWindow(_:)), keyEquivalent: "")
    openMain.target = delegate
    windowItem.submenu = windowMenu

    let editItem = NSMenuItem()
    main.addItem(editItem)
    let editMenu = NSMenu(title: "编辑")
    editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
    let redo = editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "z")
    redo.keyEquivalentModifierMask = [.command, .shift]
    editMenu.addItem(.separator())
    editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    editMenu.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
    editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    editItem.submenu = editMenu

    app.mainMenu = main
    app.windowsMenu = windowMenu
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
setupMainMenu(app, delegate: delegate)
app.run()
