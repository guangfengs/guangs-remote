import Foundation
import CoreGraphics
import ApplicationServices

// Translates client-side Qt key codes / normalized pointer coordinates into macOS CGEvents.
final class InputController {
    private let lock = NSLock()
    private var frame: CGRect = .zero
    private var leftDown = false
    private var rightDown = false
    private var otherDown = false
    private var lastPoint: CGPoint = .zero
    private var scrollAccX: Double = 0
    private var scrollAccY: Double = 0

    func setDisplayFrame(_ f: CGRect) {
        lock.lock()
        frame = f
        lock.unlock()
    }

    private func pointLocked(nx: Double, ny: Double) -> CGPoint {
        let f = frame
        let x = f.origin.x + max(0.0, min(1.0, nx)) * f.width
        let y = f.origin.y + max(0.0, min(1.0, ny)) * f.height
        return CGPoint(x: x, y: y)
    }

    func move(nx: Double, ny: Double) {
        lock.lock()
        defer { lock.unlock() }
        guard frame.width > 0, frame.height > 0 else { return }
        let p = pointLocked(nx: nx, ny: ny)
        lastPoint = p
        let type: CGEventType
        let button: CGMouseButton
        if leftDown {
            type = .leftMouseDragged
            button = .left
        } else if rightDown {
            type = .rightMouseDragged
            button = .right
        } else if otherDown {
            type = .otherMouseDragged
            button = .center
        } else {
            type = .mouseMoved
            button = .left
        }
        if let e = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: p, mouseButton: button) {
            e.flags = []
            e.post(tap: .cghidEventTap)
        }
    }

    func button(nx: Double, ny: Double, buttonName: String, down: Bool, clicks: Int) {
        lock.lock()
        defer { lock.unlock() }
        guard frame.width > 0, frame.height > 0 else { return }
        let p = pointLocked(nx: nx, ny: ny)
        lastPoint = p
        let type: CGEventType
        let mb: CGMouseButton
        switch buttonName {
        case "r":
            mb = .right
            type = down ? .rightMouseDown : .rightMouseUp
            rightDown = down
        case "m":
            mb = .center
            type = down ? .otherMouseDown : .otherMouseUp
            otherDown = down
        default:
            mb = .left
            type = down ? .leftMouseDown : .leftMouseUp
            leftDown = down
        }
        if let e = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: p, mouseButton: mb) {
            e.setIntegerValueField(.mouseEventClickState, value: Int64(max(1, min(clicks, 3))))
            e.flags = []
            e.post(tap: .cghidEventTap)
        }
    }

    func scroll(dx: Double, dy: Double, nx: Double, ny: Double, pixels: Bool) {
        lock.lock()
        defer { lock.unlock() }
        guard frame.width > 0, frame.height > 0 else { return }
        let p = pointLocked(nx: nx, ny: ny)
        lastPoint = p
        if let mv = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left) {
            mv.flags = []
            mv.post(tap: .cghidEventTap)
        }
        let units: CGScrollEventUnit = pixels ? .pixel : .line
        var w1: Int32 = 0
        var w2: Int32 = 0
        if pixels {
            w1 = Int32(max(-5000, min(5000, dy.rounded())))
            w2 = Int32(max(-5000, min(5000, dx.rounded())))
        } else {
            scrollAccY += dy
            scrollAccX += dx
            let oy = scrollAccY.rounded(.towardZero)
            let ox = scrollAccX.rounded(.towardZero)
            scrollAccY -= oy
            scrollAccX -= ox
            w1 = Int32(max(-50, min(50, oy)))
            w2 = Int32(max(-50, min(50, ox)))
        }
        if w1 == 0 && w2 == 0 { return }
        if let e = CGEvent(scrollWheelEvent2Source: nil, units: units, wheelCount: 2, wheel1: w1, wheel2: w2, wheel3: 0) {
            e.flags = []
            e.post(tap: .cghidEventTap)
        }
    }

    func releaseAll() {
        lock.lock()
        defer { lock.unlock() }
        let p = lastPoint
        if leftDown {
            if let e = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: p, mouseButton: .left) {
                e.flags = []
                e.post(tap: .cghidEventTap)
            }
            leftDown = false
        }
        if rightDown {
            if let e = CGEvent(mouseEventSource: nil, mouseType: .rightMouseUp, mouseCursorPosition: p, mouseButton: .right) {
                e.flags = []
                e.post(tap: .cghidEventTap)
            }
            rightDown = false
        }
        if otherDown {
            if let e = CGEvent(mouseEventSource: nil, mouseType: .otherMouseUp, mouseCursorPosition: p, mouseButton: .center) {
                e.flags = []
                e.post(tap: .cghidEventTap)
            }
            otherDown = false
        }
        releaseModifiers()
    }

    // MARK: Keyboard

    // 系统级修饰键状态（由本机通过 flagsChanged 事件合成）
    private var heldModifierFlags: CGEventFlags = []

    // 可配置键位映射（由客户端下发）：修饰键目标 + 单键重映射
    private var modFlags: [String: CGEventFlags] = [
        "shift": .maskShift,
        "ctrl": .maskCommand,
        "alt": .maskAlternate,
        "meta": .maskControl
    ]
    private var keyOverrides: [Int: Int] = [:]

    private static func flag(for name: String) -> CGEventFlags? {
        switch name {
        case "cmd": return .maskCommand
        case "ctrl": return .maskControl
        case "opt": return .maskAlternate
        case "shift": return .maskShift
        case "none": return []
        default: return nil
        }
    }

    /// 应用客户端下发的键位映射：
    /// {"mods": {"ctrl": "cmd", "alt": "opt", "meta": "ctrl"}, "keys": {"源 Qt 键值": 目标 Qt 键值}}
    func setKeyMap(_ raw: Any?) {
        var nextMods: [String: CGEventFlags] = [
            "shift": .maskShift,
            "ctrl": .maskCommand,
            "alt": .maskAlternate,
            "meta": .maskControl
        ]
        var nextKeys: [Int: Int] = [:]
        if let d = raw as? [String: Any] {
            if let mods = d["mods"] as? [String: Any] {
                for k in ["ctrl", "alt", "meta"] {
                    guard let s = mods[k] as? String, let f = Self.flag(for: s) else { continue }
                    if s == "none" {
                        nextMods.removeValue(forKey: k)
                    } else {
                        nextMods[k] = f
                    }
                }
            }
            if let keys = d["keys"] as? [String: Any] {
                for (k, v) in keys {
                    guard let src = Int(k) else { continue }
                    let dst: Int?
                    if let n = v as? NSNumber {
                        dst = n.intValue
                    } else if let s = v as? String {
                        dst = Int(s)
                    } else {
                        dst = nil
                    }
                    guard let dst = dst, dst != src, Self.macKey(for: dst) != nil else { continue }
                    nextKeys[src] = dst
                }
            }
        }
        lock.lock()
        modFlags = nextMods
        keyOverrides = nextKeys
        lock.unlock()
    }

    private static let modifierDefs: [(CGEventFlags, CGKeyCode)] = [
        (.maskShift, 0x38),     // left shift
        (.maskCommand, 0x37),   // left command
        (.maskAlternate, 0x3A), // left option
        (.maskControl, 0x3B)    // left control
    ]

    private func postFlagsChanged(_ flags: CGEventFlags, keyCode: CGKeyCode, down: Bool) {
        if let e = CGEvent(keyboardEventSource: nil, virtualKey: keyCode, keyDown: down) {
            e.type = .flagsChanged
            e.flags = flags
            e.post(tap: .cghidEventTap)
        }
    }

    /// 让系统修饰键状态与目标 flags 一致。必须在 lock 内调用。
    private func syncModifiers(to target: CGEventFlags) {
        if target == heldModifierFlags { return }
        var cur = heldModifierFlags
        for (flag, kc) in Self.modifierDefs where cur.contains(flag) && !target.contains(flag) {
            cur.remove(flag)
            postFlagsChanged(cur, keyCode: kc, down: false)
        }
        for (flag, kc) in Self.modifierDefs where !cur.contains(flag) && target.contains(flag) {
            cur.insert(flag)
            postFlagsChanged(cur, keyCode: kc, down: true)
        }
        heldModifierFlags = cur
    }

    /// 释放本机合成的全部修饰键。必须在 lock 内调用。
    private func releaseModifiers() {
        if heldModifierFlags.isEmpty { return }
        var cur = heldModifierFlags
        for (flag, kc) in Self.modifierDefs.reversed() where cur.contains(flag) {
            cur.remove(flag)
            postFlagsChanged(cur, keyCode: kc, down: false)
        }
        heldModifierFlags = []
    }

    private func resolveMacKeyLocked(for qtKey: Int) -> Int? {
        let mapped = keyOverrides[qtKey] ?? qtKey
        return Self.macKey(for: mapped)
    }

    private func cgFlagsLocked(_ mods: [String]) -> CGEventFlags {
        var f: CGEventFlags = []
        for m in mods {
            if let flag = modFlags[m] {
                f.insert(flag)
            }
        }
        return f
    }

    func key(qtKey: Int, down: Bool, mods: [String]) {
        lock.lock()
        defer { lock.unlock() }
        guard let kc = resolveMacKeyLocked(for: qtKey) else { return }
        let flags = cgFlagsLocked(mods)
        if down {
            // 先显式按下修饰键（flagsChanged），再发送带 flags 的按键事件
            syncModifiers(to: flags)
            if let e = CGEvent(keyboardEventSource: nil, virtualKey: CGKeyCode(kc), keyDown: true) {
                e.flags = heldModifierFlags
                e.post(tap: .cghidEventTap)
            }
        } else {
            if let e = CGEvent(keyboardEventSource: nil, virtualKey: CGKeyCode(kc), keyDown: false) {
                e.flags = heldModifierFlags
                e.post(tap: .cghidEventTap)
            }
            // 每个按键自包含：抬起后复位修饰键，避免客户端不发修饰键松开事件时粘键
            releaseModifiers()
        }
    }

    func insertText(_ text: String) {
        let units = Array(text.utf16)
        if units.isEmpty { return }
        var i = 0
        while i < units.count {
            let n = min(20, units.count - i)
            let chunk = Array(units[i..<(i + n)])
            i += n
            if let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true) {
                chunk.withUnsafeBufferPointer { buf in
                    if let base = buf.baseAddress {
                        down.keyboardSetUnicodeString(stringLength: n, unicodeString: base)
                    }
                }
                down.post(tap: .cghidEventTap)
            }
            if let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false) {
                chunk.withUnsafeBufferPointer { buf in
                    if let base = buf.baseAddress {
                        up.keyboardSetUnicodeString(stringLength: n, unicodeString: base)
                    }
                }
                up.post(tap: .cghidEventTap)
            }
        }
    }

    static func cgFlags(_ mods: [String]) -> CGEventFlags {
        var f: CGEventFlags = []
        for m in mods {
            switch m {
            case "shift": f.insert(.maskShift)
            case "ctrl": f.insert(.maskCommand)     // Windows Ctrl -> macOS Command
            case "alt": f.insert(.maskAlternate)    // Windows Alt -> macOS Option
            case "meta": f.insert(.maskControl)     // Windows Win -> macOS Control
            default: break
            }
        }
        return f
    }

    static func macKey(for qtKey: Int) -> Int? {
        if let k = specialKeys[qtKey] { return k }
        var k = qtKey
        if k >= 0x41 && k <= 0x5a { k += 0x20 }
        return asciiKeys[k]
    }

    private static let specialKeys: [Int: Int] = [
        0x01000000: 53,  // Escape
        0x01000001: 48,  // Tab
        0x01000002: 48,  // Backtab
        0x01000003: 51,  // Backspace
        0x01000004: 36,  // Return
        0x01000005: 76,  // Enter (keypad)
        0x01000006: 114, // Insert
        0x01000007: 117, // Delete (forward)
        0x01000010: 115, // Home
        0x01000011: 119, // End
        0x01000012: 123, // Left
        0x01000013: 126, // Up
        0x01000014: 124, // Right
        0x01000015: 125, // Down
        0x01000016: 116, // PageUp
        0x01000017: 121, // PageDown
        0x01000024: 57,  // CapsLock
        0x01000030: 122, // F1
        0x01000031: 120, // F2
        0x01000032: 99,  // F3
        0x01000033: 118, // F4
        0x01000034: 96,  // F5
        0x01000035: 97,  // F6
        0x01000036: 98,  // F7
        0x01000037: 100, // F8
        0x01000038: 101, // F9
        0x01000039: 109, // F10
        0x0100003a: 103, // F11
        0x0100003b: 111, // F12
        0x0100003c: 105, // F13
        0x0100003d: 107, // F14
        0x0100003e: 113, // F15
        0x0100003f: 106  // F16
    ]

    private static let asciiKeys: [Int: Int] = [
        0x61: 0, 0x73: 1, 0x64: 2, 0x66: 3, 0x68: 4, 0x67: 5, 0x7a: 6, 0x78: 7,
        0x63: 8, 0x76: 9, 0x62: 11, 0x71: 12, 0x77: 13, 0x65: 14, 0x72: 15, 0x79: 16, 0x74: 17,
        0x31: 18, 0x32: 19, 0x33: 20, 0x34: 21, 0x36: 22, 0x35: 23, 0x3d: 24, 0x39: 25, 0x37: 26,
        0x2d: 27, 0x38: 28, 0x30: 29, 0x5d: 30, 0x6f: 31, 0x75: 32, 0x5b: 33, 0x69: 34, 0x70: 35,
        0x6c: 37, 0x6a: 38, 0x27: 39, 0x6b: 40, 0x3b: 41, 0x5c: 42, 0x2c: 43, 0x2f: 44, 0x6e: 45,
        0x6d: 46, 0x2e: 47, 0x60: 50, 0x20: 49,
        // shifted symbols resolve to their base physical key
        0x21: 18, 0x40: 19, 0x23: 20, 0x24: 21, 0x25: 23, 0x5e: 22, 0x26: 26, 0x2a: 28, 0x28: 25,
        0x29: 29, 0x5f: 27, 0x2b: 24, 0x7b: 33, 0x7d: 30, 0x7c: 42, 0x3a: 41, 0x22: 39, 0x3c: 43,
        0x3e: 47, 0x3f: 44, 0x7e: 50
    ]
}
