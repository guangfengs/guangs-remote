import Foundation
import CryptoKit
import AVFoundation
import CoreMedia
import CoreAudio

// MARK: - 音频加密发送（Mac 系统声音 → Windows）

final class AudioSink {
    private let lock = NSLock()
    private var fd: Int32 = -1
    private var counter: UInt64 = 0
    private var key = SymmetricKey(data: Data(repeating: 0, count: 32))
    private(set) var framesSent = 0
    private var dropped = 0

    var hasListener: Bool {
        lock.lock()
        defer { lock.unlock() }
        return fd >= 0
    }

    func attach(fd newFD: Int32, key keyData: Data) -> Int32 {
        lock.lock()
        defer { lock.unlock() }
        let old = fd
        fd = newFD
        key = SymmetricKey(data: keyData)
        counter = 0
        dlog("audio sink attach fd=\(newFD)")
        return old
    }

    // 只有当 fd 匹配时才分离（避免旧连接清理时把新连接踢掉）
    func detach(fd match: Int32) -> Int32 {
        lock.lock()
        defer { lock.unlock() }
        if fd != match { return -1 }
        let old = fd
        fd = -1
        counter = 0
        return old
    }

    func resetStream() -> Int32 {
        lock.lock()
        defer { lock.unlock() }
        let old = fd
        fd = -1
        counter = 0
        return old
    }

    private static func nonceData(_ c: UInt64) -> Data {
        var b = Data(count: 12)
        for i in 0..<8 {
            b[4 + i] = UInt8((c >> (8 * UInt64(7 - i))) & 0xff)
        }
        return b
    }

    func push(_ pcm: Data) {
        lock.lock()
        defer { lock.unlock() }
        guard fd >= 0 else { return }
        // 背压：网络慢时丢弃音频帧（比堆积延迟好）
        if SocketUtil.sendQueueBytes(fd: fd) > 384_000 {
            dropped += 1
            if dropped == 1 || dropped % 200 == 0 { dlog("audio sink drop frames=\(dropped)") }
            return
        }
        counter += 1
        guard let nonce = try? ChaChaPoly.Nonce(data: Self.nonceData(counter)),
              let sealed = try? ChaChaPoly.seal(pcm, using: key, nonce: nonce) else { return }
        let ct = sealed.ciphertext + sealed.tag
        var frame = Data(capacity: 4 + ct.count)
        var len = UInt32(ct.count).bigEndian
        withUnsafeBytes(of: &len) { frame.append(contentsOf: $0) }
        frame.append(ct)
        if SocketUtil.writeAll(fd: fd, data: frame) {
            framesSent += 1
        } else {
            _ = Darwin.shutdown(fd, SHUT_RDWR)
            fd = -1
            counter = 0
        }
    }
}

// MARK: - CMSampleBuffer 音频 → Int16LE 48kHz 立体声（交错）

private var audioFmtLogged = false
private var audioErrLogged = false

func convertAudioSampleBufferToS16Stereo48k(_ sb: CMSampleBuffer) -> Data? {
    guard let fmtDesc = CMSampleBufferGetFormatDescription(sb),
          let asbdPtr = CMAudioFormatDescriptionGetStreamBasicDescription(fmtDesc) else { return nil }
    var asbd = asbdPtr.pointee
    let frames = Int(CMSampleBufferGetNumSamples(sb))
    if frames <= 0 { return nil }
    if !audioFmtLogged {
        audioFmtLogged = true
        dlog("audio format: id=\(asbd.mFormatID) flags=\(asbd.mFormatFlags) rate=\(asbd.mSampleRate) ch=\(asbd.mChannelsPerFrame) bits=\(asbd.mBitsPerChannel) bytesPerFrame=\(asbd.mBytesPerFrame) nonInterleaved=\((asbd.mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0)")
    }
    guard asbd.mFormatID == kAudioFormatLinearPCM, Int(asbd.mSampleRate) == 48000 else {
        if !audioErrLogged { audioErrLogged = true; dlog("audio: unsupported stream format (rate=\(asbd.mSampleRate))") }
        return nil
    }
    let channels = Int(asbd.mChannelsPerFrame)
    guard channels >= 1, let fmt = AVAudioFormat(streamDescription: &asbd) else { return nil }
    guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(frames)) else { return nil }
    buf.frameLength = AVAudioFrameCount(frames)
    let st = CMSampleBufferCopyPCMDataIntoAudioBufferList(sb, at: 0, frameCount: Int32(frames), into: buf.mutableAudioBufferList)
    guard st == noErr else { return nil }

    let isFloat = (asbd.mFormatFlags & kAudioFormatFlagIsFloat) != 0
    let isSignedInt = (asbd.mFormatFlags & kAudioFormatFlagIsSignedInteger) != 0
    let bits = Int(asbd.mBitsPerChannel)
    let nonInterleaved = (asbd.mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0
    var out = [Int16](repeating: 0, count: frames * 2)

    if isFloat && bits == 32, let fc = buf.floatChannelData {
        if nonInterleaved {
            let l = fc[0]
            let r = channels >= 2 ? fc[1] : fc[0]
            for i in 0..<frames {
                out[i * 2] = Int16(max(-1.0, min(1.0, l[i])) * 32767.0)
                out[i * 2 + 1] = Int16(max(-1.0, min(1.0, r[i])) * 32767.0)
            }
        } else {
            let p = fc[0]
            for i in 0..<frames {
                let l = p[i * channels]
                let r = channels >= 2 ? p[i * channels + 1] : l
                out[i * 2] = Int16(max(-1.0, min(1.0, l)) * 32767.0)
                out[i * 2 + 1] = Int16(max(-1.0, min(1.0, r)) * 32767.0)
            }
        }
    } else if isSignedInt && bits == 16, let ic = buf.int16ChannelData {
        if nonInterleaved {
            let l = ic[0]
            let r = channels >= 2 ? ic[1] : ic[0]
            for i in 0..<frames {
                out[i * 2] = l[i]
                out[i * 2 + 1] = r[i]
            }
        } else {
            let p = ic[0]
            for i in 0..<frames {
                out[i * 2] = p[i * channels]
                out[i * 2 + 1] = channels >= 2 ? p[i * channels + 1] : p[i * channels]
            }
        }
    } else if isSignedInt && bits == 32, let ic = buf.int32ChannelData {
        if nonInterleaved {
            let l = ic[0]
            let r = channels >= 2 ? ic[1] : ic[0]
            for i in 0..<frames {
                out[i * 2] = Int16(truncatingIfNeeded: l[i] >> 16)
                out[i * 2 + 1] = Int16(truncatingIfNeeded: r[i] >> 16)
            }
        } else {
            let p = ic[0]
            for i in 0..<frames {
                let l = p[i * channels]
                let r = channels >= 2 ? p[i * channels + 1] : l
                out[i * 2] = Int16(truncatingIfNeeded: l >> 16)
                out[i * 2 + 1] = Int16(truncatingIfNeeded: r >> 16)
            }
        }
    } else {
        if !audioErrLogged {
            audioErrLogged = true
            dlog("audio: unsupported sample layout float=\(isFloat) bits=\(bits) nonInterleaved=\(nonInterleaved)")
        }
        return nil
    }
    return out.withUnsafeBufferPointer { Data(buffer: $0) }
}

// MARK: - Windows 麦克风 → Mac 播放（系统默认输出，或 BlackHole 虚拟声卡）

final class MicPlayer {
    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let format: AVAudioFormat
    private let lock = NSLock()
    private var started = false
    private var queuedBuffers = 0
    private(set) var totalFrames = 0
    private var lastLoggedSecond = 0

    init() {
        format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 48000, channels: 2, interleaved: false)!
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: format)
    }

    static func outputDevices() -> [(id: AudioDeviceID, name: String)] {
        var result: [(id: AudioDeviceID, name: String)] = []
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size) == noErr else { return result }
        let count = Int(size) / MemoryLayout<AudioDeviceID>.size
        var ids = [AudioDeviceID](repeating: 0, count: count)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &ids) == noErr else { return result }
        for id in ids {
            // 只有带输出流的设备才能播放
            var saddr = AudioObjectPropertyAddress(
                mSelector: kAudioDevicePropertyStreams,
                mScope: kAudioDevicePropertyScopeOutput,
                mElement: kAudioObjectPropertyElementMain
            )
            var ssize: UInt32 = 0
            guard AudioObjectGetPropertyDataSize(id, &saddr, 0, nil, &ssize) == noErr, ssize > 0 else { continue }
            var name: CFString = "" as CFString
            var nsize = UInt32(MemoryLayout<CFString>.size)
            var naddr = AudioObjectPropertyAddress(
                mSelector: kAudioObjectPropertyName,
                mScope: kAudioObjectPropertyScopeGlobal,
                mElement: kAudioObjectPropertyElementMain
            )
            let ok = withUnsafeMutablePointer(to: &name) { ptr -> OSStatus in
                AudioObjectGetPropertyData(id, &naddr, 0, nil, &nsize, ptr)
            }
            if ok == noErr {
                result.append((id, name as String))
            }
        }
        return result
    }

    static func blackHoleDevice() -> AudioDeviceID? {
        for d in outputDevices() where d.name.localizedCaseInsensitiveContains("BlackHole") {
            return d.id
        }
        return nil
    }

    static func hasBlackHole() -> Bool {
        blackHoleDevice() != nil
    }

    /// 是否把 Windows 麦克风送到 BlackHole 虚拟声卡（供会议软件当麦克风输入用）
    func setUseBlackHole(_ on: Bool) {
        lock.lock()
        defer { lock.unlock() }
        if started {
            player.stop()
            engine.stop()
            started = false
        }
        guard let au = engine.outputNode.audioUnit else { return }
        if on, let dev = Self.blackHoleDevice() {
            var id: AudioDeviceID = dev
            let st = AudioUnitSetProperty(au, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0, &id, UInt32(MemoryLayout<AudioDeviceID>.size))
            dlog("mic player route BlackHole id=\(dev) status=\(st)")
        } else {
            var id: AudioDeviceID = 0
            let st = AudioUnitSetProperty(au, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0, &id, UInt32(MemoryLayout<AudioDeviceID>.size))
            dlog("mic player route default status=\(st)")
        }
    }

    private func ensureStartedLocked() -> Bool {
        if started { return true }
        do {
            engine.prepare()
            try engine.start()
            player.play()
            started = true
            dlog("mic player started")
            return true
        } catch {
            dlog("mic player start failed: \(error.localizedDescription)")
            return false
        }
    }

    // pcm: Int16LE 48000Hz 立体声交错
    func play(pcm: Data) {
        lock.lock()
        defer { lock.unlock() }
        guard ensureStartedLocked() else { return }
        let frames = pcm.count / 4
        guard frames > 0 else { return }
        // 队列过长（积压）时跳过，保持低延迟
        if queuedBuffers > 20 { return }
        guard let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)) else { return }
        buf.frameLength = AVAudioFrameCount(frames)
        pcm.withUnsafeBytes { raw in
            let p = raw.bindMemory(to: Int16.self)
            guard let l = buf.floatChannelData?[0], let r = buf.floatChannelData?[1] else { return }
            for i in 0..<frames {
                l[i] = Float(p[i * 2]) / 32768.0
                r[i] = Float(p[i * 2 + 1]) / 32768.0
            }
        }
        totalFrames += frames
        let sec = totalFrames / 48000
        if sec != lastLoggedSecond {
            lastLoggedSecond = sec
            dlog("mic player frames=\(totalFrames) seconds=\(sec)")
        }
        queuedBuffers += 1
        player.scheduleBuffer(buf, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            guard let self = self else { return }
            self.lock.lock()
            self.queuedBuffers = max(0, self.queuedBuffers - 1)
            self.lock.unlock()
        }
    }

    func stop() {
        lock.lock()
        defer { lock.unlock() }
        if started {
            player.stop()
            engine.stop()
            started = false
        }
        queuedBuffers = 0
    }
}
