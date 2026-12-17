import Foundation
import CryptoKit
import Security
import Darwin

// MARK: - Random / encoding / auth helpers

func randomBytes(_ n: Int) -> Data {
    var d = Data(count: n)
    _ = d.withUnsafeMutableBytes { (buf: UnsafeMutableRawBufferPointer) -> Int32 in
        guard let base = buf.baseAddress else { return -1 }
        return SecRandomCopyBytes(kSecRandomDefault, n, base)
    }
    return d
}

func hexEncode(_ d: Data) -> String {
    d.map { String(format: "%02x", $0) }.joined()
}

func hexDecode(_ s: String) -> Data? {
    let chars = Array(s)
    if chars.count % 2 != 0 { return nil }
    var out = Data(capacity: chars.count / 2)
    var i = 0
    while i < chars.count {
        guard let hi = chars[i].hexDigitValue, let lo = chars[i + 1].hexDigitValue else { return nil }
        out.append(UInt8((hi << 4) | lo))
        i += 2
    }
    return out
}

func constantTimeEquals(_ a: Data, _ b: Data) -> Bool {
    if a.count != b.count { return false }
    var diff: UInt8 = 0
    for i in 0..<a.count {
        diff |= a[a.startIndex + i] ^ b[b.startIndex + i]
    }
    return diff == 0
}

func hmacSHA256(key: Data, data: Data) -> Data {
    let mac = HMAC<SHA256>.authenticationCode(for: data, using: SymmetricKey(data: key))
    return Data(mac)
}

func hmacHex(key: Data, data: Data) -> String {
    hexEncode(hmacSHA256(key: key, data: data))
}

// MARK: - Socket helpers

enum SocketUtil {
    static func disableSigPipe(fd: Int32) {
        var one: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
    }

    static func setNoDelay(fd: Int32) {
        var one: Int32 = 1
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, socklen_t(MemoryLayout<Int32>.size))
    }

    static func setSendBuffer(fd: Int32, size: Int32) {
        var s = size
        setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &s, socklen_t(MemoryLayout<Int32>.size))
    }

    // 内核发送队列中尚未发出的字节数（用于视频/音频背压丢帧）
    static func sendQueueBytes(fd: Int32) -> Int {
        var outq: Int32 = 0
        var len = socklen_t(MemoryLayout<Int32>.size)
        if getsockopt(fd, SOL_SOCKET, SO_NWRITE, &outq, &len) != 0 { return 0 }
        return Int(max(0, outq))
    }

    static func waitReadable(fd: Int32, timeoutMs: Int32) -> Bool {
        while true {
            var pfd = pollfd(fd: fd, events: Int16(POLLIN), revents: 0)
            let r = poll(&pfd, 1, timeoutMs)
            if r > 0 { return true }
            if r == 0 { return false }
            if errno == EINTR { continue }
            return false
        }
    }

    static func readExact(fd: Int32, n: Int) -> Data? {
        if n <= 0 { return Data() }
        var data = Data(count: n)
        var got = 0
        let ok: Bool = data.withUnsafeMutableBytes { (buf: UnsafeMutableRawBufferPointer) -> Bool in
            guard let base = buf.baseAddress else { return false }
            while got < n {
                let r = recv(fd, base + got, n - got, 0)
                if r > 0 {
                    got += r
                } else if r < 0 && errno == EINTR {
                    continue
                } else {
                    return false
                }
            }
            return true
        }
        return ok ? data : nil
    }

    static func writeAll(fd: Int32, data: Data) -> Bool {
        if data.isEmpty { return true }
        var sent = 0
        let ok: Bool = data.withUnsafeBytes { (buf: UnsafeRawBufferPointer) -> Bool in
            guard let base = buf.baseAddress else { return false }
            while sent < buf.count {
                let r = send(fd, base + sent, buf.count - sent, 0)
                if r > 0 {
                    sent += r
                } else if r < 0 && errno == EINTR {
                    continue
                } else {
                    return false
                }
            }
            return true
        }
        return ok
    }

    static func listenTCP(port: UInt16) -> Int32? {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        if fd < 0 { return nil }
        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        addr.sin_addr = in_addr(s_addr: INADDR_ANY)
        let br = withUnsafePointer(to: &addr) { ptr -> Int32 in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                bind(fd, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        if br != 0 {
            close(fd)
            return nil
        }
        if listen(fd, 32) != 0 {
            close(fd)
            return nil
        }
        return fd
    }

    static func peerIP(fd: Int32) -> String {
        var addr = sockaddr_in()
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        let r = withUnsafeMutablePointer(to: &addr) { ptr -> Int32 in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                getpeername(fd, sa, &len)
            }
        }
        if r != 0 { return "?" }
        var buf = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
        var sinAddr = addr.sin_addr
        inet_ntop(AF_INET, &sinAddr, &buf, socklen_t(INET_ADDRSTRLEN))
        return String(cString: buf)
    }

    static func acceptOne(listenFD: Int32) -> (fd: Int32, ip: String)? {
        var addr = sockaddr_in()
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        let cfd = withUnsafeMutablePointer(to: &addr) { ptr -> Int32 in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                accept(listenFD, sa, &len)
            }
        }
        if cfd < 0 { return nil }
        disableSigPipe(fd: cfd)
        setNoDelay(fd: cfd)
        return (cfd, peerIP(fd: cfd))
    }

    // MARK: UDP (局域网自动发现)

    static func udpBind(port: UInt16) -> Int32? {
        let fd = socket(AF_INET, SOCK_DGRAM, 0)
        if fd < 0 { return nil }
        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(fd, SOL_SOCKET, SO_BROADCAST, &yes, socklen_t(MemoryLayout<Int32>.size))
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        addr.sin_addr = in_addr(s_addr: INADDR_ANY)
        let br = withUnsafePointer(to: &addr) { ptr -> Int32 in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                bind(fd, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        if br != 0 {
            close(fd)
            return nil
        }
        return fd
    }

    static func udpRecv(fd: Int32, bufSize: Int = 4096) -> (data: Data, ip: String, port: UInt16)? {
        var buf = [UInt8](repeating: 0, count: bufSize)
        var addr = sockaddr_in()
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        let n = withUnsafeMutablePointer(to: &addr) { ptr -> Int in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                recvfrom(fd, &buf, bufSize, 0, sa, &len)
            }
        }
        if n <= 0 { return nil }
        var sinAddr = addr.sin_addr
        var hbuf = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
        inet_ntop(AF_INET, &sinAddr, &hbuf, socklen_t(INET_ADDRSTRLEN))
        return (Data(buf[0..<n]), String(cString: hbuf), UInt16(bigEndian: addr.sin_port))
    }

    static func udpSend(fd: Int32, data: Data, ip: String, port: UInt16) -> Bool {
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        if inet_pton(AF_INET, ip, &addr.sin_addr) != 1 { return false }
        let r = data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) -> Int in
            withUnsafePointer(to: &addr) { ptr in
                ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                    sendto(fd, raw.baseAddress, raw.count, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
                }
            }
        }
        return r == data.count
    }

    // 本机在“通往 peer 的路由”上使用的源 IP（回复发现请求时告诉对方用哪个地址连回来）
    static func localIP(forPeer peer: String, port: UInt16) -> String? {
        let fd = socket(AF_INET, SOCK_DGRAM, 0)
        if fd < 0 { return nil }
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        if inet_pton(AF_INET, peer, &addr.sin_addr) != 1 { return nil }
        let cr = withUnsafePointer(to: &addr) { ptr -> Int32 in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                connect(fd, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        if cr != 0 { return nil }
        var local = sockaddr_in()
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        let gr = withUnsafeMutablePointer(to: &local) { ptr -> Int32 in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                getsockname(fd, sa, &len)
            }
        }
        if gr != 0 { return nil }
        var sinAddr = local.sin_addr
        var hbuf = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
        inet_ntop(AF_INET, &sinAddr, &hbuf, socklen_t(INET_ADDRSTRLEN))
        return String(cString: hbuf)
    }
}

// MARK: - Key derivation

func deriveKey(ikm: Data, salt: Data, info: String) -> Data {
    let key = HKDF<SHA256>.deriveKey(
        inputKeyMaterial: SymmetricKey(data: ikm),
        salt: salt,
        info: Data(info.utf8),
        outputByteCount: 32
    )
    return key.withUnsafeBytes { Data($0) }
}

// 由本次握手的会话密钥派生的 6 位短认证数字（SAS），与客户端 pair_sas 完全一致
func pairSAS(sessionBytes: Data, salt: Data) -> String {
    let raw = deriveKey(ikm: sessionBytes, salt: salt, info: "pair-sas")
    var n: UInt32 = 0
    for b in raw.prefix(4) { n = (n << 8) | UInt32(b) }
    return String(format: "%06d", Int(n % 1_000_000))
}

// MARK: - Encrypted framed channel (ChaCha20-Poly1305, counter nonces)

final class SecureChannel {
    let fd: Int32
    private let sendKey: SymmetricKey
    private let recvKey: SymmetricKey
    private var sendCounter: UInt64 = 0
    private var recvCounter: UInt64 = 0
    private let sendLock = NSLock()
    private let recvLock = NSLock()
    private let maxFrame = 32 * 1024 * 1024

    init(fd: Int32, sendKey: Data, recvKey: Data) {
        self.fd = fd
        self.sendKey = SymmetricKey(data: sendKey)
        self.recvKey = SymmetricKey(data: recvKey)
    }

    private static func nonceData(_ counter: UInt64) -> Data {
        var b = Data(count: 12)
        for i in 0..<8 {
            b[4 + i] = UInt8((counter >> (8 * UInt64(7 - i))) & 0xff)
        }
        return b
    }

    func sendPlain(_ plain: Data) -> Bool {
        sendLock.lock()
        defer { sendLock.unlock() }
        sendCounter += 1
        let nonceData = Self.nonceData(sendCounter)
        guard let nonce = try? ChaChaPoly.Nonce(data: nonceData),
              let sealed = try? ChaChaPoly.seal(plain, using: sendKey, nonce: nonce) else {
            return false
        }
        let ct = sealed.ciphertext + sealed.tag
        var frame = Data(capacity: 4 + ct.count)
        var len = UInt32(ct.count).bigEndian
        withUnsafeBytes(of: &len) { frame.append(contentsOf: $0) }
        frame.append(ct)
        return SocketUtil.writeAll(fd: fd, data: frame)
    }

    func sendJSON(_ obj: [String: Any]) -> Bool {
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: []) else { return false }
        return sendPlain(data)
    }

    func recvPlain() -> Data? {
        recvLock.lock()
        defer { recvLock.unlock() }
        guard let head = SocketUtil.readExact(fd: fd, n: 4) else { return nil }
        let len = head.withUnsafeBytes { (buf: UnsafeRawBufferPointer) -> Int in
            guard let base = buf.baseAddress else { return 0 }
            return Int(UInt32(bigEndian: base.loadUnaligned(as: UInt32.self)))
        }
        if len <= 16 || len > maxFrame { return nil }
        guard let ct = SocketUtil.readExact(fd: fd, n: len) else { return nil }
        recvCounter += 1
        let combined = Self.nonceData(recvCounter) + ct
        guard let box = try? ChaChaPoly.SealedBox(combined: combined),
              let plain = try? ChaChaPoly.open(box, using: recvKey) else {
            return nil
        }
        return plain
    }

    // 让阻塞在 recv 上的读线程立刻醒来（用于主动断开连接）
    func shutdown() {
        _ = Darwin.shutdown(fd, SHUT_RDWR)
    }
}
