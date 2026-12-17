import Foundation
import AppKit

// MARK: - 互传存储（文字按条保存为独立 txt；文件落到 files/；history.json 记录收发历史）

final class ShareStore {
    let rootDir: URL
    let textsDir: URL
    let filesDir: URL
    private let historyURL: URL
    private let lock = NSLock()
    private var entries: [[String: Any]] = []
    var onChange: (() -> Void)?

    init() {
        let fm = FileManager.default
        let dir: URL
        if let env = ProcessInfo.processInfo.environment["MCR_DATA_DIR"], !env.isEmpty {
            dir = URL(fileURLWithPath: env, isDirectory: true).appendingPathComponent("share", isDirectory: true)
        } else {
            let base = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first ?? URL(fileURLWithPath: NSTemporaryDirectory())
            dir = base.appendingPathComponent("MCodeRemote", isDirectory: true).appendingPathComponent("share", isDirectory: true)
        }
        rootDir = dir
        textsDir = dir.appendingPathComponent("texts", isDirectory: true)
        filesDir = dir.appendingPathComponent("files", isDirectory: true)
        historyURL = dir.appendingPathComponent("history.json")
        try? fm.createDirectory(at: textsDir, withIntermediateDirectories: true)
        try? fm.createDirectory(at: filesDir, withIntermediateDirectories: true)
        load()
    }

    private func load() {
        guard let data = try? Data(contentsOf: historyURL),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let arr = obj["entries"] as? [[String: Any]] else { return }
        entries = arr
    }

    private func saveLocked() {
        let obj: [String: Any] = ["entries": entries]
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted]) else { return }
        do {
            try data.write(to: historyURL, options: [.atomic])
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: historyURL.path)
        } catch {
            dlog("share history save failed: \(error.localizedDescription)")
        }
    }

    static func stamp(_ ts: Double) -> String {
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.dateFormat = "yyyyMMdd-HHmmss"
        return df.string(from: Date(timeIntervalSince1970: ts))
    }

    static func uniqueURL(in dir: URL, name: String) -> URL {
        let fm = FileManager.default
        let safe = name.isEmpty ? "item" : name
        var url = dir.appendingPathComponent(safe)
        if !fm.fileExists(atPath: url.path) { return url }
        let ns = safe as NSString
        let ext = ns.pathExtension
        let stem = ns.deletingPathExtension
        var i = 1
        while true {
            let cand = ext.isEmpty ? "\(stem) (\(i))" : "\(stem) (\(i)).\(ext)"
            url = dir.appendingPathComponent(cand)
            if !fm.fileExists(atPath: url.path) { return url }
            i += 1
        }
    }

    func snapshot() -> [[String: Any]] {
        lock.lock()
        defer { lock.unlock() }
        return entries
    }

    func notify() {
        DispatchQueue.main.async { [weak self] in self?.onChange?() }
    }

    @discardableResult
    private func appendLocked(_ entry: [String: Any]) -> [String: Any] {
        entries.append(entry)
        if entries.count > 2000 {
            entries.removeFirst(entries.count - 2000)
        }
        saveLocked()
        return entry
    }

    @discardableResult
    func addText(direction: String, peer: String, text: String, id: String = UUID().uuidString.replacingOccurrences(of: "-", with: ""), ts: Double = Date().timeIntervalSince1970, status: String) -> [String: Any] {
        var savedPath: String? = nil
        var savedName: String? = nil
        if direction == "in" {
            // 文件名不使用对端传来的 id，避免未校验输入参与路径拼接
            let ownTag = String(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(8))
            let base = "\(Self.stamp(ts))-\(ownTag).txt"
            let url = Self.uniqueURL(in: textsDir, name: base)
            do {
                try text.write(to: url, atomically: true, encoding: .utf8)
                savedPath = url.path
                savedName = url.lastPathComponent
            } catch {
                dlog("share text save failed: \(error.localizedDescription)")
            }
        }
        var e: [String: Any] = ["id": id, "kind": "text", "dir": direction, "peer": peer, "text": text, "ts": ts, "status": status]
        if let p = savedPath { e["path"] = p }
        if let n = savedName { e["name"] = n }
        lock.lock()
        let r = appendLocked(e)
        lock.unlock()
        notify()
        return r
    }

    @discardableResult
    func addFile(direction: String, peer: String, names: [String], paths: [String] = [], id: String = UUID().uuidString.replacingOccurrences(of: "-", with: ""), ts: Double = Date().timeIntervalSince1970, status: String) -> [String: Any] {
        var e: [String: Any] = ["id": id, "kind": "file", "dir": direction, "peer": peer, "names": names, "ts": ts, "status": status]
        if !paths.isEmpty { e["paths"] = paths }
        lock.lock()
        let r = appendLocked(e)
        lock.unlock()
        notify()
        return r
    }

    func updateStatus(id: String, status: String) {
        if id.isEmpty { return }
        lock.lock()
        var changed = false
        for i in entries.indices {
            if (entries[i]["id"] as? String) == id {
                entries[i]["status"] = status
                changed = true
                break
            }
        }
        if changed { saveLocked() }
        lock.unlock()
        if changed { notify() }
    }
}

// MARK: - 互传窗口（菜单栏「打开互传窗口…」）

final class ShareWindowController: NSObject, NSWindowDelegate, NSTableViewDataSource, NSTableViewDelegate {
    private let server: HostServer
    private let store: ShareStore
    private var window: NSWindow!
    private var table: NSTableView!
    private var textView: NSTextView!
    private var statusLabel: NSTextField!
    private var rows: [[String: Any]] = []

    init(server: HostServer) {
        self.server = server
        self.store = server.shareStore
        super.init()
        buildWindow()
    }

    private func buildWindow() {
        let w = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 780, height: 600),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        w.title = "guang's 远程 · 互传"
        w.isReleasedWhenClosed = false
        w.delegate = self
        w.minSize = NSSize(width: 640, height: 460)
        w.center()
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 780, height: 600))
        content.autoresizingMask = [.width, .height]
        w.contentView = content
        window = w

        statusLabel = NSTextField(labelWithString: "未连接")
        statusLabel.translatesAutoresizingMaskIntoConstraints = false
        statusLabel.font = NSFont.systemFont(ofSize: 12.5, weight: .medium)
        statusLabel.lineBreakMode = .byTruncatingTail
        content.addSubview(statusLabel)

        let openBtn = NSButton(title: "打开保存文件夹", target: self, action: #selector(openFolderTapped))
        openBtn.translatesAutoresizingMaskIntoConstraints = false
        openBtn.bezelStyle = .rounded
        content.addSubview(openBtn)

        let copyBtn = NSButton(title: "复制选中文字", target: self, action: #selector(copySelected))
        copyBtn.translatesAutoresizingMaskIntoConstraints = false
        copyBtn.bezelStyle = .rounded
        content.addSubview(copyBtn)

        let tableScroll = NSScrollView()
        tableScroll.translatesAutoresizingMaskIntoConstraints = false
        tableScroll.hasVerticalScroller = true
        tableScroll.autohidesScrollers = true
        tableScroll.borderType = .bezelBorder
        table = NSTableView()
        table.rowHeight = 32
        table.usesAlternatingRowBackgroundColors = true
        table.allowsMultipleSelection = false
        table.columnAutoresizingStyle = .lastColumnOnlyAutoresizingStyle
        table.dataSource = self
        table.delegate = self
        table.target = self
        table.doubleAction = #selector(copySelected)
        let col = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("main"))
        col.title = "互传记录"
        col.width = 720
        col.resizingMask = .autoresizingMask
        table.addTableColumn(col)
        tableScroll.documentView = table
        content.addSubview(tableScroll)

        let inputScroll = NSScrollView()
        inputScroll.translatesAutoresizingMaskIntoConstraints = false
        inputScroll.hasVerticalScroller = true
        inputScroll.autohidesScrollers = true
        inputScroll.borderType = .bezelBorder
        let tv = NSTextView(frame: NSRect(x: 0, y: 0, width: 700, height: 76))
        tv.isRichText = false
        tv.font = NSFont.systemFont(ofSize: 13)
        tv.textContainerInset = NSSize(width: 4, height: 6)
        tv.autoresizingMask = [.width]
        inputScroll.documentView = tv
        textView = tv
        content.addSubview(inputScroll)

        let sendTextBtn = NSButton(title: "发送文字", target: self, action: #selector(sendTextTapped))
        sendTextBtn.translatesAutoresizingMaskIntoConstraints = false
        sendTextBtn.bezelStyle = .rounded
        sendTextBtn.keyEquivalent = "\r"
        content.addSubview(sendTextBtn)

        let sendFilesBtn = NSButton(title: "发送文件…", target: self, action: #selector(sendFilesTapped))
        sendFilesBtn.translatesAutoresizingMaskIntoConstraints = false
        sendFilesBtn.bezelStyle = .rounded
        content.addSubview(sendFilesBtn)

        let hint = NSTextField(labelWithString: "收到的文字按条保存为独立 txt；文件保存在「保存文件夹」的 files 里")
        hint.translatesAutoresizingMaskIntoConstraints = false
        hint.font = NSFont.systemFont(ofSize: 11)
        hint.textColor = .secondaryLabelColor
        hint.lineBreakMode = .byTruncatingTail
        content.addSubview(hint)

        NSLayoutConstraint.activate([
            statusLabel.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 16),
            statusLabel.topAnchor.constraint(equalTo: content.topAnchor, constant: 14),
            statusLabel.trailingAnchor.constraint(lessThanOrEqualTo: copyBtn.leadingAnchor, constant: -10),

            openBtn.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -16),
            openBtn.centerYAnchor.constraint(equalTo: statusLabel.centerYAnchor),
            copyBtn.trailingAnchor.constraint(equalTo: openBtn.leadingAnchor, constant: -8),
            copyBtn.centerYAnchor.constraint(equalTo: statusLabel.centerYAnchor),

            tableScroll.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 16),
            tableScroll.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -16),
            tableScroll.topAnchor.constraint(equalTo: statusLabel.bottomAnchor, constant: 12),
            tableScroll.bottomAnchor.constraint(equalTo: inputScroll.topAnchor, constant: -10),

            inputScroll.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 16),
            inputScroll.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -16),
            inputScroll.heightAnchor.constraint(equalToConstant: 86),
            inputScroll.bottomAnchor.constraint(equalTo: sendTextBtn.topAnchor, constant: -10),

            sendTextBtn.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 16),
            sendTextBtn.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -14),
            sendFilesBtn.leadingAnchor.constraint(equalTo: sendTextBtn.trailingAnchor, constant: 8),
            sendFilesBtn.centerYAnchor.constraint(equalTo: sendTextBtn.centerYAnchor),

            hint.leadingAnchor.constraint(equalTo: sendFilesBtn.trailingAnchor, constant: 12),
            hint.trailingAnchor.constraint(lessThanOrEqualTo: content.trailingAnchor, constant: -16),
            hint.centerYAnchor.constraint(equalTo: sendTextBtn.centerYAnchor),
        ])
    }

    func show() {
        reload()
        refreshStatus()
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    /// 开发/测试用：把窗口内容渲染成 PNG（不依赖屏幕录制权限）
    func snapshot(to path: String) {
        guard let v = window.contentView else { return }
        v.layoutSubtreeIfNeeded()
        guard let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else { return }
        v.cacheDisplay(in: v.bounds, to: rep)
        if let png = rep.representation(using: .png, properties: [:]) {
            try? png.write(to: URL(fileURLWithPath: path))
        }
    }

    func refreshStatus() {
        if let info = server.currentSessionInfo() {
            statusLabel.stringValue = "已连接：\(info.name)（\(info.ip)），可以互传文字 / 文件 / 文件夹"
            statusLabel.textColor = .labelColor
        } else {
            statusLabel.stringValue = "未连接：Windows 客户端连接后即可互传"
            statusLabel.textColor = .secondaryLabelColor
        }
    }

    private func setStatus(_ text: String, error: Bool = false) {
        statusLabel.stringValue = text
        statusLabel.textColor = error ? .systemRed : .labelColor
    }

    func reload() {
        rows = Array(store.snapshot().reversed())
        if table != nil {
            table.reloadData()
        }
        if let info = server.currentSessionInfo() {
            statusLabel.stringValue = "已连接：\(info.name)（\(info.ip)），可以互传文字 / 文件 / 文件夹"
        } else {
            statusLabel.stringValue = "未连接：Windows 客户端连接后即可互传"
        }
    }

    private func statusText(_ s: String) -> String {
        switch s {
        case "sending": return "发送中…"
        case "sent": return "已发出"
        case "delivered": return "已送达"
        case "failed": return "发送失败"
        default: return s
        }
    }

    private func fmtTime(_ ts: Double) -> String {
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.dateFormat = "MM-dd HH:mm:ss"
        return df.string(from: Date(timeIntervalSince1970: ts))
    }

    private func summary(_ e: [String: Any]) -> String {
        let dir = e["dir"] as? String ?? "in"
        let kind = e["kind"] as? String ?? "text"
        let peer = e["peer"] as? String ?? ""
        let ts = e["ts"] as? Double ?? 0
        let st = statusText(e["status"] as? String ?? "")
        let arrow = dir == "in" ? "← 来自 \(peer)" : "→ 发往 \(peer)"
        if kind == "text" {
            var text = (e["text"] as? String ?? "").replacingOccurrences(of: "\n", with: " ⏎ ")
            if text.count > 110 { text = String(text.prefix(110)) + "…" }
            var saved = ""
            if let n = e["name"] as? String { saved = "（已存为 \(n)）" }
            return "\(fmtTime(ts))  \(arrow) · 文字：\(text)\(saved) · \(st)"
        }
        var names = (e["names"] as? [String] ?? []).joined(separator: ", ")
        if names.count > 110 { names = String(names.prefix(110)) + "…" }
        return "\(fmtTime(ts))  \(arrow) · 文件：\(names.isEmpty ? "（空）" : names) · \(st)"
    }

    func numberOfRows(in tableView: NSTableView) -> Int {
        return rows.count
    }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
        let id = NSUserInterfaceItemIdentifier("ShareCell")
        let cell: NSTextField
        if let reused = tableView.makeView(withIdentifier: id, owner: self) as? NSTextField {
            cell = reused
        } else {
            let tf = NSTextField(labelWithString: "")
            tf.identifier = id
            tf.lineBreakMode = .byTruncatingTail
            tf.maximumNumberOfLines = 1
            tf.font = NSFont.systemFont(ofSize: 12.5)
            cell = tf
        }
        let e = rows[row]
        cell.stringValue = summary(e)
        if (e["kind"] as? String) == "text" {
            cell.toolTip = e["text"] as? String
        } else {
            cell.toolTip = (e["names"] as? [String] ?? []).joined(separator: ", ")
        }
        cell.frame = NSRect(x: 6, y: 3, width: max(120, tableView.bounds.width - 12), height: 24)
        return cell
    }

    @objc func openFolderTapped() {
        try? FileManager.default.createDirectory(at: store.rootDir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(store.rootDir)
    }

    @objc func copySelected() {
        let row = table.selectedRow
        guard row >= 0, row < rows.count else { return }
        let e = rows[row]
        guard (e["kind"] as? String) == "text", let text = e["text"] as? String, !text.isEmpty else { return }
        // 互传内容只复制到 Mac 本机剪贴板，不参与通用剪贴板（不推到 iPhone），也不再同步回 Windows
        let pb = NSPasteboard.general
        _ = pb.prepareForNewContents(with: .currentHostOnly)
        pb.setString(text, forType: .string)
        server.clipboard.resetBaseline()
        setStatus("已复制选中文字（仅本机）")
    }

    @objc func sendTextTapped() {
        let text = textView.string.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty {
            setStatus("请输入要发送的文字", error: true)
            return
        }
        if let err = server.sendShareText(text) {
            setStatus(err, error: true)
            return
        }
        textView.string = ""
        setStatus("文字已发出")
        reload()
    }

    @objc func sendFilesTapped() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.prompt = "发送"
        panel.message = "选择要发送到 Windows 的文件或文件夹"
        panel.beginSheetModal(for: window) { [weak self] resp in
            guard resp == .OK, let self = self else { return }
            let urls = panel.urls
            if let err = self.server.sendShareFiles(urls) {
                self.setStatus(err, error: true)
            } else {
                self.setStatus("文件已发出")
                self.reload()
            }
        }
    }
}
