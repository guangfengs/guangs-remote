import Foundation
import CryptoKit
import CoreMedia
import CoreVideo
import CoreGraphics
import ScreenCaptureKit
import VideoToolbox
import AudioToolbox

// MARK: - Video sink: encrypts H.264 Annex-B chunks and streams them to the current client,
// with a short GOP cache so newly connected clients see a picture immediately.

func dlog(_ s: String) {
    let env = ProcessInfo.processInfo.environment
    guard env["MCR_DEBUG"] == "1" else { return }
    let line = "[mcr] " + s + "\n"
    FileHandle.standardError.write(line.data(using: .utf8)!)
    if let path = env["MCR_LOG_FILE"] {
        if let fh = FileHandle(forWritingAtPath: path) {
            fh.seekToEndOfFile()
            fh.write(line.data(using: .utf8)!)
            try? fh.close()
        } else {
            try? line.write(toFile: path, atomically: true, encoding: .utf8)
        }
    }
}

final class VideoSink {
    private let lock = NSLock()
    private var fd: Int32 = -1
    private var counter: UInt64 = 0
    private var key = SymmetricKey(data: Data(repeating: 0, count: 32))
    private var gopCache: [Data] = []
    private var gopBytes = 0
    private var cacheValid = false
    private let gopLimit = 16 * 1024 * 1024
    private(set) var framesSent: Int = 0
    private(set) var droppedFrames: Int = 0
    private var awaitKeyframe = false
    // 刚发完关键帧后的排空期：关键帧本身较大，队列仍高于高水位时不能立刻再次丢帧请求关键帧，
    // 否则会形成「关键帧风暴」（每帧都变关键帧，画面反而更卡、延迟更大）
    private var draining = false
    private var lastKeyframeRequest: TimeInterval = 0
    // 发送队列中最多允许积压的字节数（按当前码率/帧率动态设置，约 2 帧 + 余量）
    private var maxQueuedBytes = 300_000
    private var hardQueuedBytes = 600_000
    private let keyQueuedLimit = 1_500_000
    // 背压丢帧后请求编码器立刻给一个关键帧
    var onNeedKeyframe: (() -> Void)?

    func setMaxQueuedBytes(_ v: Int) {
        lock.lock()
        maxQueuedBytes = max(80_000, min(300_000, v))
        hardQueuedBytes = max(120_000, maxQueuedBytes * 2)
        lock.unlock()
    }

    init() {}

    // Called when a new session is approved: new key, drop any stale cached frames.
    func setKey(_ keyData: Data) {
        lock.lock()
        defer { lock.unlock() }
        key = SymmetricKey(data: keyData)
        counter = 0
        gopCache = []
        gopBytes = 0
        cacheValid = false
        awaitKeyframe = false
        draining = false
        lastKeyframeRequest = 0
    }

    // Called on video reconfiguration / session end: close the current video pipe and drop the cache.
    // Returns the old fd which the caller must close.
    func resetStream() -> Int32 {
        lock.lock()
        defer { lock.unlock() }
        let old = fd
        fd = -1
        counter = 0
        gopCache = []
        gopBytes = 0
        cacheValid = false
        awaitKeyframe = false
        draining = false
        lastKeyframeRequest = 0
        return old
    }

    private static func nonceData(_ c: UInt64) -> Data {
        var b = Data(count: 12)
        for i in 0..<8 {
            b[4 + i] = UInt8((c >> (8 * UInt64(7 - i))) & 0xff)
        }
        return b
    }

    // Attach a new video client with a per-connection key (derived from the session key + connection salt,
    // so resetting the counter never reuses a nonce). Replays the cached GOP under the new key.
    func attach(fd newFD: Int32, key newKey: Data) -> Int32 {
        lock.lock()
        defer { lock.unlock() }
        let old = self.fd
        self.fd = newFD
        self.key = SymmetricKey(data: newKey)
        self.counter = 0
        self.awaitKeyframe = false
        self.draining = false
        self.lastKeyframeRequest = 0
        dlog("sink.attach fd=\(newFD) cacheValid=\(cacheValid) cacheChunks=\(gopCache.count) gopBytes=\(gopBytes)")
        if cacheValid {
            for chunk in gopCache {
                if !writeChunkLocked(chunk) { break }
            }
        }
        return old
    }

    func detach() -> Int32 {
        lock.lock()
        defer { lock.unlock() }
        let old = self.fd
        self.fd = -1
        self.counter = 0
        awaitKeyframe = false
        draining = false
        lastKeyframeRequest = 0
        return old
    }

    func push(_ chunk: Data, isKey: Bool) {
        lock.lock()
        defer { lock.unlock() }
        if fd >= 0 {
            let queued = SocketUtil.sendQueueBytes(fd: fd)
            if isKey {
                if queued > keyQueuedLimit {
                    // 队列太深，连关键帧也先不发；进入等关键帧状态，待队列排空后再重新请求
                    droppedFrames += 1
                    awaitKeyframe = true
                    draining = false
                    lastKeyframeRequest = 0
                    dlog("sink backpressure: queued=\(queued) keyLimit=\(keyQueuedLimit) drop keyframe")
                    return
                }
                awaitKeyframe = false
                draining = true
            } else {
                if awaitKeyframe {
                    // 等待关键帧期间丢弃 P 帧；等队列回落到高水位以下再请求关键帧（限频 0.25s）
                    if queued <= maxQueuedBytes {
                        let now = Date().timeIntervalSince1970
                        if now - lastKeyframeRequest >= 0.25 {
                            lastKeyframeRequest = now
                            dlog("sink backpressure: queued=\(queued) drained, request keyframe")
                            onNeedKeyframe?()
                        }
                    }
                    return
                }
                if draining {
                    if queued <= maxQueuedBytes {
                        draining = false
                    } else if queued > hardQueuedBytes {
                        // 排空期仍持续积压，说明客户端确实消化不了，重新进入等待关键帧状态
                        draining = false
                        awaitKeyframe = true
                        lastKeyframeRequest = 0
                        droppedFrames += 1
                        dlog("sink backpressure: queued=\(queued) hard=\(hardQueuedBytes) drop P-frame, await keyframe")
                        return
                    }
                } else if queued > maxQueuedBytes {
                    awaitKeyframe = true
                    lastKeyframeRequest = 0
                    droppedFrames += 1
                    dlog("sink backpressure: queued=\(queued) limit=\(maxQueuedBytes) drop P-frame, await keyframe")
                    return
                }
            }
            if writeChunkLocked(chunk) {
                framesSent += 1
                if framesSent < 3 || isKey {
                    dlog("sink.push isKey=\(isKey) len=\(chunk.count) fd=\(fd) cache=\(gopCache.count) sent=\(framesSent) dropped=\(droppedFrames)")
                }
            } else {
                droppedFrames += 1
                return
            }
        }
        if isKey {
            gopCache = [chunk]
            gopBytes = chunk.count
            cacheValid = true
        } else if cacheValid && !awaitKeyframe {
            gopCache.append(chunk)
            gopBytes += chunk.count
            if gopBytes > gopLimit {
                gopCache = []
                gopBytes = 0
                cacheValid = false
            }
        }
    }

    private func writeChunkLocked(_ chunk: Data) -> Bool {
        counter += 1
        guard let nonce = try? ChaChaPoly.Nonce(data: Self.nonceData(counter)),
              let sealed = try? ChaChaPoly.seal(chunk, using: key, nonce: nonce) else { return false }
        let ct = sealed.ciphertext + sealed.tag
        var frame = Data(capacity: 4 + ct.count)
        var len = UInt32(ct.count).bigEndian
        withUnsafeBytes(of: &len) { frame.append(contentsOf: $0) }
        frame.append(ct)
        let ok = SocketUtil.writeAll(fd: fd, data: frame)
        if !ok {
            close(fd)
            fd = -1
            counter = 0
        }
        return ok
    }
}

// MARK: - Encoder output

final class EncoderOutput {
    private let lock = NSLock()
    private var active = true
    private let sink: VideoSink

    init(sink: VideoSink) {
        self.sink = sink
    }

    func deactivate() {
        lock.lock()
        active = false
        lock.unlock()
    }

    var isActive: Bool {
        lock.lock()
        defer { lock.unlock() }
        return active
    }

    func handle(status: OSStatus, infoFlags: VTEncodeInfoFlags, sampleBuffer: CMSampleBuffer?) {
        guard status == noErr, isActive, let sb = sampleBuffer, CMSampleBufferDataIsReady(sb) else { return }
        guard let fmt = CMSampleBufferGetFormatDescription(sb) else { return }

        var isKey = true
        if let atts = CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[CFString: Any]],
           let first = atts.first {
            if let notSync = first[kCMSampleAttachmentKey_NotSync] as? Bool {
                isKey = !notSync
            } else if let notSyncNum = first[kCMSampleAttachmentKey_NotSync] as? NSNumber {
                isKey = !notSyncNum.boolValue
            }
        }

        var annexb = Data()
        if isKey {
            var count = 0
            if CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt, parameterSetIndex: 0, parameterSetPointerOut: nil, parameterSetSizeOut: nil, parameterSetCountOut: &count, nalUnitHeaderLengthOut: nil) == noErr {
                for i in 0..<count {
                    var ptr: UnsafePointer<UInt8>? = nil
                    var size = 0
                    if CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt, parameterSetIndex: i, parameterSetPointerOut: &ptr, parameterSetSizeOut: &size, parameterSetCountOut: nil, nalUnitHeaderLengthOut: nil) == noErr, let p = ptr, size > 0 {
                        annexb.append(contentsOf: [0, 0, 0, 1])
                        annexb.append(p, count: size)
                    }
                }
            }
        }

        var lengthAtOffset = 0
        var totalLength = 0
        var dataPtr: UnsafeMutablePointer<Int8>? = nil
        guard let bb = CMSampleBufferGetDataBuffer(sb),
              CMBlockBufferGetDataPointer(bb, atOffset: 0, lengthAtOffsetOut: &lengthAtOffset, totalLengthOut: &totalLength, dataPointerOut: &dataPtr) == noErr,
              let base = dataPtr else { return }

        let raw = UnsafeRawPointer(base)
        var offset = 0
        while offset + 4 <= totalLength {
            let nalLen = Int(UInt32(bigEndian: raw.loadUnaligned(fromByteOffset: offset, as: UInt32.self)))
            offset += 4
            if nalLen <= 0 || offset + nalLen > totalLength { break }
            annexb.append(contentsOf: [0, 0, 0, 1])
            annexb.append(raw.advanced(by: offset).assumingMemoryBound(to: UInt8.self), count: nalLen)
            offset += nalLen
        }
        if !annexb.isEmpty {
            sink.push(annexb, isKey: isKey)
        }
    }
}

// MARK: - Capture engine

final class FrameOutput: NSObject, SCStreamOutput {
    weak var engine: CaptureEngine?
    let gen: Int

    init(engine: CaptureEngine, gen: Int) {
        self.engine = engine
        self.gen = gen
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of outputType: SCStreamOutputType) {
        guard outputType == .screen else { return }
        engine?.handleFrame(sampleBuffer, gen: gen)
    }
}

final class AudioOutput: NSObject, SCStreamOutput {
    weak var engine: CaptureEngine?
    let gen: Int

    init(engine: CaptureEngine, gen: Int) {
        self.engine = engine
        self.gen = gen
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of outputType: SCStreamOutputType) {
        guard outputType == .audio else { return }
        engine?.handleAudio(sampleBuffer, gen: gen)
    }
}

final class CaptureEngine {
    struct Config {
        var displayID: CGDirectDisplayID
        var pixelWidth: Int
        var pixelHeight: Int
        var fps: Int
        var bitrate: Int
        var frame: CGRect
    }

    private let sink: VideoSink
    private let audioSink: AudioSink
    private let queue = DispatchQueue(label: "mcr.capture")
    private let audioQueue = DispatchQueue(label: "mcr.capture.audio")
    private var stream: SCStream?
    private var output: FrameOutput?
    private var audioOutput: AudioOutput?
    private var session: VTCompressionSession?
    private var encOut: EncoderOutput?
    private var gen = 0
    private var current: Config?
    private var forceKeyNext = false
    private let keyFlagLock = NSLock()
    private var pendingKeyframe = false

    init(sink: VideoSink, audioSink: AudioSink) {
        self.sink = sink
        self.audioSink = audioSink
        sink.onNeedKeyframe = { [weak self] in
            self?.requestKeyframe()
        }
    }

    var currentConfig: Config? {
        queue.sync { current }
    }

    // 可由任意线程调用：下一帧强制编码为关键帧
    func requestKeyframe() {
        keyFlagLock.lock()
        pendingKeyframe = true
        keyFlagLock.unlock()
    }

    private func consumeKeyframeRequest() -> Bool {
        keyFlagLock.lock()
        defer { keyFlagLock.unlock() }
        let v = pendingKeyframe
        pendingKeyframe = false
        return v
    }

    func start(config: Config, completion: @escaping (Error?) -> Void) {
        queue.async {
            self.stopLocked()
            self.gen += 1
            let myGen = self.gen
            // 队列积压上限按码率折算到约 2 帧，客户端解码跟不上时能尽早丢帧降延迟
            let frameBytes = config.bitrate / 8 / max(1, config.fps)
            self.sink.setMaxQueuedBytes(frameBytes * 2)
            // 会话期间始终捕获系统声音（客户端可随时打开/关闭收听，无需重启采集）
            let wantAudio = true
            dlog("capture.start gen=\(myGen) \(config.pixelWidth)x\(config.pixelHeight) bitrate=\(config.bitrate) audio=\(wantAudio)")
            Task {
                do {
                    let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
                    guard let disp = content.displays.first(where: { $0.displayID == config.displayID }) ?? content.displays.first else {
                        throw NSError(domain: "mcr", code: 1, userInfo: [NSLocalizedDescriptionKey: "找不到可捕获的显示器"])
                    }
                    self.queue.async {
                        guard self.gen == myGen else { dlog("capture abort: gen mismatch (want \(myGen), now \(self.gen))"); return }
                        do {
                            try self.setupEncoderLocked(config: config)
                            let filter = SCContentFilter(display: disp, excludingWindows: [])
                            let scfg = SCStreamConfiguration()
                            scfg.width = config.pixelWidth
                            scfg.height = config.pixelHeight
                            scfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(1, config.fps)))
                            scfg.pixelFormat = kCVPixelFormatType_32BGRA
                            // Apple 文档：queueDepth 最小值为 3，之前的 4 会多缓冲一帧、增加画面延迟
                            scfg.queueDepth = 3
                            scfg.showsCursor = false
                            scfg.capturesAudio = wantAudio
                            if wantAudio {
                                scfg.sampleRate = 48000
                                scfg.channelCount = 2
                                scfg.excludesCurrentProcessAudio = true
                            }
                            scfg.colorSpaceName = CGColorSpace.sRGB
                            let out = FrameOutput(engine: self, gen: myGen)
                            let st = SCStream(filter: filter, configuration: scfg, delegate: nil)
                            try st.addStreamOutput(out, type: .screen, sampleHandlerQueue: self.queue)
                            var aout: AudioOutput? = nil
                            if wantAudio {
                                let ao = AudioOutput(engine: self, gen: myGen)
                                try st.addStreamOutput(ao, type: .audio, sampleHandlerQueue: self.audioQueue)
                                aout = ao
                            }
                            self.stream = st
                            self.output = out
                            self.audioOutput = aout
                            self.current = config
                            dlog("capture stream configured, starting")
                            Task {
                                do {
                                    try await st.startCapture()
                                    dlog("capture startCapture OK")
                                    DispatchQueue.main.async { completion(nil) }
                                } catch {
                                    dlog("capture startCapture ERR \(error)")
                                    DispatchQueue.main.async { completion(error) }
                                }
                            }
                        } catch {
                            DispatchQueue.main.async { completion(error) }
                        }
                    }
                } catch {
                    DispatchQueue.main.async { completion(error) }
                }
            }
        }
    }

    func stop() {
        queue.async {
            self.gen += 1
            self.stopLocked()
            self.current = nil
        }
    }

    private func stopLocked() {
        dlog("capture.stopLocked gen=\(gen) hasStream=\(stream != nil)")
        if let st = stream {
            st.stopCapture(completionHandler: nil)
        }
        stream = nil
        output = nil
        audioOutput = nil
        encOut?.deactivate()
        encOut = nil
        if let s = session {
            VTCompressionSessionInvalidate(s)
        }
        session = nil
    }

    private func setupEncoderLocked(config: Config) throws {
        var newSession: VTCompressionSession?
        let attrs: [CFString: Any] = [
            kCVPixelBufferPixelFormatTypeKey: kCVPixelFormatType_32BGRA,
            kCVPixelBufferWidthKey: config.pixelWidth,
            kCVPixelBufferHeightKey: config.pixelHeight,
            kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary
        ]
        let spec: [CFString: Any] = [
            kVTVideoEncoderSpecification_EnableHardwareAcceleratedVideoEncoder: true
        ]
        let status = VTCompressionSessionCreate(
            allocator: kCFAllocatorDefault,
            width: Int32(config.pixelWidth),
            height: Int32(config.pixelHeight),
            codecType: kCMVideoCodecType_H264,
            encoderSpecification: spec as CFDictionary,
            imageBufferAttributes: attrs as CFDictionary,
            compressedDataAllocator: nil,
            outputCallback: nil,
            refcon: nil,
            compressionSessionOut: &newSession
        )
        guard status == noErr, let s = newSession else {
            throw NSError(domain: "mcr", code: 2, userInfo: [NSLocalizedDescriptionKey: "创建硬件编码器失败 (\(status))"])
        }
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_RealTime, value: kCFBooleanTrue)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_ProfileLevel, value: kVTProfileLevel_H264_High_AutoLevel)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_AllowFrameReordering, value: kCFBooleanFalse)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_MaxKeyFrameInterval, value: NSNumber(value: config.fps * 2))
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration, value: NSNumber(value: 2))
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_AverageBitRate, value: NSNumber(value: config.bitrate))
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_ExpectedFrameRate, value: NSNumber(value: config.fps))
        // 远程桌面场景优先编码速度，降低单帧编码延迟
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_PrioritizeEncodingSpeedOverQuality, value: kCFBooleanTrue)
        // 显式写入 H.264 颜色元数据（VUI）：采集输出为 sRGB/BT.709 原色，编码器按 BT.709 矩阵转换；
        // 不写的话 SPS VUI 全为 unspecified，客户端解码器（libav/swscale）会退回 BT.601 猜测，导致颜色偏移。
        // 文档说明：部分编码器会强制自己的颜色体系（属性只读），此时 VTSessionSetProperty 会返回非 noErr，记录日志便于排查。
        let colorProps: [(CFString, CFString)] = [
            (kVTCompressionPropertyKey_ColorPrimaries, kCVImageBufferColorPrimaries_ITU_R_709_2),
            (kVTCompressionPropertyKey_TransferFunction, kCVImageBufferTransferFunction_ITU_R_709_2),
            (kVTCompressionPropertyKey_YCbCrMatrix, kCVImageBufferYCbCrMatrix_ITU_R_709_2),
        ]
        for (k, v) in colorProps {
            let st = VTSessionSetProperty(s, key: k, value: v)
            if st != noErr {
                dlog("encoder color property failed key=\(k) status=\(st)")
            }
        }
        VTCompressionSessionPrepareToEncodeFrames(s)
        self.session = s
        self.encOut = EncoderOutput(sink: sink)
        self.forceKeyNext = false
        self.consumeKeyframeRequest()
    }

    fileprivate func handleFrame(_ sb: CMSampleBuffer, gen: Int) {
        guard gen == self.gen, let session = self.session, let encOut = self.encOut, encOut.isActive else { return }
        if let atts = CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
           let first = atts.first,
           let raw = first[SCStreamFrameInfo.status] as? Int,
           let st = SCFrameStatus(rawValue: raw), st != .complete {
            return
        }
        guard let pb = CMSampleBufferGetImageBuffer(sb) else { return }
        let pts = CMSampleBufferGetPresentationTimeStamp(sb)
        var frameProps: CFDictionary? = nil
        if forceKeyNext || consumeKeyframeRequest() {
            forceKeyNext = false
            frameProps = [kVTEncodeFrameOptionKey_ForceKeyFrame: kCFBooleanTrue] as CFDictionary
            dlog("capture forcing keyframe")
        }
        let handler: VTCompressionOutputHandler = { [weak encOut] status, flags, outBuf in
            encOut?.handle(status: status, infoFlags: flags, sampleBuffer: outBuf)
        }
        VTCompressionSessionEncodeFrame(session, imageBuffer: pb, presentationTimeStamp: pts, duration: .invalid, frameProperties: frameProps, infoFlagsOut: nil, outputHandler: handler)
    }

    fileprivate func handleAudio(_ sb: CMSampleBuffer, gen: Int) {
        guard gen == self.gen else { return }
        guard let pcm = convertAudioSampleBufferToS16Stereo48k(sb), !pcm.isEmpty else { return }
        audioSink.push(pcm)
    }
}
