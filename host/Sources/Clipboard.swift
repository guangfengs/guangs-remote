import Foundation
import AppKit
import CryptoKit

final class OffersStore {
    struct Offer {
        let id: String
        let kind: String // "files" | "image"
        let paths: [URL]
    }

    private let lock = NSLock()
    private var offers: [String: Offer] = [:]
    private var order: [String] = []

    func add(kind: String, paths: [URL]) -> String {
        let id = UUID().uuidString.replacingOccurrences(of: "-", with: "")
        let offer = Offer(id: id, kind: kind, paths: paths)
        lock.lock()
        offers[id] = offer
        order.append(id)
        while order.count > 24 {
            let old = order.removeFirst()
            offers.removeValue(forKey: old)
        }
        lock.unlock()
        return id
    }

    func get(_ id: String) -> Offer? {
        lock.lock()
        defer { lock.unlock() }
        return offers[id]
    }
}

struct CollectedFile {
    let rel: String
    let url: URL
    let size: Int
}

func collectFiles(roots: [URL]) -> [CollectedFile] {
    var result: [CollectedFile] = []
    let fm = FileManager.default
    for root in roots {
        var isDir: ObjCBool = false
        guard fm.fileExists(atPath: root.path, isDirectory: &isDir) else { continue }
        let rootName = root.lastPathComponent.isEmpty ? "item" : root.lastPathComponent
        if !isDir.boolValue {
            var size = 0
            if let attrs = try? fm.attributesOfItem(atPath: root.path), let n = attrs[.size] as? NSNumber {
                size = n.intValue
            }
            result.append(CollectedFile(rel: rootName, url: root, size: size))
        } else {
            let basePath = root.standardizedFileURL.path
            if let en = fm.enumerator(at: root, includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey], options: [], errorHandler: { _, _ in true }) {
                for case let item as URL in en {
                    guard let vals = try? item.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey]) else { continue }
                    if vals.isSymbolicLink == true { continue }
                    guard vals.isRegularFile == true else { continue }
                    let p = item.standardizedFileURL.path
                    var rel = p
                    if p.hasPrefix(basePath + "/") {
                        rel = String(p.dropFirst(basePath.count + 1))
                    }
                    rel = rootName + "/" + rel
                    result.append(CollectedFile(rel: rel, url: item, size: vals.fileSize ?? 0))
                }
            }
        }
    }
    return result
}

// Polls the macOS pasteboard and announces local copies to the client;
// applies clipboard updates pushed from the client.
final class ClipboardManager {
    let offers = OffersStore()
    var enabled = true
    var onChange: (([String: Any]) -> Void)?
    private var lastChangeCount = NSPasteboard.general.changeCount
    private var timer: Timer?
    private var cleanupTimer: Timer?
    let cacheDir: URL
    let uploadsDir: URL

    init() {
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first ?? URL(fileURLWithPath: NSTemporaryDirectory())
        cacheDir = base.appendingPathComponent("MCodeRemote", isDirectory: true)
        uploadsDir = cacheDir.appendingPathComponent("Clipboard", isDirectory: true)
        try? FileManager.default.createDirectory(at: uploadsDir, withIntermediateDirectories: true)
        cleanupOldCache()
    }

    // 清理 3 天前的剪贴板临时文件，避免缓存目录无限增长
    private func cleanupOldCache() {
        let fm = FileManager.default
        let cutoff = Date().addingTimeInterval(-3 * 24 * 3600)
        for dir in [uploadsDir, cacheDir] {
            guard let items = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.contentModificationDateKey], options: []) else { continue }
            for item in items {
                if dir == cacheDir && item.lastPathComponent == "Clipboard" { continue }
                guard let vals = try? item.resourceValues(forKeys: [.contentModificationDateKey]), let mod = vals.contentModificationDate else { continue }
                if mod < cutoff {
                    try? fm.removeItem(at: item)
                }
            }
        }
    }

    func start() {
        DispatchQueue.main.async {
            let t = Timer(timeInterval: 0.25, repeats: true) { [weak self] _ in
                self?.poll()
            }
            RunLoop.main.add(t, forMode: .common)
            self.timer = t
            // 运行期间每 6 小时清理一次 3 天前的剪贴板缓存，避免长时间运行持续增长
            let ct = Timer(timeInterval: 6 * 3600, repeats: true) { [weak self] _ in
                DispatchQueue.global(qos: .utility).async { self?.cleanupOldCache() }
            }
            RunLoop.main.add(ct, forMode: .common)
            self.cleanupTimer = ct
        }
    }

    // Called when a client connects so we do not replay an old clipboard copy.
    // 主线程调用时同步更新，避免主队列定时器在异步块之前先读到新 changeCount 又把它发出去。
    func resetBaseline() {
        if Thread.isMainThread {
            lastChangeCount = NSPasteboard.general.changeCount
            return
        }
        DispatchQueue.main.async {
            self.lastChangeCount = NSPasteboard.general.changeCount
        }
    }

    private func poll() {
        let pb = NSPasteboard.general
        let count = pb.changeCount
        if count == lastChangeCount { return }
        lastChangeCount = count
        guard enabled else { return }
        guard let send = onChange else { return }

        // 1. Files copied in Finder
        let opts: [NSPasteboard.ReadingOptionKey: Any] = [.urlReadingFileURLsOnly: true]
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: opts) as? [URL], !urls.isEmpty {
            let existing = urls.filter { FileManager.default.fileExists(atPath: $0.path) }
            if !existing.isEmpty {
                let id = offers.add(kind: "files", paths: existing)
                var items: [[String: Any]] = []
                for u in existing {
                    var isDir: ObjCBool = false
                    FileManager.default.fileExists(atPath: u.path, isDirectory: &isDir)
                    items.append(["name": u.lastPathComponent, "isDir": isDir.boolValue])
                }
                send(["t": "clipboard", "kind": "files", "id": id, "items": items])
                return
            }
        }

        // 2. Text
        if let s = pb.string(forType: .string), !s.isEmpty, s.utf8.count <= 4 * 1024 * 1024 {
            send(["t": "clipboard", "kind": "text", "text": s])
            return
        }

        // 3. Image
        if let png = pngData(from: pb), !png.isEmpty {
            let name = "clipimg-\(Int(Date().timeIntervalSince1970 * 1000)).png"
            let url = cacheDir.appendingPathComponent(name)
            do {
                try png.write(to: url)
                let id = offers.add(kind: "image", paths: [url])
                send(["t": "clipboard", "kind": "image", "id": id, "size": png.count])
            } catch {
            }
            return
        }
    }

    private func pngData(from pb: NSPasteboard) -> Data? {
        if let d = pb.data(forType: .png), !d.isEmpty { return d }
        if let tiff = pb.data(forType: .tiff), let rep = NSBitmapImageRep(data: tiff), let png = rep.representation(using: .png, properties: [:]) {
            return png
        }
        if let img = NSImage(pasteboard: pb), let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff), let png = rep.representation(using: .png, properties: [:]) {
            return png
        }
        return nil
    }

    // MARK: - Applying remote clipboard (must run on main queue)

    // 远端同步写入只在本机生效，不参与通用剪贴板（Universal Clipboard），
    // 避免 Windows 端复制内容经 Mac 反复同步到 iPhone 触发「从这台电脑粘贴」提示。
    func applyRemoteText(_ text: String) {
        DispatchQueue.main.async {
            guard self.enabled else { return }
            let pb = NSPasteboard.general
            _ = pb.prepareForNewContents(with: .currentHostOnly)
            pb.setString(text, forType: .string)
            self.lastChangeCount = pb.changeCount
        }
    }

    func applyRemoteImage(pngData: Data) {
        DispatchQueue.main.async {
            guard self.enabled else { return }
            guard let img = NSImage(data: pngData) else { return }
            let pb = NSPasteboard.general
            let tiff = img.tiffRepresentation
            let item = NSPasteboardItem()
            if let tiff = tiff { item.setData(tiff, forType: .tiff) }
            item.setData(pngData, forType: .png)
            _ = pb.prepareForNewContents(with: .currentHostOnly)
            pb.writeObjects([item])
            self.lastChangeCount = pb.changeCount
        }
    }

    func applyRemoteFiles(_ urls: [URL]) {
        DispatchQueue.main.async {
            guard self.enabled else { return }
            let existing = urls.filter { FileManager.default.fileExists(atPath: $0.path) }
            guard !existing.isEmpty else { return }
            let pb = NSPasteboard.general
            _ = pb.prepareForNewContents(with: .currentHostOnly)
            pb.writeObjects(existing as [NSURL])
            self.lastChangeCount = pb.changeCount
        }
    }
}
