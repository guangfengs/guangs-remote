import Foundation
import CryptoKit
import AppKit
import CoreGraphics
import ScreenCaptureKit
import IOKit.pwr_mgt

struct DisplayInfo {
    let id: CGDirectDisplayID
    let name: String
    let frame: CGRect
    let pixelWidth: Int
    let pixelHeight: Int
    let isMain: Bool
}

final class Session {
    let channel: SecureChannel
    let clientName: String
    let clientDeviceId: String?
    let peerIP: String
    let videoAuthKey: Data
    let audioAuthKey: Data
    let fileAuthKey: Data
    let sessionBytes: Data
    let salt: Data
    let videoKey: Data
    let h2fKey: Data
    let c2fKey: Data
    let audioSendKey: Data
    let audioRecvKey: Data
    let input = InputController()
    let displays: [DisplayInfo]
    var displayID: CGDirectDisplayID

    private let auxLock = NSLock()
    private var auxFDs: Set<Int32> = []

    init(channel: SecureChannel, clientName: String, clientDeviceId: String?, peerIP: String, videoAuthKey: Data, audioAuthKey: Data, fileAuthKey: Data, sessionBytes: Data, salt: Data, videoKey: Data, h2fKey: Data, c2fKey: Data, audioSendKey: Data, audioRecvKey: Data, displays: [DisplayInfo], displayID: CGDirectDisplayID) {
        self.channel = channel
        self.clientName = clientName
        self.clientDeviceId = clientDeviceId
        self.peerIP = peerIP
        self.videoAuthKey = videoAuthKey
        self.audioAuthKey = audioAuthKey
        self.fileAuthKey = fileAuthKey
        self.sessionBytes = sessionBytes
        self.salt = salt
        self.videoKey = videoKey
        self.h2fKey = h2fKey
        self.c2fKey = c2fKey
        self.audioSendKey = audioSendKey
        self.audioRecvKey = audioRecvKey
        self.displays = displays
        self.displayID = displayID
    }

    func addAuxFD(_ fd: Int32) {
        auxLock.lock()
        auxFDs.insert(fd)
        auxLock.unlock()
    }

    func removeAuxFD(_ fd: Int32) {
        auxLock.lock()
        auxFDs.remove(fd)
        auxLock.unlock()
    }

    func shutdownAux() {
        auxLock.lock()
        let fds = auxFDs
        auxFDs.removeAll()
        auxLock.unlock()
        for fd in fds {
            _ = Darwin.shutdown(fd, SHUT_RDWR)
        }
    }
}

final class HostServer {
    let sink: VideoSink
    let audioSink: AudioSink
    let capture: CaptureEngine
    let clipboard: ClipboardManager
    let micPlayer: MicPlayer
    let deviceStore: DeviceStore
    let shareStore: ShareStore
    let portBase: UInt16
    var onStateChange: (() -> Void)?
    private(set) var autoApprove = false
    private(set) var micUseBlackHole = false

    private var discovery: DiscoveryService?
    private let stateLock = NSLock()
    private var session: Session?
    private var displays: [DisplayInfo] = []
    private var listenFDs: [Int32] = []
    private var started = false
    private var sleepAssertions: [IOPMAssertionID] = []
    // 同一时刻只允许一个配对弹窗；同一 IP 配对结束后的短暂冷却，避免连接洪泛刷屏
    private var pairingActive = false
    private var pairCooldownUntil: [String: Date] = [:]

    init(sink: VideoSink, audioSink: AudioSink, capture: CaptureEngine, clipboard: ClipboardManager, micPlayer: MicPlayer, deviceStore: DeviceStore, portBase: UInt16) {
        self.sink = sink
        self.audioSink = audioSink
        self.capture = capture
        self.clipboard = clipboard
        self.micPlayer = micPlayer
        self.deviceStore = deviceStore
        self.shareStore = ShareStore()
        self.portBase = portBase
    }

    func currentSessionInfo() -> (name: String, ip: String)? {
        stateLock.lock()
        defer { stateLock.unlock() }
        guard let s = session else { return nil }
        return (s.clientName, s.peerIP)
    }

    var hasActiveSession: Bool {
        stateLock.lock()
        defer { stateLock.unlock() }
        return session != nil
    }

    func setAutoApprove(_ v: Bool) {
        stateLock.lock()
        autoApprove = v
        stateLock.unlock()
    }

    func pairedDeviceCount() -> Int { deviceStore.count() }

    func forgetAllPairedDevices() {
        deviceStore.forgetAll()
        DispatchQueue.main.async { self.onStateChange?() }
    }

    // MARK: - 互传（文字 / 文件 / 文件夹）

    /// 发送文字到 Windows 客户端；成功返回 nil，失败返回原因
    func sendShareText(_ text: String) -> String? {
        if text.isEmpty { return "文字不能为空" }
        if text.utf8.count > 1024 * 1024 { return "文字过长（最多 1MB）" }
        stateLock.lock()
        let s = session
        stateLock.unlock()
        guard let s = s else { return "尚未连接 Windows 客户端" }
        let id = UUID().uuidString.replacingOccurrences(of: "-", with: "")
        let ts = Date().timeIntervalSince1970
        let msg: [String: Any] = ["t": "share_text", "id": id, "text": text, "ts": ts, "from": deviceStore.hostName]
        guard s.channel.sendJSON(msg) else { return "发送失败：控制通道已断开" }
        _ = shareStore.addText(direction: "out", peer: s.clientName, text: text, id: id, ts: ts, status: "sending")
        return nil
    }

    /// 发送文件 / 文件夹到 Windows 客户端；成功返回 nil，失败返回原因
    func sendShareFiles(_ urls: [URL]) -> String? {
        if urls.isEmpty { return "没有选择文件" }
        stateLock.lock()
        let s = session
        stateLock.unlock()
        guard let s = s else { return "尚未连接 Windows 客户端" }
        let files = collectFiles(roots: urls)
        if files.isEmpty { return "选中的文件为空或无法读取" }
        let total = files.reduce(0) { $0 + $1.size }
        let names = urls.map { $0.lastPathComponent.isEmpty ? "item" : $0.lastPathComponent }
        let offerID = clipboard.offers.add(kind: "share", paths: urls)
        let msg: [String: Any] = [
            "t": "share_offer", "id": offerID, "names": names, "count": files.count, "total": total,
            "from": deviceStore.hostName
        ]
        guard s.channel.sendJSON(msg) else { return "发送失败：控制通道已断开" }
        _ = shareStore.addFile(direction: "out", peer: s.clientName, names: names, id: offerID, ts: Date().timeIntervalSince1970, status: "sent")
        return nil
    }

    func hasBlackHole() -> Bool { MicPlayer.hasBlackHole() }

    func setMicUseBlackHole(_ on: Bool) {
        stateLock.lock()
        micUseBlackHole = on
        stateLock.unlock()
        micPlayer.setUseBlackHole(on)
        DispatchQueue.main.async { self.onStateChange?() }
    }

    // MARK: - Sleep assertions

    private func beginSleepAssertions() {
        stateLock.lock()
        let already = !sleepAssertions.isEmpty
        let ids = sleepAssertions
        stateLock.unlock()
        if already || !ids.isEmpty { return }
        var created: [IOPMAssertionID] = []
        for (type, reason) in [
            (kIOPMAssertionTypePreventUserIdleSystemSleep, "guang's 远程正在被远程控制"),
            (kIOPMAssertionTypePreventUserIdleDisplaySleep, "guang's 远程正在被远程控制")
        ] {
            var id: IOPMAssertionID = 0
            let r = IOPMAssertionCreateWithName(type as CFString, IOPMAssertionLevel(kIOPMAssertionLevelOn), reason as CFString, &id)
            if r == kIOReturnSuccess { created.append(id) }
        }
        stateLock.lock()
        sleepAssertions = created
        stateLock.unlock()
        dlog("sleep assertions on count=\(created.count)")
    }

    private func endSleepAssertions() {
        stateLock.lock()
        let ids = sleepAssertions
        sleepAssertions = []
        stateLock.unlock()
        for id in ids {
            IOPMAssertionRelease(id)
        }
        if !ids.isEmpty { dlog("sleep assertions off") }
    }

    // MARK: - Start / stop

    func start() -> Bool {
        var fds: [Int32] = []
        for offset in UInt16(0)...UInt16(3) {
            guard let f = SocketUtil.listenTCP(port: portBase + offset) else {
                for x in fds { close(x) }
                return false
            }
            fds.append(f)
        }
        listenFDs = fds
        started = true
        startAcceptLoop(fd: fds[0], kind: "control")
        startAcceptLoop(fd: fds[1], kind: "video")
        startAcceptLoop(fd: fds[2], kind: "files")
        startAcceptLoop(fd: fds[3], kind: "audio")
        discovery = DiscoveryService(portBase: portBase, hostId: deviceStore.hostId, name: deviceStore.hostName)
        _ = discovery?.start()
        clipboard.onChange = { [weak self] msg in self?.sendControl(msg) }
        clipboard.start()
        refreshDisplays {}
        return true
    }

    func stop() {
        discovery?.stop()
        capture.stop()
        micPlayer.stop()
        let s: Session?
        stateLock.lock()
        s = session
        session = nil
        stateLock.unlock()
        if let s = s {
            s.input.releaseAll()
            s.channel.shutdown()
            s.shutdownAux()
        }
        let old = sink.resetStream()
        if old >= 0 { close(old) }
        let oldA = audioSink.resetStream()
        if oldA >= 0 { close(oldA) }
        for f in listenFDs { close(f) }
        listenFDs = []
        endSleepAssertions()
    }

    // 菜单栏「断开当前连接」：先发 bye 通知客户端（客户端据此停止自动重连），再关闭控制通道
    func disconnectCurrent() {
        stateLock.lock()
        let s = session
        stateLock.unlock()
        guard let s = s else { return }
        _ = s.channel.sendJSON(["t": "bye", "reason": "host-disconnect"])
        s.input.releaseAll()
        s.channel.shutdown()
        s.shutdownAux()
        DispatchQueue.main.async { self.onStateChange?() }
    }

    // MARK: - Displays & config

    static func fetchDisplaysAsync() async -> [DisplayInfo] {
        var list: [DisplayInfo] = []
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            for (idx, d) in content.displays.enumerated() {
                let f = d.frame
                let pw = max(Int(f.width), CGDisplayPixelsWide(d.displayID))
                let ph = max(Int(f.height), CGDisplayPixelsHigh(d.displayID))
                list.append(DisplayInfo(id: d.displayID, name: "显示器 \(idx + 1)", frame: f, pixelWidth: pw, pixelHeight: ph, isMain: d.displayID == CGMainDisplayID()))
            }
            dlog("fetchDisplays ok count=\(list.count)")
        } catch {
            dlog("fetchDisplays error: \(error.localizedDescription)")
        }
        return list
    }

    func refreshDisplays(completion: @escaping () -> Void) {
        Task {
            let list = await Self.fetchDisplaysAsync()
            DispatchQueue.main.async {
                if !list.isEmpty {
                    self.stateLock.lock()
                    self.displays = list
                    self.stateLock.unlock()
                }
                completion()
                self.onStateChange?()
            }
        }
    }

    // 同步获取显示器列表（用于连接时列表仍为空的情况，例如刚启动或权限刚授予）
    private func fetchDisplaysSync() -> [DisplayInfo] {
        let sem = DispatchSemaphore(value: 0)
        var result: [DisplayInfo] = []
        Task {
            result = await Self.fetchDisplaysAsync()
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + 3.0)
        return result
    }

    private func currentDisplays() -> [DisplayInfo] {
        stateLock.lock()
        defer { stateLock.unlock() }
        return displays
    }

    // quality: low(省流 960/15fps) / smooth(流畅 1280/20fps) / balanced(均衡 1600/30fps)
    //          hd(高清 1920/30fps) / native(原画按窗口) / full(原画全分辨率)
    // fitW/fitH: 客户端画面区域的物理像素尺寸；除 full 外都按窗口缩小，避免白解码大画面
    private func makeConfig(for d: DisplayInfo, quality: String, fitW: Int?, fitH: Int?) -> CaptureEngine.Config {
        let nw = max(2, d.pixelWidth)
        let nh = max(2, d.pixelHeight)
        var scale = 1.0
        var fps = 30
        var capBitrate = 24_000_000
        switch quality {
        case "low":
            scale = min(1.0, 960.0 / Double(max(nw, nh)))
            fps = 15
            capBitrate = 2_500_000
        case "smooth":
            scale = min(1.0, 1280.0 / Double(max(nw, nh)))
            fps = 20
            capBitrate = 4_000_000
        case "balanced":
            scale = min(1.0, 1600.0 / Double(max(nw, nh)))
            fps = 30
            capBitrate = 8_000_000
        case "hd":
            scale = min(1.0, 1920.0 / Double(max(nw, nh)))
            fps = 30
            capBitrate = 12_000_000
        case "full":
            scale = 1.0
            fps = 30
            capBitrate = 24_000_000
        default:
            scale = 1.0
            fps = 30
            capBitrate = 24_000_000
        }
        if quality != "full", let fw = fitW, let fh = fitH, fw > 0, fh > 0 {
            let fitScale = min(Double(fw) / Double(nw), Double(fh) / Double(nh))
            scale = min(scale, fitScale)
        }
        var w = Int((Double(nw) * scale).rounded()) & ~1
        var h = Int((Double(nh) * scale).rounded()) & ~1
        w = max(2, min(w, nw & ~1))
        h = max(2, min(h, nh & ~1))
        var bitrate = capBitrate
        if quality != "full" {
            // 码率随帧率缩放（约 0.18 bit/像素/帧），低画质下更省带宽与解码
            let target = Int(Double(w * h) * Double(fps) * 0.18)
            bitrate = min(capBitrate, max(1_000_000, target))
        }
        return CaptureEngine.Config(displayID: d.id, pixelWidth: w, pixelHeight: h, fps: fps, bitrate: bitrate, frame: d.frame)
    }

    // MARK: - Control channel

    private func sendControl(_ msg: [String: Any]) {
        stateLock.lock()
        let s = session
        stateLock.unlock()
        guard let s = s else { return }
        _ = s.channel.sendJSON(msg)
    }

    private func startAcceptLoop(fd: Int32, kind: String) {
        let t = Thread { [weak self] in
            while true {
                guard let accepted = SocketUtil.acceptOne(listenFD: fd) else {
                    if errno == EINTR { continue }
                    break
                }
                let cfd = accepted.fd
                let ip = accepted.ip
                guard let self = self else { close(cfd); break }
                let th = Thread { [weak self] in
                    guard let self = self else { close(cfd); return }
                    switch kind {
                    case "control": self.handleControl(fd: cfd, ip: ip)
                    case "video": self.handleVideo(fd: cfd)
                    case "audio": self.handleAudio(fd: cfd)
                    default: self.handleFiles(fd: cfd)
                    }
                }
                th.name = "mcr.\(kind)"
                th.start()
            }
        }
        t.name = "mcr.accept.\(kind)"
        t.start()
    }

    private enum AuthResult {
        case ok(secret: Data?, clientId: String?, paired: Bool)
        case fail(reason: String)
    }

    // 认证：
    // 1) 关闭「每次连接需确认」→ 直接放行
    // 2) 已配对设备：hello 里带 HMAC(secret, clientNonce||hostNonce) 证明，直接放行（双向验证）
    // 3) 新设备：两端各自由握手密钥派生 6 位 SAS 数字并比对，双端确认后配对并下发 secret
    private func authenticate(channel: SecureChannel, fd: Int32, helloObj: [String: Any], clientName cleanName: String, ip: String, sessionBytes: Data, nonces: Data) -> AuthResult {
        // 协议 v3 起配对改为 SAS 比对、辅助通道改为挑战应答，旧客户端不再兼容
        if (helloObj["version"] as? Int ?? 0) < 3 {
            dlog("auth: client protocol version too old")
            return .fail(reason: "version")
        }
        let clientName = cleanName
        let devHex = (helloObj["device"] as? String) ?? ""
        let proof = (helloObj["proof"] as? String) ?? ""
        stateLock.lock()
        let auto = autoApprove
        stateLock.unlock()
        if auto {
            return .ok(secret: nil, clientId: devHex.isEmpty ? nil : devHex, paired: false)
        }
        if !devHex.isEmpty, let stored = deviceStore.secret(for: devHex), !proof.isEmpty {
            let expect = hmacHex(key: stored, data: Data("mcr-client-v1".utf8) + nonces)
            if constantTimeEquals(Data(expect.utf8), Data(proof.utf8)) {
                deviceStore.touch(clientId: devHex, name: clientName)
                dlog("auth: trusted device \(devHex)")
                return .ok(secret: stored, clientId: devHex, paired: false)
            }
            dlog("auth: proof mismatch for device \(devHex)")
        }

        stateLock.lock()
        if pairingActive || (pairCooldownUntil[ip] ?? .distantPast) > Date() {
            stateLock.unlock()
            return .fail(reason: "pair-busy")
        }
        pairingActive = true
        stateLock.unlock()
        defer {
            stateLock.lock()
            pairingActive = false
            let now = Date()
            pairCooldownUntil = pairCooldownUntil.filter { $0.value > now }
            pairCooldownUntil[ip] = now.addingTimeInterval(3)
            stateLock.unlock()
        }

        let sas = pairSAS(sessionBytes: sessionBytes, salt: nonces)
        let prompt = PairingPrompt(sas: sas, clientName: clientName, ip: ip)
        prompt.show()
        // 默认日志不记录 SAS；自动化测试显式设 MCR_TEST_PAIR_CODE_LOG=1 才输出（仍需 MCR_DEBUG=1）
        if ProcessInfo.processInfo.environment["MCR_TEST_PAIR_CODE_LOG"] == "1" {
            dlog("auth: pairing required client=\(cleanName) ip=\(ip) dev=\(devHex) sas=\(sas)")
        } else {
            dlog("auth: pairing required client=\(cleanName) ip=\(ip) dev=\(devHex)")
        }
        defer { prompt.close() }
        // 仅自动化测试用：跳过本机人工点「允许连接」，仍要求客户端发 pair_confirm
        let autoAllow = ProcessInfo.processInfo.environment["MCR_TEST_AUTO_ALLOW_PAIRING"] == "1"
        guard channel.sendJSON(["t": "pair", "need": true, "v": 3]) else { return .fail(reason: "denied") }
        var clientConfirmed = false
        while true {
            if prompt.isCancelled() { return .fail(reason: "denied") }
            if prompt.isExpired() { return .fail(reason: "pair-timeout") }
            if clientConfirmed && (autoAllow || prompt.isAllowed()) {
                let clientId = devHex.isEmpty ? hexEncode(randomBytes(8)) : devHex
                let secret = randomBytes(32)
                deviceStore.remember(clientId: clientId, name: clientName, secret: secret)
                dlog("auth: pair ok clientId=\(clientId)")
                DispatchQueue.main.async { self.onStateChange?() }
                return .ok(secret: secret, clientId: clientId, paired: true)
            }
            if !SocketUtil.waitReadable(fd: fd, timeoutMs: 200) { continue }
            guard let data = channel.recvPlain() else { return .fail(reason: "denied") }
            guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any], let t = obj["t"] as? String else { continue }
            switch t {
            case "pair_confirm":
                clientConfirmed = true
            case "pair_cancel", "bye":
                return .fail(reason: "denied")
            default:
                break
            }
        }
    }

    private func handleControl(fd: Int32, ip: String) {
        defer { close(fd) }
        guard let head = SocketUtil.readExact(fd: fd, n: 4), head == Data("MCR2".utf8) else { return }
        guard let rest = SocketUtil.readExact(fd: fd, n: 48) else { return }
        // rest = clientPub(32) + clientNonce(16)
        let clientPub = rest.subdata(in: 0..<32)
        let clientNonce = rest.subdata(in: 32..<48)

        let hostPriv = Curve25519.KeyAgreement.PrivateKey()
        let hostPub = hostPriv.publicKey.rawRepresentation
        let hostNonce = randomBytes(16)
        let hostDeviceId = hexDecode(deviceStore.hostId) ?? randomBytes(16)
        guard SocketUtil.writeAll(fd: fd, data: Data("MCS2".utf8) + hostPub + hostNonce + hostDeviceId) else { return }

        let shared: SharedSecret
        do {
            let peerKey = try Curve25519.KeyAgreement.PublicKey(rawRepresentation: clientPub)
            shared = try hostPriv.sharedSecretFromKeyAgreement(with: peerKey)
        } catch {
            return
        }
        let salt = clientNonce + hostNonce
        let sessionKey = shared.hkdfDerivedSymmetricKey(using: SHA256.self, salt: salt, sharedInfo: Data("mcode-remote-v1".utf8), outputByteCount: 64)
        let sessionBytes = sessionKey.withUnsafeBytes { Data($0) }
        let c2h = sessionBytes.subdata(in: 0..<32)
        let h2c = sessionBytes.subdata(in: 32..<64)
        let channel = SecureChannel(fd: fd, sendKey: h2c, recvKey: c2h)

        guard let first = channel.recvPlain(),
              let helloObj = (try? JSONSerialization.jsonObject(with: first)) as? [String: Any],
              (helloObj["t"] as? String) == "hello" else { return }
        let clientName = (helloObj["name"] as? String) ?? "Windows 电脑"
        let cleanName = String(clientName.prefix(64))

        stateLock.lock()
        let busy = session != nil
        stateLock.unlock()
        if busy {
            _ = channel.sendJSON(["t": "welcome", "ok": false, "reason": "busy"])
            return
        }

        let auth = authenticate(channel: channel, fd: fd, helloObj: helloObj, clientName: cleanName, ip: ip, sessionBytes: sessionBytes, nonces: salt)
        let secret: Data?
        let clientDeviceId: String?
        let paired: Bool
        switch auth {
        case .fail(let reason):
            dlog("auth failed reason=\(reason) ip=\(ip)")
            _ = channel.sendJSON(["t": "welcome", "ok": false, "reason": reason])
            return
        case .ok(let s, let cid, let p):
            secret = s
            clientDeviceId = cid
            paired = p
        }

        stateLock.lock()
        let busy2 = session != nil
        stateLock.unlock()
        if busy2 {
            _ = channel.sendJSON(["t": "welcome", "ok": false, "reason": "busy"])
            return
        }

        var displaysCopy = currentDisplays()
        if displaysCopy.isEmpty {
            displaysCopy = fetchDisplaysSync()
            if !displaysCopy.isEmpty {
                stateLock.lock()
                displays = displaysCopy
                stateLock.unlock()
            }
        }
        guard !displaysCopy.isEmpty else {
            dlog("rejecting: no displays available (screenRecording=\(CGPreflightScreenCaptureAccess()))")
            _ = channel.sendJSON(["t": "welcome", "ok": false, "reason": "no-display"])
            return
        }
        let chosen = displaysCopy.first(where: { $0.isMain }) ?? displaysCopy[0]
        let quality = (helloObj["quality"] as? String) ?? "native"
        var fitW: Int? = nil
        var fitH: Int? = nil
        if let fitArr = helloObj["fit"] as? [Any], fitArr.count == 2 {
            fitW = (fitArr[0] as? NSNumber)?.intValue
            fitH = (fitArr[1] as? NSNumber)?.intValue
        }
        let cfg = makeConfig(for: chosen, quality: quality, fitW: fitW, fitH: fitH)
        let videoKey = deriveKey(ikm: sessionBytes, salt: salt, info: "video-h2c")
        let h2fKey = deriveKey(ikm: sessionBytes, salt: salt, info: "file-h2c")
        let c2fKey = deriveKey(ikm: sessionBytes, salt: salt, info: "file-c2h")
        let audioSendKey = deriveKey(ikm: sessionBytes, salt: salt, info: "audio-h2c")
        let audioRecvKey = deriveKey(ikm: sessionBytes, salt: salt, info: "audio-c2h")
        // 辅助通道挑战应答密钥：每个会话独立派生，不再下发可重放的明文 token
        let videoAuthKey = deriveKey(ikm: sessionBytes, salt: salt, info: "video-auth")
        let audioAuthKey = deriveKey(ikm: sessionBytes, salt: salt, info: "audio-auth")
        let fileAuthKey = deriveKey(ikm: sessionBytes, salt: salt, info: "file-auth")

        let sess = Session(channel: channel, clientName: cleanName, clientDeviceId: clientDeviceId, peerIP: ip, videoAuthKey: videoAuthKey, audioAuthKey: audioAuthKey, fileAuthKey: fileAuthKey, sessionBytes: sessionBytes, salt: salt, videoKey: videoKey, h2fKey: h2fKey, c2fKey: c2fKey, audioSendKey: audioSendKey, audioRecvKey: audioRecvKey, displays: displaysCopy, displayID: chosen.id)
        sess.input.setDisplayFrame(chosen.frame)
        if let km = helloObj["keymap"] {
            sess.input.setKeyMap(km)
            dlog("keymap applied from hello")
        }

        var displaysJSON: [[String: Any]] = []
        for (i, d) in displaysCopy.enumerated() {
            displaysJSON.append(["index": i, "name": d.name, "width": d.pixelWidth, "height": d.pixelHeight, "main": d.isMain])
        }
        var welcome: [String: Any] = [
            "t": "welcome",
            "ok": true,
            "displays": displaysJSON,
            "video": ["w": cfg.pixelWidth, "h": cfg.pixelHeight, "fps": cfg.fps],
            "clipboard": clipboard.enabled,
            "accessibility": AXIsProcessTrusted(),
            "portBase": Int(portBase),
            "device": deviceStore.hostId,
            "name": deviceStore.hostName,
            "audio": ["rate": 48000, "ch": 2, "bits": 16],
            "paired": paired
        ]
        if let secret = secret {
            welcome["host_proof"] = hmacHex(key: secret, data: Data("mcr-host-v1".utf8) + salt)
            if paired {
                welcome["pair_secret"] = hexEncode(secret)
            }
        }
        // 先原子认领会话槽并重置辅助流，再发 welcome：
        // 客户端收到 welcome 后会立刻连 video/audio/files，若此时 session 还没装上，辅助连接会被拒。
        stateLock.lock()
        if session != nil {
            stateLock.unlock()
            _ = channel.sendJSON(["t": "welcome", "ok": false, "reason": "busy"])
            return
        }
        session = sess
        stateLock.unlock()

        let oldFD = sink.resetStream()
        if oldFD >= 0 { close(oldFD) }
        let oldAFD = audioSink.resetStream()
        if oldAFD >= 0 { close(oldAFD) }
        sink.setKey(videoKey)
        clipboard.resetBaseline()

        guard channel.sendJSON(welcome) else {
            stateLock.lock()
            if session === sess { session = nil }
            stateLock.unlock()
            return
        }
        beginSleepAssertions()

        dlog("session accepted name=\(cleanName) ip=\(ip) cfg=\(cfg.pixelWidth)x\(cfg.pixelHeight)@\(cfg.bitrate) audioCap=\(audioSink.hasListener)")
        capture.start(config: cfg) { [weak self] err in
            if let err = err {
                dlog("capture start failed: \(err.localizedDescription)")
                self?.sendControl(["t": "error", "msg": "屏幕捕获启动失败：\(err.localizedDescription)"])
            } else {
                dlog("capture start completed OK")
            }
        }
        DispatchQueue.main.async { self.onStateChange?() }

        recvLoop: while let data = channel.recvPlain() {
            guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any], let t = obj["t"] as? String else { continue }
            switch t {
            case "mm":
                sess.input.move(nx: obj["x"] as? Double ?? 0, ny: obj["y"] as? Double ?? 0)
            case "mb":
                sess.input.button(
                    nx: obj["x"] as? Double ?? 0,
                    ny: obj["y"] as? Double ?? 0,
                    buttonName: obj["b"] as? String ?? "l",
                    down: obj["down"] as? Bool ?? false,
                    clicks: obj["clicks"] as? Int ?? 1
                )
            case "scroll":
                sess.input.scroll(
                    dx: obj["dx"] as? Double ?? 0,
                    dy: obj["dy"] as? Double ?? 0,
                    nx: obj["x"] as? Double ?? 0,
                    ny: obj["y"] as? Double ?? 0,
                    pixels: obj["px"] as? Bool ?? false
                )
            case "key":
                sess.input.key(qtKey: obj["key"] as? Int ?? 0, down: (obj["action"] as? String) == "down", mods: obj["mods"] as? [String] ?? [])
            case "text":
                sess.input.insertText(obj["text"] as? String ?? "")
            case "clipboard":
                if (obj["kind"] as? String) == "text", let text = obj["text"] as? String {
                    clipboard.applyRemoteText(text)
                }
            case "keymap":
                sess.input.setKeyMap(obj["keymap"])
                dlog("keymap updated")
            case "video_config":
                var fw: Int? = nil
                var fh: Int? = nil
                if let fitArr = obj["fit"] as? [Any], fitArr.count == 2 {
                    fw = (fitArr[0] as? NSNumber)?.intValue
                    fh = (fitArr[1] as? NSNumber)?.intValue
                }
                handleVideoConfig(sess: sess, quality: obj["quality"] as? String ?? "native", displayIndex: obj["display"] as? Int, fitW: fw, fitH: fh)
            case "ping":
                let ts = obj["ts"] as? Double ?? 0
                _ = channel.sendJSON(["t": "pong", "ts": ts])
            case "share_text":
                let text = obj["text"] as? String ?? ""
                let id = (obj["id"] as? String) ?? UUID().uuidString.replacingOccurrences(of: "-", with: "")
                let ts = (obj["ts"] as? Double) ?? Date().timeIntervalSince1970
                if !text.isEmpty && text.utf8.count <= 2 * 1024 * 1024 {
                    _ = shareStore.addText(direction: "in", peer: cleanName, text: text, id: id, ts: ts, status: "delivered")
                    _ = channel.sendJSON(["t": "share_ack", "id": id, "ok": true])
                } else {
                    _ = channel.sendJSON(["t": "share_ack", "id": id, "ok": false, "msg": "文字为空或过长"])
                }
            case "share_ack":
                if let id = obj["id"] as? String {
                    let ok = (obj["ok"] as? Bool) ?? false
                    shareStore.updateStatus(id: id, status: ok ? "delivered" : "failed")
                }
            case "bye":
                break recvLoop
            default:
                break
            }
        }

        dlog("session recv loop ended, cleaning up")
        sess.input.releaseAll()
        sess.shutdownAux()
        stateLock.lock()
        if session === sess { session = nil }
        stateLock.unlock()
        let old = sink.resetStream()
        if old >= 0 { close(old) }
        let oldA = audioSink.resetStream()
        if oldA >= 0 { close(oldA) }
        // 关闭后若有已连接的音频/文件辅助连接仍挂着，上面的 shutdownAux 已让其读循环退出
        capture.stop()
        micPlayer.stop()
        endSleepAssertions()
        DispatchQueue.main.async { self.onStateChange?() }
    }

    private func handleVideoConfig(sess: Session, quality: String, displayIndex: Int?, fitW: Int?, fitH: Int?) {
        let list = sess.displays
        var target: DisplayInfo? = nil
        if let idx = displayIndex, idx >= 0, idx < list.count {
            target = list[idx]
        } else {
            target = list.first(where: { $0.id == sess.displayID }) ?? list.first
        }
        guard let d = target else {
            _ = sess.channel.sendJSON(["t": "error", "msg": "找不到显示器"])
            return
        }
        let cfg = makeConfig(for: d, quality: quality, fitW: fitW, fitH: fitH)
        let cur = capture.currentConfig
        if let c = cur, c.pixelWidth == cfg.pixelWidth, c.pixelHeight == cfg.pixelHeight, c.bitrate == cfg.bitrate, c.fps == cfg.fps, c.displayID == cfg.displayID {
            dlog("video_config unchanged \(cfg.pixelWidth)x\(cfg.pixelHeight)@\(cfg.fps)fps/\(cfg.bitrate), skip restart")
            return
        }
        sess.input.setDisplayFrame(d.frame)
        sess.displayID = d.id
        // 先关闭旧视频流，再通知客户端重建连接，避免 resetStream 误关刚接入的新连接
        let old = sink.resetStream()
        if old >= 0 { close(old) }
        _ = sess.channel.sendJSON(["t": "video", "w": cfg.pixelWidth, "h": cfg.pixelHeight, "fps": cfg.fps])
        dlog("video_config \(cfg.pixelWidth)x\(cfg.pixelHeight)@\(cfg.fps)fps/\(cfg.bitrate) q=\(quality)")
        capture.start(config: cfg) { [weak self] err in
            if let err = err {
                self?.sendControl(["t": "error", "msg": "切换画面失败：\(err.localizedDescription)"])
            }
        }
    }

    // MARK: - Aux channel auth

    private func isCurrentSession(_ s: Session) -> Bool {
        stateLock.lock()
        defer { stateLock.unlock() }
        return session === s
    }

    /// 带总时限的定长读取：即使对端只发了半截数据也不会无限阻塞线程。
    private func readExactTimed(fd: Int32, n: Int, timeoutMs: Int32) -> Data? {
        if n <= 0 { return Data() }
        var out = Data(count: n)
        var got = 0
        let deadline = Date().addingTimeInterval(Double(timeoutMs) / 1000.0)
        let ok: Bool = out.withUnsafeMutableBytes { (buf: UnsafeMutableRawBufferPointer) -> Bool in
            guard let base = buf.baseAddress else { return false }
            while got < n {
                let remain = Int(deadline.timeIntervalSinceNow * 1000)
                if remain <= 0 { return false }
                if !SocketUtil.waitReadable(fd: fd, timeoutMs: Int32(min(remain, 200))) { continue }
                let r = recv(fd, base + got, n - got, 0)
                if r > 0 {
                    got += r
                } else if r == 0 {
                    return false
                } else if errno == EINTR {
                    continue
                } else {
                    return false
                }
            }
            return true
        }
        return ok ? out : nil
    }

    /// 辅助通道挑战应答：客户端 magic+clientNonce(16) → 被控端 connSalt(16) →
    /// 客户端 HMAC(authKey, magic+clientNonce+connSalt) → 被控端校验后回 HMAC(authKey, magic+connSalt+clientNonce)。
    /// 成功返回 connSalt；任何一步失败返回 nil（调用方负责关闭 fd）。
    private func auxHandshake(fd: Int32, magic: Data, authKey: Data) -> Data? {
        guard let hdr = readExactTimed(fd: fd, n: 20, timeoutMs: 5000), hdr.prefix(4) == magic else { return nil }
        let clientNonce = hdr.subdata(in: 4..<20)
        let connSalt = randomBytes(16)
        guard SocketUtil.writeAll(fd: fd, data: connSalt) else { return nil }
        guard let clientMac = readExactTimed(fd: fd, n: 32, timeoutMs: 5000) else { return nil }
        let expectClient = hmacSHA256(key: authKey, data: magic + clientNonce + connSalt)
        guard constantTimeEquals(clientMac, expectClient) else { return nil }
        let hostMac = hmacSHA256(key: authKey, data: magic + connSalt + clientNonce)
        guard SocketUtil.writeAll(fd: fd, data: hostMac) else { return nil }
        return connSalt
    }

    // MARK: - Video channel

    private func handleVideo(fd: Int32) {
        stateLock.lock()
        let s = session
        stateLock.unlock()
        guard let s = s else {
            dlog("video reject: no active session")
            close(fd)
            return
        }
        // 每条视频连接派生独立密钥，计数器从 0 开始也不会与旧连接重复 nonce
        guard let connSalt = auxHandshake(fd: fd, magic: Data("MCV1".utf8), authKey: s.videoAuthKey), isCurrentSession(s) else {
            dlog("video reject: aux handshake failed or session changed")
            close(fd)
            return
        }
        dlog("video attach")
        // 发送缓冲不宜过大：配合背压丢帧，避免内核里积压过多旧帧造成画面延迟
        SocketUtil.setSendBuffer(fd: fd, size: 512 * 1024)
        let connKey = deriveKey(ikm: s.videoKey, salt: connSalt, info: "video-conn")
        let old = sink.attach(fd: fd, key: connKey)
        if old >= 0 && old != fd { close(old) }
    }

    // MARK: - Audio channel（双向：Mac 系统声音 → 客户端；客户端麦克风 → Mac 播放）

    private func handleAudio(fd: Int32) {
        defer { close(fd) }
        stateLock.lock()
        let s = session
        stateLock.unlock()
        guard let s = s else { return }
        guard let connSalt = auxHandshake(fd: fd, magic: Data("MCA1".utf8), authKey: s.audioAuthKey), isCurrentSession(s) else { return }
        let h2c = deriveKey(ikm: s.audioSendKey, salt: connSalt, info: "audio-h2c-conn")
        let c2h = deriveKey(ikm: s.audioRecvKey, salt: connSalt, info: "audio-c2h-conn")
        let ch = SecureChannel(fd: fd, sendKey: h2c, recvKey: c2h)
        s.addAuxFD(fd)
        defer {
            s.removeAuxFD(fd)
            let old = audioSink.detach(fd: fd)
            if old >= 0 { close(old) }
        }
        let old = audioSink.attach(fd: fd, key: h2c)
        if old >= 0 && old != fd { close(old) }
        dlog("audio attach")
        while let pcm = ch.recvPlain() {
            if pcm.isEmpty { continue }
            micPlayer.play(pcm: pcm)
        }
        dlog("audio detach")
    }

    // MARK: - File channel

    private func sendJ(_ ch: SecureChannel, _ obj: [String: Any]) -> Bool {
        guard let d = try? JSONSerialization.data(withJSONObject: obj) else { return false }
        var p = Data([0x4A])
        p.append(d)
        return ch.sendPlain(p)
    }

    private func sendD(_ ch: SecureChannel, _ data: Data) -> Bool {
        var p = Data([0x44])
        p.reserveCapacity(1 + data.count)
        p.append(data)
        return ch.sendPlain(p)
    }

    private func sendChunks(_ ch: SecureChannel, _ data: Data) -> Bool {
        var off = 0
        let size = 256 * 1024
        while off < data.count {
            let end = min(off + size, data.count)
            if !sendD(ch, data.subdata(in: off..<end)) { return false }
            off = end
        }
        return true
    }

    private func handleFiles(fd: Int32) {
        defer { close(fd) }
        stateLock.lock()
        let s = session
        stateLock.unlock()
        guard let s = s else { return }
        guard let connSalt = auxHandshake(fd: fd, magic: Data("MCF1".utf8), authKey: s.fileAuthKey), isCurrentSession(s) else { return }
        let h2f = deriveKey(ikm: s.h2fKey, salt: connSalt, info: "file-h2c-conn")
        let c2f = deriveKey(ikm: s.c2fKey, salt: connSalt, info: "file-c2h-conn")
        let ch = SecureChannel(fd: fd, sendKey: h2f, recvKey: c2f)
        s.addAuxFD(fd)
        defer { s.removeAuxFD(fd) }
        while let plain = ch.recvPlain() {
            guard let first = plain.first else { break }
            if first == 0x4A {
                guard let obj = (try? JSONSerialization.jsonObject(with: Data(plain.dropFirst()))) as? [String: Any], let op = obj["op"] as? String else { continue }
                switch op {
                case "get":
                    if let id = obj["id"] as? String { handleDownload(channel: ch, offerID: id) }
                case "upload_begin":
                    handleUpload(channel: ch, begin: obj, peer: s.clientName)
                case "share_ack":
                    if let id = obj["id"] as? String {
                        let ok = (obj["ok"] as? Bool) ?? false
                        shareStore.updateStatus(id: id, status: ok ? "delivered" : "failed")
                    }
                default:
                    break
                }
            }
        }
    }

    private func handleDownload(channel: SecureChannel, offerID: String) {
        guard let offer = clipboard.offers.get(offerID) else {
            _ = sendJ(channel, ["op": "error", "id": offerID, "msg": "文件已过期，请重新复制"])
            return
        }
        if !sendJ(channel, ["op": "bundle_begin", "id": offerID, "kind": offer.kind]) { return }
        if offer.kind == "image" {
            guard let url = offer.paths.first, let data = try? Data(contentsOf: url) else {
                _ = sendJ(channel, ["op": "bundle_end"])
                return
            }
            let name = "clipboard-\(Int(Date().timeIntervalSince1970 * 1000)).png"
            if !sendJ(channel, ["op": "entry", "path": name, "size": data.count]) { return }
            if !sendChunks(channel, data) { return }
            if !sendJ(channel, ["op": "entry_end"]) { return }
            _ = sendJ(channel, ["op": "bundle_end"])
            return
        }
        let files = collectFiles(roots: offer.paths)
        for f in files {
            guard let fh = try? FileHandle(forReadingFrom: f.url) else {
                _ = sendJ(channel, ["op": "entry_error", "path": f.rel, "msg": "无法读取"])
                continue
            }
            defer { try? fh.close() }
            guard sendJ(channel, ["op": "entry", "path": f.rel, "size": f.size]) else { return }
            while true {
                do {
                    guard let c = try fh.read(upToCount: 256 * 1024), !c.isEmpty else { break }
                    if !sendD(channel, c) { return }
                } catch {
                    break
                }
            }
            if !sendJ(channel, ["op": "entry_end"]) { return }
        }
        _ = sendJ(channel, ["op": "bundle_end"])
    }

    private func sanitizeRelPath(_ rel: String) -> String? {
        let parts = rel.replacingOccurrences(of: "\\", with: "/").split(separator: "/").map(String.init)
        var clean: [String] = []
        for p in parts {
            if p.isEmpty || p == "." { continue }
            if p == ".." { return nil }
            if p.utf8.count > 240 { return nil }
            clean.append(p)
        }
        if clean.isEmpty { return nil }
        let joined = clean.joined(separator: "/")
        if joined.utf8.count > 900 { return nil }
        return joined
    }

    private func handleUpload(channel: SecureChannel, begin: [String: Any], peer: String) {
        let kind = begin["kind"] as? String ?? "files"
        let isShare = kind == "share"
        let destDir: URL
        if isShare {
            destDir = shareStore.filesDir
            try? FileManager.default.createDirectory(at: destDir, withIntermediateDirectories: true)
        } else {
            destDir = clipboard.uploadsDir.appendingPathComponent(UUID().uuidString)
            do {
                try FileManager.default.createDirectory(at: destDir, withIntermediateDirectories: true)
            } catch {
                _ = sendJ(channel, ["op": "upload_ack", "ok": false, "msg": "无法创建目录"])
                return
            }
        }
        var fileURLs: [URL] = []
        var failed: String? = nil
        var uploadEnded = false
        // 资源配额：防止已配对客户端（或异常上传）写满磁盘
        let maxUploadBytes: Int64 = 4 * 1024 * 1024 * 1024
        let maxUploadFiles = 5000
        let reserveBytes: Int64 = 256 * 1024 * 1024
        var totalDeclared: Int64 = 0
        var totalWritten: Int64 = 0
        var fileCount = 0
        let freeAtStart: Int64? = {
            let dir = isShare ? destDir : destDir.deletingLastPathComponent()
            return (try? dir.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey]))?.volumeAvailableCapacityForImportantUsage
        }()

        uploadLoop: while true {
            guard let plain = channel.recvPlain(), let first = plain.first else {
                failed = "连接中断"
                break
            }
            if first == 0x44 { continue }
            guard first == 0x4A,
                  let obj = (try? JSONSerialization.jsonObject(with: Data(plain.dropFirst()))) as? [String: Any],
                  let op = obj["op"] as? String else { continue }
            switch op {
            case "entry":
                let rel = obj["path"] as? String ?? "file"
                guard let relPath = sanitizeRelPath(rel) else {
                    failed = "非法文件名"
                    continue
                }
                let declaredNum = obj["size"] as? NSNumber
                let declared = declaredNum?.intValue ?? -1
                let declaredDouble = declaredNum?.doubleValue ?? -1
                fileCount += 1
                if declaredNum == nil || declaredDouble.isNaN || declaredDouble < 0 || declaredDouble > Double(maxUploadBytes)
                    || totalDeclared + Int64(declaredDouble) > maxUploadBytes {
                    failed = "超过单次上传上限（最多 4GB）"
                    break uploadLoop
                }
                if fileCount > maxUploadFiles {
                    failed = "文件数量超过上限（最多 \(maxUploadFiles) 个）"
                    break uploadLoop
                }
                if let free = freeAtStart, free - totalDeclared - Int64(declaredDouble) < reserveBytes {
                    failed = "被控端磁盘空间不足"
                    break uploadLoop
                }
                totalDeclared += Int64(declaredDouble)
                let outURL: URL
                if isShare {
                    let ns = relPath as NSString
                    let base = ns.lastPathComponent
                    let dirRel = ns.deletingLastPathComponent
                    var parent = destDir
                    if !dirRel.isEmpty {
                        guard let safeDir = sanitizeRelPath(dirRel) else {
                            failed = "非法文件名"
                            continue
                        }
                        parent = destDir.appendingPathComponent(safeDir, isDirectory: true)
                        try? FileManager.default.createDirectory(at: parent, withIntermediateDirectories: true)
                    }
                    outURL = ShareStore.uniqueURL(in: parent, name: base.isEmpty ? "file" : base)
                } else {
                    outURL = destDir.appendingPathComponent(relPath)
                    try? FileManager.default.createDirectory(at: outURL.deletingLastPathComponent(), withIntermediateDirectories: true)
                }
                let writeURL: URL
                if isShare {
                    writeURL = outURL.deletingLastPathComponent().appendingPathComponent(".part-" + UUID().uuidString)
                } else {
                    writeURL = outURL
                }
                guard FileManager.default.createFile(atPath: writeURL.path, contents: nil) else {
                    failed = "无法写入文件"
                    continue
                }
                let fh: FileHandle
                do {
                    fh = try FileHandle(forWritingTo: writeURL)
                } catch {
                    failed = "无法写入文件"
                    try? FileManager.default.removeItem(at: writeURL)
                    continue
                }
                var written = 0
                entryLoop: while true {
                    guard let p2 = channel.recvPlain(), let f2 = p2.first else {
                        failed = "连接中断"
                        try? fh.close()
                        if isShare { try? FileManager.default.removeItem(at: writeURL) }
                        break uploadLoop
                    }
                    if f2 == 0x44 {
                        let chunk = p2.dropFirst()
                        if totalWritten + Int64(chunk.count) > maxUploadBytes {
                            failed = "超过单次上传上限（最多 4GB）"
                            try? fh.close()
                            if isShare { try? FileManager.default.removeItem(at: writeURL) }
                            break uploadLoop
                        }
                        do {
                            try fh.write(contentsOf: chunk)
                            written += chunk.count
                            totalWritten += Int64(chunk.count)
                        } catch {
                            failed = "写入失败"
                            try? fh.close()
                            if isShare { try? FileManager.default.removeItem(at: writeURL) }
                            break uploadLoop
                        }
                    } else if f2 == 0x4A {
                        if let o2 = (try? JSONSerialization.jsonObject(with: Data(p2.dropFirst()))) as? [String: Any],
                           (o2["op"] as? String) == "entry_end" {
                            break entryLoop
                        }
                    }
                }
                try? fh.close()
                if isShare {
                    if failed != nil { break uploadLoop }
                    if declared >= 0 && written != declared {
                        try? FileManager.default.removeItem(at: writeURL)
                        failed = "文件不完整：\(relPath)"
                        continue
                    }
                    do {
                        let finalURL = FileManager.default.fileExists(atPath: outURL.path)
                            ? ShareStore.uniqueURL(in: outURL.deletingLastPathComponent(), name: outURL.lastPathComponent)
                            : outURL
                        try FileManager.default.moveItem(at: writeURL, to: finalURL)
                        fileURLs.append(finalURL)
                    } catch {
                        try? FileManager.default.removeItem(at: writeURL)
                        failed = "保存文件失败"
                        continue
                    }
                } else {
                    fileURLs.append(outURL)
                }
            case "upload_end":
                uploadEnded = true
                break uploadLoop
            default:
                break
            }
        }

        if let failed = failed {
            // 先把客户端本次上传的剩余帧读掉再回复失败，避免直接断开导致客户端只看到「连接中断」收不到原因
            if !uploadEnded {
                var drained: Int64 = 0
                drainLoop: while true {
                    guard let plain = channel.recvPlain(), let first = plain.first else { break }
                    drained += Int64(plain.count)
                    if first == 0x4A,
                       let o = (try? JSONSerialization.jsonObject(with: Data(plain.dropFirst()))) as? [String: Any],
                       (o["op"] as? String) == "upload_end" {
                        break drainLoop
                    }
                    if drained > maxUploadBytes + 64 * 1024 * 1024 { break drainLoop }
                }
            }
            _ = sendJ(channel, ["op": "upload_ack", "ok": false, "msg": failed])
            return
        }
        if isShare {
            let names = fileURLs.map { $0.lastPathComponent }
            let entryID = (begin["id"] as? String) ?? UUID().uuidString.replacingOccurrences(of: "-", with: "")
            _ = shareStore.addFile(direction: "in", peer: peer, names: names, paths: fileURLs.map { $0.path }, id: entryID, ts: Date().timeIntervalSince1970, status: "delivered")
            _ = sendJ(channel, ["op": "upload_ack", "ok": true, "count": fileURLs.count, "names": names, "id": entryID])
            return
        }
        if kind == "image" {
            guard let imgURL = fileURLs.first, let png = try? Data(contentsOf: imgURL), !png.isEmpty else {
                _ = sendJ(channel, ["op": "upload_ack", "ok": false, "msg": "图片为空"])
                return
            }
            clipboard.applyRemoteImage(pngData: png)
        } else {
            var tops: [URL] = []
            var seen = Set<String>()
            let prefix = destDir.path + "/"
            for u in fileURLs {
                let rel = u.path.hasPrefix(prefix) ? String(u.path.dropFirst(prefix.count)) : u.lastPathComponent
                let top = rel.split(separator: "/").first.map(String.init) ?? rel
                if seen.insert(top).inserted {
                    tops.append(destDir.appendingPathComponent(top))
                }
            }
            clipboard.applyRemoteFiles(tops)
        }
        _ = sendJ(channel, ["op": "upload_ack", "ok": true, "count": fileURLs.count])
    }
}
