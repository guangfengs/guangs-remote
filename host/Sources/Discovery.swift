import Foundation

// 局域网 UDP 发现：回应 Windows 客户端的广播探测
final class DiscoveryService {
    let udpPort: UInt16
    let tcpPortBase: UInt16
    let hostId: String
    let name: String
    private var fd: Int32 = -1
    private var stopped = false
    private let lock = NSLock()

    init(portBase: UInt16, hostId: String, name: String) {
        self.udpPort = portBase &+ 99
        self.tcpPortBase = portBase
        self.hostId = hostId
        self.name = name
    }

    func start() -> Bool {
        guard let f = SocketUtil.udpBind(port: udpPort) else {
            dlog("discovery bind failed udp=\(udpPort)")
            return false
        }
        lock.lock()
        fd = f
        stopped = false
        lock.unlock()
        let t = Thread { [weak self] in
            guard let self = self else { return }
            while true {
                self.lock.lock()
                let stoppedNow = self.stopped
                self.lock.unlock()
                if stoppedNow { break }
                guard let pkt = SocketUtil.udpRecv(fd: f) else {
                    if errno == EINTR { continue }
                    break
                }
                guard let obj = (try? JSONSerialization.jsonObject(with: pkt.data)) as? [String: Any],
                      (obj["mcr"] as? String) == "discover" else { continue }
                let nonce = (obj["nonce"] as? String) ?? ""
                let ip = SocketUtil.localIP(forPeer: pkt.ip, port: pkt.port) ?? "127.0.0.1"
                let reply: [String: Any] = [
                    "mcr": "announce",
                    "v": 2,
                    "device": self.hostId,
                    "name": self.name,
                    "host": ProcessInfo.processInfo.hostName,
                    "port": Int(self.tcpPortBase),
                    "ip": ip,
                    "nonce": nonce
                ]
                guard let data = try? JSONSerialization.data(withJSONObject: reply) else { continue }
                _ = SocketUtil.udpSend(fd: f, data: data, ip: pkt.ip, port: pkt.port)
                dlog("discovery answered \(pkt.ip):\(pkt.port)")
            }
        }
        t.name = "mcr.discovery"
        t.start()
        dlog("discovery listening udp=\(udpPort) name=\(name) id=\(hostId)")
        return true
    }

    func stop() {
        lock.lock()
        stopped = true
        let f = fd
        fd = -1
        lock.unlock()
        if f >= 0 { close(f) }
    }
}
