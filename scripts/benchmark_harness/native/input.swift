import AppKit
import CoreGraphics
import Foundation

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

let keyCodes: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
    "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34,
    "p": 35, "l": 37, "j": 38, "k": 40, ";": 41, "'": 39, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46,
    ".": 47, "`": 50, "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53,
    "forwarddelete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126, "f1": 122, "f2": 120, "f3": 99, "f4": 118,
    "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
]
let modifiers: [String: CGEventFlags] = [
    "cmd": .maskCommand, "command": .maskCommand, "shift": .maskShift, "option": .maskAlternate,
    "alt": .maskAlternate, "ctrl": .maskControl, "control": .maskControl, "fn": .maskSecondaryFn,
]
let args = Array(CommandLine.arguments.dropFirst())
guard (5...6).contains(args.count), ["key", "type"].contains(args[0]), let pid = Int32(args[1]),
      let app = NSRunningApplication(processIdentifier: pid),
      app.bundleIdentifier == args[3],
      app.bundleURL?.resolvingSymlinksInPath().path == URL(fileURLWithPath: args[2]).resolvingSymlinksInPath().path,
      !app.isTerminated else { fail("input key|type PID APP_PATH BUNDLE_ID VALUE [app|system]；目标身份须一致") }
let delivery = args.count == 6 ? args[5] : "app"
guard ["app", "system"].contains(delivery) else { fail("delivery 仅支持 app 或 system") }
let systemDelivery = delivery == "system"
guard CGPreflightPostEventAccess() else { fail("keyboard_mouse 缺少事件发送权限") }
var code: CGKeyCode = 0
var flags = CGEventFlags()
if args[0] == "key" {
    var names = args[4].lowercased().split(separator: "+").map(String.init)
    guard let name = names.popLast(), let value = keyCodes[name] else { fail("未知按键") }
    code = value
    for name in names {
        guard let flag = modifiers[name] else { fail("未知修饰键 \(name)") }
        flags.insert(flag)
    }
}
guard app.isActive || app.activate(options: []) else { fail("目标 App 拒绝激活") }
let deadline = Date().addingTimeInterval(5)
while !app.isActive && Date() < deadline { RunLoop.current.run(until: Date().addingTimeInterval(0.02)) }
guard app.isActive && !app.isTerminated else { fail("目标 App 未进入前台") }
let tag = Int64.random(in: 1...(Int64.max - 1_000_000))
guard let source = CGEventSource(stateID: systemDelivery ? .hidSystemState : .privateState) else {
    fail("无法创建键盘事件源")
}
source.userData = tag
var posted: [[String: Any]] = []
func post(_ code: CGKeyCode, _ flags: CGEventFlags, unicode: [UniChar] = []) {
    for down in [true, false] {
        guard !app.isTerminated, app.isActive,
              NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else { fail("发送期间目标进程或前台变化") }
        guard let event = CGEvent(keyboardEventSource: source,
                                  virtualKey: code, keyDown: down) else { fail("无法创建键盘事件") }
        event.flags = flags
        let payload = down ? unicode : []
        if !unicode.isEmpty { event.keyboardSetUnicodeString(stringLength: payload.count, unicodeString: payload) }
        event.setIntegerValueField(.eventSourceUserData, value: tag + Int64(posted.count))
        event.setIntegerValueField(.keyboardEventAutorepeat, value: 0)
        posted.append(["index": posted.count, "type": event.type.rawValue,
                       "keycode": event.getIntegerValueField(.keyboardEventKeycode), "flags": event.flags.rawValue,
                       "tag": event.getIntegerValueField(.eventSourceUserData),
                       "source_pid": event.getIntegerValueField(.eventSourceUnixProcessID),
                       "source_state": event.getIntegerValueField(.eventSourceStateID), "unicode": payload,
                       "timestamp": event.timestamp])
        if systemDelivery {
            event.post(tap: .cghidEventTap)
        } else {
            event.postToPid(pid)
        }
        usleep(8_000)
    }
}
if args[0] == "key" {
    if systemDelivery { usleep(250_000) }
    post(code, flags)
} else {
    if systemDelivery { usleep(150_000) }
    for character in args[4] { post(0, [], unicode: Array(String(character).utf16)) }
}
let mechanism = systemDelivery ? "CGEvent.cghidEventTap" : "CGEvent.postToPid"
let result: [String: Any] = ["channel": "keyboard_mouse", "mechanism": mechanism, "delivery": delivery,
                            "pid": Int(pid), "app_path": args[2], "bundle_id": args[3], "op": args[0],
                            "ax_used": false, "frontmost_verified": true, "source_tag": tag,
                            "helper_pid": Int(getpid()), "event_count": posted.count, "events": posted]
let data = try JSONSerialization.data(withJSONObject: result, options: [.sortedKeys])
FileHandle.standardOutput.write(data)
