import AppKit
import ApplicationServices
import CoreGraphics
import ImageIO

/// 被控端主窗口：显示运行状态、本机地址、配对与同步开关、权限状态。
/// 关闭窗口只隐藏界面（AppDelegate 会把激活策略切回 accessory，隐藏 Dock 图标），
/// 程序继续在菜单栏运行，可从菜单栏「打开主窗口」再次打开。
final class MainWindowController: NSObject, NSWindowDelegate {
    private let server: HostServer
    private let portBase: UInt16
    private var window: NSWindow!
    private var dotLabel: NSTextField!
    private var statusLabel: NSTextField!
    private var addressLabel: NSTextField!
    private var copyButton: NSButton!
    private var disconnectButton: NSButton!
    private var shareButton: NSButton!
    private var pairedLabel: NSTextField!
    private var clearButton: NSButton!
    private var approveCheck: NSButton!
    private var clipCheck: NSButton!
    private var micCheck: NSButton!
    private var micHint: NSTextField!
    private var axLabel: NSTextField!
    private var axButton: NSButton!
    private var scLabel: NSTextField!
    private var scButton: NSButton!
    private var copyFeedbackUntil: Date?
    private var primaryAddress = "127.0.0.1:47800"
    private var timer: Timer?

    weak var delegate: AppDelegate?

    init(server: HostServer, portBase: UInt16) {
        self.server = server
        self.portBase = portBase
        super.init()
        buildWindow()
        let t = Timer(timeInterval: 1.0, repeats: true) { [weak self] _ in
            guard let self = self, self.window != nil, self.window.isVisible else { return }
            self.refresh()
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    deinit {
        timer?.invalidate()
    }

    private func makeLabel(_ text: String, size: CGFloat, weight: NSFont.Weight = .regular, color: NSColor = .labelColor) -> NSTextField {
        let l = NSTextField(labelWithString: text)
        l.font = NSFont.systemFont(ofSize: size, weight: weight)
        l.textColor = color
        return l
    }

    private func sectionTitle(_ text: String) -> NSTextField {
        makeLabel(text, size: 11, weight: .semibold, color: .secondaryLabelColor)
    }

    private func addSeparator(to stack: NSStackView) {
        let box = NSBox()
        box.boxType = .separator
        box.translatesAutoresizingMaskIntoConstraints = false
        box.widthAnchor.constraint(equalToConstant: 440).isActive = true
        stack.addArrangedSubview(box)
    }

    private func buildWindow() {
        let w = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 620),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        w.title = "guang's 远程被控端"
        w.isReleasedWhenClosed = false
        w.delegate = self
        w.center()
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 480, height: 620))
        w.contentView = content
        window = w

        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 20),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -20),
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 20),
        ])

        // 标题
        stack.addArrangedSubview(makeLabel("guang's 远程被控端", size: 19, weight: .bold))
        let hostName = Host.current().localizedName ?? ProcessInfo.processInfo.hostName
        let sub = makeLabel("本机：\(hostName) · 控制端口 \(portBase) · 协议 v3", size: 11, color: .secondaryLabelColor)
        stack.addArrangedSubview(sub)

        // 状态
        let statusRow = NSStackView()
        statusRow.orientation = .horizontal
        statusRow.alignment = .firstBaseline
        statusRow.spacing = 6
        dotLabel = makeLabel("●", size: 14, color: .secondaryLabelColor)
        statusLabel = makeLabel("等待 Windows 端连接…", size: 14, weight: .semibold)
        statusRow.addArrangedSubview(dotLabel)
        statusRow.addArrangedSubview(statusLabel)
        stack.addArrangedSubview(statusRow)

        addSeparator(to: stack)

        // 地址与连接操作
        stack.addArrangedSubview(sectionTitle("本机地址（在 Windows 客户端填入，或从「发现设备」里选择）"))
        addressLabel = NSTextField(labelWithString: "192.168.1.x:\(portBase)")
        addressLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 13, weight: .regular)
        addressLabel.isSelectable = true
        addressLabel.maximumNumberOfLines = 4
        addressLabel.lineBreakMode = .byWordWrapping
        addressLabel.widthAnchor.constraint(equalToConstant: 440).isActive = true
        stack.addArrangedSubview(addressLabel)

        let connRow = NSStackView()
        connRow.orientation = .horizontal
        connRow.spacing = 8
        copyButton = NSButton(title: "复制主地址", target: self, action: #selector(copyTapped))
        copyButton.bezelStyle = .rounded
        disconnectButton = NSButton(title: "断开当前连接", target: self, action: #selector(disconnectTapped))
        disconnectButton.bezelStyle = .rounded
        shareButton = NSButton(title: "打开互传窗口…", target: self, action: #selector(shareTapped))
        shareButton.bezelStyle = .rounded
        connRow.addArrangedSubview(copyButton)
        connRow.addArrangedSubview(disconnectButton)
        connRow.addArrangedSubview(shareButton)
        stack.addArrangedSubview(connRow)

        addSeparator(to: stack)

        // 安全与配对
        stack.addArrangedSubview(sectionTitle("安全与配对"))
        approveCheck = NSButton(checkboxWithTitle: "每次连接需确认（新设备需两端核对 6 位数字）", target: self, action: #selector(approveChanged))
        approveCheck.bezelStyle = .rounded
        stack.addArrangedSubview(approveCheck)
        pairedLabel = makeLabel("已配对设备：0 台（已配对设备再次连接免确认）", size: 12, color: .secondaryLabelColor)
        stack.addArrangedSubview(pairedLabel)
        clearButton = NSButton(title: "清除所有已配对设备…", target: self, action: #selector(clearTapped))
        clearButton.bezelStyle = .rounded
        stack.addArrangedSubview(clearButton)

        addSeparator(to: stack)

        // 同步与声音
        stack.addArrangedSubview(sectionTitle("同步与声音"))
        clipCheck = NSButton(checkboxWithTitle: "同步剪贴板（文字 / 图片 / 文件）", target: self, action: #selector(clipChanged))
        clipCheck.bezelStyle = .rounded
        stack.addArrangedSubview(clipCheck)
        micCheck = NSButton(checkboxWithTitle: "Windows 麦克风播放到 BlackHole 虚拟声卡", target: self, action: #selector(micChanged))
        micCheck.bezelStyle = .rounded
        stack.addArrangedSubview(micCheck)
        micHint = makeLabel("未安装 BlackHole 时，Windows 麦克风只能播放到 Mac 系统默认输出。", size: 11, color: .secondaryLabelColor)
        stack.addArrangedSubview(micHint)

        addSeparator(to: stack)

        // 系统权限
        stack.addArrangedSubview(sectionTitle("系统权限"))
        let axRow = NSStackView()
        axRow.orientation = .horizontal
        axRow.spacing = 10
        axLabel = makeLabel("辅助功能：检查中…", size: 12)
        axLabel.widthAnchor.constraint(equalToConstant: 330).isActive = true
        axButton = NSButton(title: "打开设置", target: self, action: #selector(axTapped))
        axButton.bezelStyle = .rounded
        axRow.addArrangedSubview(axLabel)
        axRow.addArrangedSubview(axButton)
        stack.addArrangedSubview(axRow)

        let scRow = NSStackView()
        scRow.orientation = .horizontal
        scRow.spacing = 10
        scLabel = makeLabel("屏幕录制：检查中…", size: 12)
        scLabel.widthAnchor.constraint(equalToConstant: 330).isActive = true
        scButton = NSButton(title: "打开设置", target: self, action: #selector(scTapped))
        scButton.bezelStyle = .rounded
        scRow.addArrangedSubview(scLabel)
        scRow.addArrangedSubview(scButton)
        stack.addArrangedSubview(scRow)

        addSeparator(to: stack)

        // 底部说明与操作
        let hint = makeLabel("关闭此窗口后 Dock 图标会隐藏，程序继续在菜单栏运行；点顶部菜单栏「guang's 远程」→「打开主窗口」可再次打开。", size: 11, color: .secondaryLabelColor)
        hint.maximumNumberOfLines = 2
        hint.lineBreakMode = .byWordWrapping
        hint.widthAnchor.constraint(equalToConstant: 440).isActive = true
        stack.addArrangedSubview(hint)

        let footerRow = NSStackView()
        footerRow.orientation = .horizontal
        footerRow.spacing = 8
        let refreshBtn = NSButton(title: "刷新显示器列表", target: self, action: #selector(refreshDisplaysTapped))
        refreshBtn.bezelStyle = .rounded
        let quitBtn = NSButton(title: "退出 guang's 远程", target: self, action: #selector(quitTapped))
        quitBtn.bezelStyle = .rounded
        footerRow.addArrangedSubview(refreshBtn)
        footerRow.addArrangedSubview(quitBtn)
        stack.addArrangedSubview(footerRow)

        stack.layoutSubtreeIfNeeded()
        let fit = stack.fittingSize
        let h = max(420, fit.height + 40)
        w.setContentSize(NSSize(width: 480, height: h))
        content.frame = NSRect(x: 0, y: 0, width: 480, height: h)
    }

    func show() {
        refresh()
        window.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        delegate?.mainWindowDidClose()
    }

    /// 测试用：把窗口内容渲染成 PNG（不依赖屏幕录制权限）。
    /// 走 PDF 矢量路径，避免 cacheDisplay 漏掉 layer-backed 的文字与按钮。
    func snapshot(to path: String) {
        guard let v = window.contentView else { return }
        v.layoutSubtreeIfNeeded()
        let pdf = v.dataWithPDF(inside: v.bounds)
        guard let provider = CGDataProvider(data: pdf as CFData),
              let doc = CGPDFDocument(provider),
              let page = doc.page(at: 1) else { return }
        let box = page.getBoxRect(.mediaBox)
        let scale = min(2.0, 1600.0 / max(box.width, box.height, 1))
        let w = max(1, Int(box.width * scale))
        let h = max(1, Int(box.height * scale))
        guard let ctx = CGContext(
            data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return }
        ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: CGFloat(w), height: CGFloat(h)))
        ctx.saveGState()
        ctx.scaleBy(x: scale, y: scale)
        ctx.drawPDFPage(page)
        ctx.restoreGState()
        guard let img = ctx.makeImage(),
              let dest = CGImageDestinationCreateWithURL(URL(fileURLWithPath: path) as CFURL, "public.png" as CFString, 1, nil) else { return }
        CGImageDestinationAddImage(dest, img, nil)
        CGImageDestinationFinalize(dest)
    }

    /// 测试用：模拟点窗口红叉
    func closeWindowForTest() {
        window.performClose(nil)
    }

    func refresh() {
        guard window != nil else { return }
        let info = server.currentSessionInfo()
        if let info = info {
            dotLabel.textColor = .systemGreen
            statusLabel.stringValue = "被控中：\(info.name)（\(info.ip)）"
        } else {
            dotLabel.textColor = .secondaryLabelColor
            statusLabel.stringValue = "等待 Windows 端连接…"
        }
        disconnectButton.isEnabled = info != nil

        let ips = localIPv4Addresses()
        let primary = ips.first ?? "127.0.0.1"
        primaryAddress = "\(primary):\(portBase)"
        if ips.isEmpty {
            addressLabel.stringValue = "\(primaryAddress)（未发现局域网 IP）"
        } else {
            addressLabel.stringValue = ips.map { "\($0):\(portBase)" }.joined(separator: "\n")
        }
        if let until = copyFeedbackUntil, Date() >= until {
            copyFeedbackUntil = nil
            copyButton.title = "复制主地址"
        }

        let n = server.pairedDeviceCount()
        pairedLabel.stringValue = "已配对设备：\(n) 台（已配对设备再次连接免确认）"
        clearButton.isEnabled = n > 0

        approveCheck.state = server.autoApprove ? .off : .on
        clipCheck.state = server.clipboard.enabled ? .on : .off
        let hasBH = server.hasBlackHole()
        micCheck.isEnabled = hasBH
        micCheck.title = hasBH
            ? "Windows 麦克风播放到 BlackHole 虚拟声卡"
            : "Windows 麦克风播放到 BlackHole 虚拟声卡（未安装）"
        micCheck.state = server.micUseBlackHole ? .on : .off
        micHint.isHidden = hasBH

        let axOk = AXIsProcessTrusted()
        axLabel.stringValue = axOk ? "辅助功能：已授权 ✓" : "辅助功能：未授权（无法注入键鼠）"
        axLabel.textColor = axOk ? .secondaryLabelColor : .systemOrange
        axButton.title = axOk ? "打开设置" : "去授权…"

        let scOk = CGPreflightScreenCaptureAccess()
        scLabel.stringValue = scOk ? "屏幕录制：已授权 ✓" : "屏幕录制：未授权（无法共享画面）"
        scLabel.textColor = scOk ? .secondaryLabelColor : .systemOrange
        scButton.title = scOk ? "打开设置" : "去授权…"
    }

    @objc private func copyTapped() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(primaryAddress, forType: .string)
        server.clipboard.resetBaseline()
        copyButton.title = "已复制 ✓"
        copyFeedbackUntil = Date().addingTimeInterval(1.6)
    }

    @objc private func disconnectTapped() {
        server.disconnectCurrent()
        delegate?.rebuildMenu()
    }

    @objc private func shareTapped() {
        delegate?.openShareWindow(NSMenuItem())
    }

    @objc private func approveChanged() {
        server.setAutoApprove(approveCheck.state == .off)
        delegate?.rebuildMenu()
    }

    @objc private func clearTapped() {
        delegate?.clearPaired(NSMenuItem())
    }

    @objc private func clipChanged() {
        server.clipboard.enabled = (clipCheck.state == .on)
        delegate?.rebuildMenu()
    }

    @objc private func micChanged() {
        server.setMicUseBlackHole(micCheck.state == .on)
        delegate?.rebuildMenu()
    }

    @objc private func axTapped() {
        delegate?.openAccessibility(NSMenuItem())
    }

    @objc private func scTapped() {
        delegate?.openScreenRecording(NSMenuItem())
    }

    @objc private func refreshDisplaysTapped() {
        server.refreshDisplays {}
        delegate?.rebuildMenu()
    }

    @objc private func quitTapped() {
        NSApp.terminate(nil)
    }
}
