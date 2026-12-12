import AppKit
import ApplicationServices
import CoreGraphics
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

let usage = """
用法（未编译时用 swift ax.swift 代替 ax）：
  ax ready BUNDLE_ID [--pid PID]
  ax dump BUNDLE_ID [--pid PID] [--root PATH] [--skip-menubar] [--skip-apple-menu] [--max-depth N] [--max-nodes N]
                    [--out FILE.json] [--capture-dir DIR] [--no-frames]
  ax perform BUNDLE_ID PATH [--pid PID] [--action AXPress]
  ax set BUNDLE_ID PATH VALUE [--pid PID] [--attribute AXValue]
  ax key BUNDLE_ID COMBO [--pid PID]            例如 cmd+shift+n、escape、return、down
  ax key-global BUNDLE_ID COMBO [--pid PID]     用于系统打开/保存面板等全局快捷键
  ax type BUNDLE_ID TEXT [--pid PID]
  ax click BUNDLE_ID PATH [--pid PID] [--right] [--count N] [--modifiers cmd,shift]
  ax click-point BUNDLE_ID WINDOW_PATH X_RATIO Y_RATIO [--pid PID]
  ax hover BUNDLE_ID PATH [--pid PID] [--seconds 1.0]
  ax drag BUNDLE_ID PATH TO_PATH [--pid PID]

元素路径由 " > " 连接的段组成，段写作 Role[标签] 或 Role，兄弟重复时追加 #序号；
dump 输出的 path 可以原样传给其他命令和 --root。选项放在 -- 之前，-- 后的参数均按原文处理。
没有 --out 时，向标准输出打印 JSON。
key、type、click、hover、drag 会先把 App 切到前台；键盘事件默认只投递给该 App 的进程，
鼠标事件发出前确认目标位置属于该 App。
"""

let attributeNames = [
    "AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXIdentifier", "AXValue", "AXHelp",
    "AXEnabled", "AXFocused", "AXSelected", "AXExpanded", "AXDisclosing", "AXPosition", "AXSize",
    "AXMenuItemCmdChar", "AXMenuItemCmdVirtualKey", "AXMenuItemCmdGlyph",
    "AXMenuItemCmdModifiers", "AXMenuItemMarkChar", "AXChildren",
]
let menuRoles: Set<String> = ["AXMenuBar", "AXMenuBarItem", "AXMenu", "AXMenuItem"]
let ignoredErrors: Set<AXError> = [.attributeUnsupported, .noValue]
let structuralAttributes: Set<String> = ["AXRole", "AXChildren"]
let valueLimit = 500

// 取值见 HIToolbox/Menus.h 的 kMenu*Glyph。
var glyphs: [Int: String] = [
    0x02: "⇥", 0x03: "⇤", 0x04: "⌤", 0x09: "␣", 0x0A: "⌦", 0x0B: "↩", 0x0C: "↩", 0x0D: "↩",
    0x17: "⌫", 0x1B: "⎋", 0x1C: "⌧", 0x62: "⇞", 0x63: "⇪", 0x64: "←", 0x65: "→", 0x66: "↖",
    0x67: "Help", 0x68: "↑", 0x69: "↘", 0x6A: "↓", 0x6B: "⇟", 0x6D: "ContextMenu",
    0x6E: "Power", 0x8C: "⏏",
]
for (offset, code) in (0x6F...0x7A).enumerated() { glyphs[code] = "F\(offset + 1)" }
for (offset, code) in (0x87...0x89).enumerated() { glyphs[code] = "F\(offset + 13)" }
for (offset, code) in (0x8F...0x92).enumerated() { glyphs[code] = "F\(offset + 16)" }

// 取值见 AppKit 的 NSEvent.h（NS*FunctionKey）与 NSText.h（NS*Character）。
var keyChars: [UInt32: String] = [
    0x03: "⌤", 0x08: "⌫", 0x09: "⇥", 0x0D: "↩", 0x19: "⇤", 0x1B: "⎋", 0x20: "␣", 0x7F: "⌫",
    0xF700: "↑", 0xF701: "↓", 0xF702: "←", 0xF703: "→", 0xF728: "⌦", 0xF729: "↖",
    0xF72B: "↘", 0xF72C: "⇞", 0xF72D: "⇟",
]
for code in UInt32(0xF704)...0xF726 { keyChars[code] = "F\(code - 0xF703)" }

// 取值见 HIToolbox/Events.h 的 kVK_*；字母和符号按 ANSI 键位。
let keyCodes: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
    "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34,
    "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46,
    ".": 47, "`": 50, "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53,
    "forwarddelete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126, "f1": 122, "f2": 120, "f3": 99, "f4": 118,
    "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
]
let modifierFlags: [String: CGEventFlags] = [
    "cmd": .maskCommand, "command": .maskCommand, "shift": .maskShift, "option": .maskAlternate,
    "alt": .maskAlternate, "ctrl": .maskControl, "control": .maskControl, "fn": .maskSecondaryFn,
]

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

struct Attributes {
    var values: [String: CFTypeRef] = [:]
    var unreadable: [String: Int32] = [:]
    var attributeErrors: [String: Int32] = [:]

    func string(_ name: String) -> String? {
        guard let value = values[name], CFGetTypeID(value) == CFStringGetTypeID() else { return nil }
        let text = value as! String
        return text.isEmpty ? nil : text
    }

    func number(_ name: String) -> NSNumber? {
        guard let value = values[name] else { return nil }
        let type = CFGetTypeID(value)
        return type == CFNumberGetTypeID() || type == CFBooleanGetTypeID() ? (value as! NSNumber) : nil
    }

    func axValue(_ name: String) -> AXValue? {
        guard let value = values[name], CFGetTypeID(value) == AXValueGetTypeID() else { return nil }
        return (value as! AXValue)
    }

    var role: String { string("AXRole") ?? "AXUnknown" }
    var label: String? { string("AXTitle") ?? string("AXDescription") }

    var children: [AXUIElement] {
        guard let value = values["AXChildren"], CFGetTypeID(value) == CFArrayGetTypeID() else { return [] }
        return (value as! NSArray).compactMap { item in
            CFGetTypeID(item as CFTypeRef) == AXUIElementGetTypeID() ? (item as! AXUIElement) : nil
        }
    }

    var frame: CGRect? {
        guard let position = axValue("AXPosition"), let extent = axValue("AXSize") else { return nil }
        var origin = CGPoint.zero, size = CGSize.zero
        guard AXValueGetValue(position, .cgPoint, &origin), AXValueGetValue(extent, .cgSize, &size) else {
            return nil
        }
        return CGRect(origin: origin, size: size)
    }

    var shortcut: String? {
        let key: String
        if let char = string("AXMenuItemCmdChar") {
            key = char.unicodeScalars.map { scalar in
                if let name = keyChars[scalar.value] { return name }
                if scalar.properties.generalCategory == .control
                    || scalar.properties.generalCategory == .privateUse {
                    return String(format: "U+%04X", scalar.value)
                }
                return String(scalar)
            }.joined()
        } else if let glyph = number("AXMenuItemCmdGlyph")?.intValue, glyph != 0 {
            key = glyphs[glyph] ?? String(format: "glyph:0x%02X", glyph)
        } else if let virtualKey = number("AXMenuItemCmdVirtualKey")?.intValue {
            key = "key:\(virtualKey)"
        } else {
            return nil
        }
        // 取值见 AXAttributeConstants.h 的 kAXMenuItemModifier*；0 表示只有 ⌘。
        let modifiers = number("AXMenuItemCmdModifiers")?.intValue ?? 0
        return (modifiers & 4 != 0 ? "⌃" : "") + (modifiers & 2 != 0 ? "⌥" : "")
            + (modifiers & 1 != 0 ? "⇧" : "") + (modifiers & 8 == 0 ? "⌘" : "") + key
    }
}

enum ReadOutcome {
    case ok(Attributes)
    case failed(Int32)
}

func recordAttributeError(_ name: String, _ initialCode: Int32, element: AXUIElement,
                          into attributes: inout Attributes, verifySingle: Bool) {
    var code = initialCode
    if ignoredErrors.contains(where: { $0.rawValue == code }) {
        return
    }
    if verifySingle && code == AXError.failure.rawValue {
        var single: CFTypeRef?
        let singleError = AXUIElementCopyAttributeValue(element, name as CFString, &single)
        if singleError == .success {
            if let single {
                attributes.values[name] = single
            }
            return
        }
        if ignoredErrors.contains(singleError) {
            return
        }
        code = singleError.rawValue
    }
    if code == AXError.failure.rawValue && !structuralAttributes.contains(name) {
        attributes.attributeErrors[name] = code
    } else {
        attributes.unreadable[name] = code
    }
}

func readSafe(_ element: AXUIElement, _ location: String) -> ReadOutcome {
    var namesRef: CFArray?
    let namesError = AXUIElementCopyAttributeNames(element, &namesRef)
    let requested: [String]
    if namesError == .success {
        let supported = Set((namesRef as? [String]) ?? [])
        requested = attributeNames.filter { supported.contains($0) || $0 == "AXRole" }
    } else if ignoredErrors.contains(namesError) || namesError == .failure {
        requested = attributeNames
    } else {
        return .failed(namesError.rawValue)
    }

    var raw: CFArray?
    let error = AXUIElementCopyMultipleAttributeValues(
        element, requested as CFArray, AXCopyMultipleAttributeOptions(rawValue: 0), &raw)
    var attributes = Attributes()
    if error == .success, let array = raw as? [CFTypeRef], array.count == requested.count {
        for (name, value) in zip(requested, array) {
            if CFGetTypeID(value) == AXValueGetTypeID(), AXValueGetType(value as! AXValue) == .axError {
                var code: Int32 = 0
                AXValueGetValue(value as! AXValue, .axError, &code)
                recordAttributeError(name, code, element: element, into: &attributes, verifySingle: true)
                continue
            }
            attributes.values[name] = value
        }
        return .ok(attributes)
    }
    if error == .failure || error == .attributeUnsupported {
        for name in requested {
            var single: CFTypeRef?
            let singleError = AXUIElementCopyAttributeValue(element, name as CFString, &single)
            if singleError == .success {
                if let single {
                    attributes.values[name] = single
                }
            } else {
                recordAttributeError(
                    name, singleError.rawValue, element: element, into: &attributes, verifySingle: false)
            }
        }
        return .ok(attributes)
    }
    return .failed(error.rawValue)
}

func read(_ element: AXUIElement, _ location: String) -> Attributes {
    switch readSafe(element, location) {
    case .ok(let attributes):
        return attributes
    case .failed(let code):
        fail("读取 \(location) 的属性失败：AXError \(code)")
    }
}

func actions(_ element: AXUIElement) -> (names: [String], error: Int32?) {
    var names: CFArray?
    let error = AXUIElementCopyActionNames(element, &names)
    if ignoredErrors.contains(error) || error == .failure { return ([], nil) }
    guard error == .success else { return ([], error.rawValue) }
    return ((names as? [String]) ?? [], nil)
}

func truncated(_ text: String) -> (text: String, wasTruncated: Bool) {
    if text.count <= valueLimit { return (text, false) }
    return (String(text.prefix(valueLimit)) + "…（共 \(text.count) 字符）", true)
}

func jsonValue(_ value: CFTypeRef) -> (value: Any, truncated: Bool) {
    let type = CFGetTypeID(value)
    switch type {
    case CFStringGetTypeID():
        let result = truncated(value as! String)
        return (result.text, result.wasTruncated)
    case CFBooleanGetTypeID(): return (CFBooleanGetValue((value as! CFBoolean)), false)
    case CFNumberGetTypeID():
        let number = value as! NSNumber
        let doubleValue = number.doubleValue
        if !doubleValue.isFinite { return (String(doubleValue), false) }
        return (number, false)
    case CFAttributedStringGetTypeID():
        let result = truncated((value as! NSAttributedString).string)
        return (result.text, result.wasTruncated)
    case CFURLGetTypeID(): return ((value as! URL).absoluteString, false)
    case CFArrayGetTypeID(): return ("<array \((value as! NSArray).count)>", false)
    case AXUIElementGetTypeID(): return ("<element>", false)
    case AXValueGetTypeID():
        let axValue = value as! AXValue
        switch AXValueGetType(axValue) {
        case .cgPoint:
            var point = CGPoint.zero
            AXValueGetValue(axValue, .cgPoint, &point)
            return ("{\(point.x), \(point.y)}", false)
        case .cgSize:
            var size = CGSize.zero
            AXValueGetValue(axValue, .cgSize, &size)
            return ("{\(size.width), \(size.height)}", false)
        case .cgRect:
            var rect = CGRect.zero
            AXValueGetValue(axValue, .cgRect, &rect)
            return ("{\(rect.origin.x), \(rect.origin.y), \(rect.width), \(rect.height)}", false)
        case .cfRange:
            var range = CFRange()
            AXValueGetValue(axValue, .cfRange, &range)
            return ("{location \(range.location), length \(range.length)}", false)
        default: return ("<AXValue>", false)
        }
    default: return ("<\(CFCopyTypeIDDescription(type) as String)>", false)
    }
}

func escapeLabel(_ label: String) -> String {
    label.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "]", with: "\\]")
        .replacingOccurrences(of: "\n", with: "\\n").replacingOccurrences(of: "\t", with: "\\t")
}

// 同一父元素下 role 与标签都相同的兄弟才加序号；没有标签的按 role 比较。
func segments(_ items: [(AXUIElement, Attributes)]) -> [String] {
    var totals: [String: Int] = [:]
    let keys = items.map { item -> String in
        let role = String(item.1.role.dropFirst(item.1.role.hasPrefix("AX") ? 2 : 0))
        return item.1.label.map { "\(role)[\(escapeLabel($0))]" } ?? role
    }
    for key in keys { totals[key, default: 0] += 1 }
    var seen: [String: Int] = [:]
    return keys.map { key in
        seen[key, default: 0] += 1
        return totals[key] == 1 ? key : "\(key)#\(seen[key]!)"
    }
}

func splitPath(_ path: String) -> [String] {
    let chars = Array(path)
    var parts: [String] = [], current = "", inLabel = false, escaped = false, index = 0
    while index < chars.count {
        let char = chars[index]
        if escaped {
            escaped = false
        } else if inLabel && char == "\\" {
            escaped = true
        } else if char == "[" || char == "]" {
            inLabel = char == "["
        } else if !inLabel && char == " " && index + 2 < chars.count
                    && chars[index + 1] == ">" && chars[index + 2] == " " {
            parts.append(current)
            current = ""
            index += 3
            continue
        }
        current.append(char)
        index += 1
    }
    parts.append(current)
    return parts
}

// 菜单项与它的 AXMenu 子元素合并成一层，路径直接写到菜单项。
func children(of attributes: Attributes, _ location: String) -> (items: [(AXUIElement, Attributes)], error: Int32?) {
    var result: [(AXUIElement, Attributes)] = []
    var childError: Int32?
    for child in attributes.children {
        switch readSafe(child, location + " 的子元素") {
        case .failed(let code):
            childError = childError ?? code
            continue
        case .ok(let childAttributes):
            if ["AXMenuBarItem", "AXMenuItem"].contains(attributes.role) && childAttributes.role == "AXMenu" {
                for menuChild in childAttributes.children {
                    switch readSafe(menuChild, location + " 的菜单项") {
                    case .failed(let code):
                        childError = childError ?? code
                    case .ok(let menuAttributes):
                        result.append((menuChild, menuAttributes))
                    }
                }
            } else {
                result.append((child, childAttributes))
            }
        }
    }
    return (result, childError)
}

func elements(of app: AXUIElement, _ name: String) -> [AXUIElement] {
    var value: CFTypeRef?
    let error = AXUIElementCopyAttributeValue(app, name as CFString, &value)
    if ignoredErrors.contains(error) { return [] }
    guard error == .success, let value else { fail("读取 App 的 \(name) 失败：AXError \(error.rawValue)") }
    return CFGetTypeID(value) == CFArrayGetTypeID()
        ? (value as! NSArray).map { $0 as! AXUIElement } : [value as! AXUIElement]
}

func roots(_ app: AXUIElement, skipMenuBar: Bool = false) -> [(AXUIElement, Attributes)] {
    let attributes = read(app, "App")
    if let error = attributes.unreadable["AXChildren"] { fail("读取 App 的 AXChildren 失败：AXError \(error)") }
    var items = attributes.children
    for name in ["AXWindows", "AXExtrasMenuBar"] {
        items += elements(of: app, name).filter { item in !items.contains { CFEqual($0, item) } }
    }
    if skipMenuBar {
        let menuBar = elements(of: app, "AXMenuBar")
        items = items.filter { item in !menuBar.contains { CFEqual($0, item) } }
    }
    return items.map { ($0, read($0, "App 的顶层元素")) }
}

func resolve(_ app: AXUIElement, _ path: String) -> (element: AXUIElement, attributes: Attributes) {
    var candidates = roots(app)
    var current: (AXUIElement, Attributes)?
    var resolved: [String] = []
    for segment in splitPath(path) {
        let names = segments(candidates)
        guard let index = names.firstIndex(of: segment) else {
            fail("找不到 \(segment)（已匹配：\(resolved.joined(separator: " > "))）。这一层可选：\n"
                 + names.joined(separator: "\n"))
        }
        current = candidates[index]
        resolved.append(segment)
        candidates = children(of: candidates[index].1, resolved.joined(separator: " > ")).items
    }
    guard let current else { fail("路径为空") }
    return current
}

struct Options {
    var bundleID = "", pid: pid_t?, root: String?, positional: [String] = [], action = "AXPress"
    var maxDepth = Int.max, maxNodes = 20000, out: String?, captureDir: String?, frames = true
    var skipMenuBar = false, skipAppleMenu = false
    var attribute = "AXValue", right = false, count = 1, modifiers = CGEventFlags(), seconds = 1.0
}

final class Dumper {
    let options: Options
    var count = 0
    var ancestors: [AXUIElement] = []

    init(_ options: Options) { self.options = options }

    func node(_ element: AXUIElement, _ attributes: Attributes, _ path: String,
              _ depth: Int, _ windowOrigin: CGPoint?) -> [String: Any] {
        guard !ancestors.contains(where: { CFEqual($0, element) }) else {
            fail("AX 结构含循环引用，无法可靠采集：\(path)")
        }
        guard depth <= 256 else { fail("AX 结构深度超过安全采集范围：\(path)") }
        ancestors.append(element)
        defer { ancestors.removeLast() }
        count += 1
        let role = attributes.role
        var result: [String: Any] = ["path": path, "role": role]
        for (key, name) in [("subrole", "AXSubrole"), ("title", "AXTitle"), ("description", "AXDescription"),
                            ("identifier", "AXIdentifier"), ("help", "AXHelp"), ("mark", "AXMenuItemMarkChar")] {
            if let text = attributes.string(name) { result[key] = text }
        }
        for (key, name) in [("enabled", "AXEnabled"), ("focused", "AXFocused"), ("selected", "AXSelected"),
                            ("expanded", "AXExpanded"), ("disclosing", "AXDisclosing")] {
            if let flag = attributes.number(name) { result[key] = flag.boolValue }
        }
        if let value = attributes.values["AXValue"] {
            let converted = jsonValue(value)
            result["value"] = converted.value
            if converted.truncated { result["value_truncated"] = true }
        }
        if let shortcut = attributes.shortcut { result["shortcut"] = shortcut }
        let available = actions(element)
        if !available.names.isEmpty { result["actions"] = available.names }
        var unreadable = attributes.unreadable
        if let error = available.error { unreadable["actions"] = error }
        if !attributes.attributeErrors.isEmpty { result["attribute_errors"] = attributes.attributeErrors }

        var origin = windowOrigin
        if role == "AXWindow" && origin == nil { origin = attributes.frame?.origin }
        if options.frames, let frame = attributes.frame {
            let base = (role == "AXWindow" && windowOrigin == nil) ? CGPoint.zero : (origin ?? CGPoint.zero)
            let coords = [frame.minX - base.x, frame.minY - base.y, frame.width, frame.height]
            if coords.allSatisfy({ $0.isFinite && abs($0) < 1e9 }) {
                result["frame"] = coords.map { Int($0.rounded()) }
            }
        }

        if depth >= options.maxDepth || count >= options.maxNodes {
            if !unreadable.isEmpty { result["unreadable"] = unreadable }
            if !attributes.children.isEmpty { result["truncated"] = true }
            return result
        }
        let childResult = children(of: attributes, path)
        if let error = childResult.error, unreadable["AXChildren"] == nil {
            unreadable["AXChildren"] = error
        }
        if !unreadable.isEmpty { result["unreadable"] = unreadable }
        let items = childResult.items.filter { _, child in
            !(options.skipAppleMenu && role == "AXMenuBar" && child.role == "AXMenuBarItem"
                && ["Apple", ""].contains(child.label ?? ""))
        }
        let names = segments(items)
        var childrenResults: [[String: Any]] = []
        for (name, item) in zip(names, items) {
            if count >= options.maxNodes {
                result["truncated"] = true
                break
            }
            childrenResults.append(node(item.0, item.1, path + " > " + name, depth + 1, origin))
        }
        result["children"] = childrenResults
        return result
    }
}

// 个别 App 的 processIdentifier 为 -1，用它建的 AX 元素读不到任何属性，
// 这时按可执行文件路径在进程表里找真实进程。
func processIDs(of app: NSRunningApplication) -> [pid_t] {
    if app.processIdentifier > 0 { return [app.processIdentifier] }
    guard let executable = app.executableURL?.resolvingSymlinksInPath().path else {
        fail("\(app.bundleIdentifier ?? "App") 的 pid 为 \(app.processIdentifier)，也没有可执行文件路径")
    }
    var pids = [pid_t](repeating: 0, count: Int(proc_listallpids(nil, 0)) + 64)
    let count = proc_listallpids(&pids, Int32(pids.count * MemoryLayout<pid_t>.stride))
    guard count >= 0 else { fail("读取进程列表失败：\(String(cString: strerror(errno)))") }
    // PROC_PIDPATHINFO_MAXSIZE 是 4 * MAXPATHLEN，Swift 不导入这个宏。
    var path = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
    return pids.prefix(Int(count)).filter { pid in
        pid > 0 && proc_pidpath(pid, &path, UInt32(path.count)) > 0 && String(cString: path) == executable
    }
}

func runningApp(_ options: Options) -> (app: NSRunningApplication, pid: pid_t) {
    let apps = NSRunningApplication.runningApplications(withBundleIdentifier: options.bundleID)
    guard !apps.isEmpty else { fail("\(options.bundleID) 没有运行；先启动 App") }
    var instances: [(app: NSRunningApplication, pid: pid_t)] = []
    for app in apps {
        for pid in processIDs(of: app) where !instances.contains(where: { $0.pid == pid }) {
            instances.append((app, pid))
        }
    }
    guard !instances.isEmpty else { fail("\(options.bundleID) 已登记为运行，但进程表里找不到它的可执行文件") }
    let pids = instances.map { "\($0.pid)" }.joined(separator: ", ")
    if let pid = options.pid {
        guard let instance = instances.first(where: { $0.pid == pid }) else {
            fail("\(options.bundleID) 没有 pid 为 \(pid) 的运行实例；运行中的 pid：\(pids)")
        }
        return instance
    }
    guard instances.count == 1 else { fail("\(options.bundleID) 有多个运行实例，用 --pid 指定：" + pids) }
    return instances[0]
}

func requireTrust() {
    guard AXIsProcessTrusted() else {
        fail("当前进程没有辅助功能权限。请在「系统设置 → 隐私与安全性 → 辅助功能」中允许运行本命令的 App（如 Codex 或终端），然后重试。")
    }
}

func parse(_ arguments: [String], positional count: Int) -> Options {
    var options = Options(), positional: [String] = [], index = 0
    func next() -> String {
        index += 1
        guard index < arguments.count else { fail("\(arguments[index - 1]) 缺少参数值\n\n" + usage) }
        return arguments[index]
    }
    func integer() -> Int {
        let flag = arguments[index], text = next()
        guard let value = Int(text), value >= 0 else { fail("\(flag) 需要非负整数：\(text)") }
        return value
    }
    while index < arguments.count {
        switch arguments[index] {
        case "--":
            positional.append(contentsOf: arguments.dropFirst(index + 1))
            index = arguments.count
        case "--pid": options.pid = pid_t(integer())
        case "--root": options.root = next()
        case "--skip-menubar": options.skipMenuBar = true
        case "--skip-apple-menu": options.skipAppleMenu = true
        case "--action": options.action = next()
        case "--attribute": options.attribute = next()
        case "--max-depth": options.maxDepth = integer()
        case "--max-nodes": options.maxNodes = integer()
        case "--out": options.out = next()
        case "--capture-dir": options.captureDir = next()
        case "--no-frames": options.frames = false
        case "--right": options.right = true
        case "--count": options.count = max(1, integer())
        case "--modifiers":
            for name in next().lowercased().split(separator: ",").map(String.init) {
                guard let flag = modifierFlags[name] else { fail("未知修饰键 \(name)；可用：\(modifierFlags.keys.sorted().joined(separator: ", "))") }
                options.modifiers.insert(flag)
            }
        case "--seconds":
            let text = next()
            guard let value = Double(text), value >= 0 else { fail("--seconds 需要非负数：\(text)") }
            options.seconds = value
        case "-h", "--help": print(usage); exit(0)
        case let flag where flag.hasPrefix("--"): fail("未知选项 \(flag)\n\n" + usage)
        case let value: positional.append(value)
        }
        index += 1
    }
    guard positional.count == count else { fail(usage) }
    options.bundleID = positional[0]
    options.positional = positional
    return options
}

func requirePostEventAccess() {
    guard CGPreflightPostEventAccess() else {
        fail("keyboard_mouse 缺少事件发送权限")
    }
}

func write(_ text: String, to path: String) {
    let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
    do {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try text.write(to: url, atomically: true, encoding: .utf8)
    } catch {
        fail("写入输出文件失败（\(url.path)）：\(error.localizedDescription)")
    }
}

@MainActor
func captureWindows(_ windows: [[String: Any]], pid: pid_t, directory: String) async -> [[String: Any]] {
    guard #available(macOS 14.0, *) else { fail("窗口截图需要 macOS 14 或更高版本") }
    guard CGPreflightScreenCaptureAccess() else { fail("无法采集目标窗口；请确认屏幕录制权限") }
    let folder = URL(fileURLWithPath: (directory as NSString).expandingTildeInPath)
    do {
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    } catch {
        fail("创建窗口截图目录失败（\(folder.path)）：\(error.localizedDescription)")
    }
    do {
        _ = NSApplication.shared
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        var captured: [[String: Any]] = []
        for item in windows {
            guard let number = item["id"] as? Int,
                  let window = content.windows.first(where: { $0.owningApplication?.processID == pid && $0.windowID == CGWindowID(number) }) else {
                continue
            }
            let width = window.frame.width
            let height = window.frame.height
            guard width.isFinite && height.isFinite && width >= 1 && height >= 1 else { continue }
            let scale = min(1.0, 2048.0 / max(width, height))
            let configuration = SCStreamConfiguration()
            configuration.width = max(1, Int((width * scale).rounded(.down)))
            configuration.height = max(1, Int((height * scale).rounded(.down)))
            configuration.showsCursor = false
            let image = try await SCScreenshotManager.captureImage(
                contentFilter: SCContentFilter(desktopIndependentWindow: window), configuration: configuration)
            let output = folder.appendingPathComponent("window-\(number).jpg")
            guard let destination = CGImageDestinationCreateWithURL(output as CFURL, UTType.jpeg.identifier as CFString, 1, nil) else {
                fail("无法创建窗口截图编码器")
            }
            let properties = [kCGImageDestinationLossyCompressionQuality: 0.95] as CFDictionary
            CGImageDestinationAddImage(destination, image, properties)
            guard CGImageDestinationFinalize(destination) else { fail("写入窗口截图失败") }
            var enriched = item
            let pixelWidth = image.width
            let pixelHeight = image.height
            let actualScale: Double
            if abs(pixelWidth - configuration.width) <= 1 && abs(pixelHeight - configuration.height) <= 1 {
                actualScale = scale
            } else if width > 0 {
                actualScale = Double(pixelWidth) / Double(width)
            } else {
                actualScale = scale
            }
            enriched["capture_path"] = output.path
            enriched["capture_scale"] = actualScale.isFinite && actualScale > 0 ? actualScale : scale
            enriched["capture_pixel_size"] = [pixelWidth, pixelHeight]
            captured.append(enriched)
        }
        if captured.isEmpty {
            fail("无法找到属于目标进程的可截图窗口；请确认窗口仍在屏幕上")
        }
        return captured
    } catch {
        fail("无法采集目标窗口；请确认屏幕录制权限和窗口仍在屏幕上：\(error.localizedDescription)")
    }
}

func ready(_ options: Options) {
    requireTrust()
    let (_, pid) = runningApp(options)
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 2)
    // 唤醒 Electron / Chromium / WebKit 等应用的无障碍树。
    _ = AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
    let attributes = read(app, "App")
    guard attributes.unreadable["AXChildren"] == nil else { fail("AX readiness：目标窗口尚未出现") }
    guard !elements(of: app, "AXWindows").isEmpty else { fail("AX readiness：目标窗口尚未出现") }
    print("ready")
}

func dumpAX(_ options: Options) async {
    requireTrust()
    let (running, pid) = runningApp(options)
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 5)
    // 唤醒 Electron / Chromium 等应用的无障碍树。
    _ = AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
    let dumper = Dumper(options)
    let tree: [[String: Any]]
    if let rootPath = options.root {
        let root = resolve(app, rootPath)
        var origin: CGPoint?
        let parts = splitPath(rootPath)
        if parts.count > 1 {
            let top = resolve(app, parts[0]).attributes
            if top.role == "AXWindow" { origin = top.frame?.origin }
        }
        tree = [dumper.node(root.element, root.attributes, rootPath, 0, origin)]
    } else {
        let items = roots(app, skipMenuBar: options.skipMenuBar)
        tree = zip(segments(items), items).map { dumper.node($0.1.0, $0.1.1, $0.0, 0, nil) }
    }
    let info = running.bundleURL.flatMap { Bundle(url: $0)?.infoDictionary } ?? [:]
    let identity: [String: Any] = [
        "bundle_id": options.bundleID, "pid": Int(pid), "frontmost": frontmost(app),
        "app_path": (running.bundleURL?.path).map { $0 as Any } ?? NSNull(),
        "version": info["CFBundleShortVersionString"] ?? NSNull(),
        "build": info["CFBundleVersion"] ?? NSNull(),
        "root": options.root.map { $0 as Any } ?? NSNull(),
        "taken_at": ISO8601DateFormatter().string(from: Date()),
    ]
    guard let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
        fail("无法读取当前 GUI 会话的窗口清单")
    }
    let pidWindows = windows.filter { window in
        guard (window[kCGWindowOwnerPID as String] as? Int) == Int(pid),
              let bounds = window[kCGWindowBounds as String] as? [String: Any],
              let width = (bounds["Width"] as? NSNumber)?.doubleValue,
              let height = (bounds["Height"] as? NSNumber)?.doubleValue,
              width.isFinite && height.isFinite && width >= 1 && height >= 1 else { return false }
        let alpha = (window[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1.0
        return alpha > 0
    }
    let layerZero = pidWindows.filter { ($0[kCGWindowLayer as String] as? Int) == 0 }
    let chosenWindows = layerZero.isEmpty ? pidWindows : layerZero
    var targetWindows = chosenWindows.map { window -> [String: Any] in
        guard let number = window[kCGWindowNumber as String] as? Int,
              let bounds = window[kCGWindowBounds as String] as? [String: Any] else {
            fail("目标窗口缺少 ID 或边界")
        }
        return ["id": number, "owner_pid": Int(pid), "bounds": bounds]
    }
    var capturedWindows: [[String: Any]]?
    if let directory = options.captureDir {
        let captured = await captureWindows(targetWindows, pid: pid, directory: directory)
        capturedWindows = captured
        var capturedByID: [Int: [String: Any]] = [:]
        for entry in captured {
            if let number = entry["id"] as? Int {
                capturedByID[number] = entry
            }
        }
        targetWindows = targetWindows.map { item in
            guard let number = item["id"] as? Int, let match = capturedByID[number] else {
                return item
            }
            return match
        }
    }
    var extra: [String: Any] = [
        "frames": options.frames ? "窗口为屏幕坐标，窗口内元素相对所在窗口左上角" : "未记录",
        "windows": targetWindows,
        "node_count": dumper.count, "roots": tree,
    ]
    if let capturedWindows {
        extra["captured_windows"] = capturedWindows
        if let firstScale = capturedWindows.first?["capture_scale"] as? Double {
            extra["capture_scale"] = firstScale
        }
    }
    let report = identity.merging(extra) { current, _ in current }
    let jsonText: String
    do {
        let data = try JSONSerialization.data(withJSONObject: report,
                                              options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
        jsonText = String(decoding: data, as: UTF8.self) + "\n"
    } catch {
        fail("序列化 AX JSON 失败：\(error.localizedDescription)")
    }
    if let out = options.out {
        write(jsonText, to: out)
    } else {
        print(jsonText, terminator: "")
    }
}

func target(_ options: Options) -> (app: AXUIElement, pid: pid_t) {
    requireTrust()
    let pid = runningApp(options).pid
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 5)
    // 唤醒 Electron / Chromium / WebKit 等应用的无障碍树。
    _ = AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
    return (app, pid)
}

func perform(_ options: Options) {
    let (app, _) = target(options)
    let path = options.positional[1]
    let element = resolve(app, path).element
    let available = actions(element)
    if let error = available.error { fail("读取 \(path) 的动作失败：AXError \(error)") }
    guard available.names.contains(options.action) else {
        fail("\(path) 不支持 \(options.action)；可用动作：\(available.names.joined(separator: ", "))")
    }
    let error = AXUIElementPerformAction(element, options.action as CFString)
    guard error == .success else { fail("执行 \(options.action) 失败：AXError \(error.rawValue)") }
    print("\(options.action)\t\(path)")
}

func setAttribute(_ options: Options) {
    let (app, _) = target(options)
    let path = options.positional[1], text = options.positional[2], name = options.attribute
    let element = resolve(app, path).element
    var settable = DarwinBoolean(false)
    let check = AXUIElementIsAttributeSettable(element, name as CFString, &settable)
    guard check == .success, settable.boolValue else { fail("\(path) 的 \(name) 不可写（AXError \(check.rawValue)）") }
    var current: CFTypeRef?
    AXUIElementCopyAttributeValue(element, name as CFString, &current)
    let value: CFTypeRef
    if let current, CFGetTypeID(current) == CFBooleanGetTypeID() || ["AXSelected", "AXFocused", "AXDisclosing", "AXExpanded"].contains(name) {
        guard ["true", "false"].contains(text) else { fail("\(name) 需要 true 或 false：\(text)") }
        value = (text == "true" ? kCFBooleanTrue : kCFBooleanFalse)!
    } else if let current, CFGetTypeID(current) == CFNumberGetTypeID() {
        guard let number = Double(text) else { fail("\(name) 需要数字：\(text)") }
        value = NSNumber(value: number)
    } else {
        value = text as CFString
    }
    let error = AXUIElementSetAttributeValue(element, name as CFString, value)
    guard error == .success else { fail("设置 \(path) 的 \(name) 失败：AXError \(error.rawValue)") }
    print("\(name)\t\(path)")
}

func frontmost(_ app: AXUIElement) -> Bool {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(app, "AXFrontmost" as CFString, &value) == .success, let value,
          CFGetTypeID(value) == CFBooleanGetTypeID() else { return false }
    return CFBooleanGetValue((value as! CFBoolean))
}

func activate(_ app: AXUIElement) {
    if frontmost(app) { return }
    let error = AXUIElementSetAttributeValue(app, "AXFrontmost" as CFString, kCFBooleanTrue)
    guard error == .success else { fail("把 App 切到前台失败：AXError \(error.rawValue)") }
    for _ in 0..<40 {
        if frontmost(app) { usleep(100_000); return }
        usleep(50_000)
    }
    fail("App 没有切到前台")
}

func postKey(_ code: CGKeyCode, _ flags: CGEventFlags, unicode: [UniChar] = [], to pid: pid_t? = nil) {
    let source = CGEventSource(stateID: .hidSystemState)
    for down in [true, false] {
        guard let event = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down) else {
            fail("无法创建键盘事件")
        }
        event.flags = flags
        if !unicode.isEmpty { event.keyboardSetUnicodeString(stringLength: unicode.count, unicodeString: unicode) }
        if let pid {
            event.postToPid(pid)
        } else {
            event.post(tap: .cghidEventTap)
        }
        usleep(8_000)
    }
}

func key(_ options: Options, global: Bool = false) {
    requirePostEventAccess()
    let (app, pid) = target(options)
    var names = options.positional[1].lowercased().split(separator: "+").map(String.init)
    guard let name = names.popLast(), let code = keyCodes[name] else {
        fail("无法识别按键 \(options.positional[1])；可用键名：\(keyCodes.keys.sorted().joined(separator: " "))")
    }
    var flags = CGEventFlags()
    for modifier in names {
        guard let flag = modifierFlags[modifier] else { fail("未知修饰键 \(modifier)") }
        flags.insert(flag)
    }
    activate(app)
    postKey(code, flags, to: global ? nil : pid)
    print("key\t\(options.positional[1])")
}

func typeText(_ options: Options) {
    requirePostEventAccess()
    let (app, pid) = target(options)
    activate(app)
    // 逐字发送，避免文本编辑器合并多字符 Unicode 键盘事件时丢字。
    usleep(100_000)
    for character in options.positional[1] {
        let units = Array(String(character).utf16)
        postKey(0, [], unicode: units, to: pid)
        usleep(15_000)
    }
    print("type\t\(options.positional[1].count)")
}

enum HitTestOutcome {
    case ok(CGPoint)
    case unavailable(String)
}

struct ResolvedPointTarget {
    let element: AXUIElement
    let attributes: Attributes
    let outcome: HitTestOutcome
    let scrolled: Bool
}

func pointIsOnScreen(_ point: CGPoint) -> Bool {
    guard point.x.isFinite, point.y.isFinite else { return false }
    var displayCount: UInt32 = 0
    guard CGGetActiveDisplayList(0, nil, &displayCount) == .success, displayCount > 0 else {
        return point.x >= 0 && point.y >= 0
    }
    var displays = [CGDirectDisplayID](repeating: 0, count: Int(displayCount))
    guard CGGetActiveDisplayList(displayCount, &displays, &displayCount) == .success, displayCount > 0 else {
        return point.x >= 0 && point.y >= 0
    }
    return displays.prefix(Int(displayCount)).contains { CGDisplayBounds($0).contains(point) }
}

func hitTest(_ attributes: Attributes, pid: pid_t, path: String) -> HitTestOutcome {
    guard let frame = attributes.frame,
          frame.minX.isFinite, frame.minY.isFinite, frame.width.isFinite, frame.height.isFinite,
          frame.width > 0, frame.height > 0 else {
        return .unavailable("\(path) 没有可用的位置和大小")
    }
    let center = CGPoint(x: frame.midX, y: frame.midY)
    let centerDesc = "(\(String(format: "%.0f", center.x)), \(String(format: "%.0f", center.y)))"
    guard pointIsOnScreen(center) else {
        return .unavailable("\(path) 中心点 \(centerDesc) 位于屏幕外或坐标为负")
    }
    var hit: AXUIElement?
    let error = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(center.x), Float(center.y), &hit)
    guard error == .success, let hit else {
        return .unavailable("读取 \(path) 中心点 \(centerDesc) 处的元素失败：AXError \(error.rawValue)")
    }
    var owner: pid_t = 0
    AXUIElementGetPid(hit, &owner)
    guard owner == pid else {
        return .unavailable("\(path) 的中心点 \(centerDesc) 被其他进程（pid \(owner)）的窗口遮挡，或不在屏幕上")
    }
    return .ok(center)
}

func resolvePointTarget(_ app: AXUIElement, _ pid: pid_t, _ path: String) -> ResolvedPointTarget {
    let resolved = resolve(app, path)
    let initial = hitTest(resolved.attributes, pid: pid, path: path)
    if case .ok = initial {
        return ResolvedPointTarget(
            element: resolved.element, attributes: resolved.attributes, outcome: initial, scrolled: false)
    }
    // 中心点位于屏幕外/负坐标或 hit-test 失败（如 AXError -25200）时，尝试一次 AXScrollToVisible 并重算位置。
    let scrollError = AXUIElementPerformAction(resolved.element, "AXScrollToVisible" as CFString)
    if scrollError == .success {
        usleep(100_000)
        if case .ok(let refreshedAttrs) = readSafe(resolved.element, path) {
            let retried = hitTest(refreshedAttrs, pid: pid, path: path)
            return ResolvedPointTarget(
                element: resolved.element, attributes: refreshedAttrs, outcome: retried, scrolled: true)
        }
    }
    return ResolvedPointTarget(
        element: resolved.element, attributes: resolved.attributes, outcome: initial, scrolled: false)
}

func point(_ app: AXUIElement, _ pid: pid_t, _ path: String) -> CGPoint {
    let resolved = resolvePointTarget(app, pid, path)
    switch resolved.outcome {
    case .ok(let center):
        return center
    case .unavailable(let reason):
        fail(reason)
    }
}

func postMouse(_ type: CGEventType, _ at: CGPoint, _ button: CGMouseButton, clicks: Int = 1,
               flags: CGEventFlags = []) {
    guard let event = CGEvent(mouseEventSource: CGEventSource(stateID: .hidSystemState), mouseType: type,
                              mouseCursorPosition: at, mouseButton: button) else { fail("无法创建鼠标事件") }
    event.setIntegerValueField(.mouseEventClickState, value: Int64(clicks))
    event.flags = flags
    event.post(tap: .cghidEventTap)
    usleep(20_000)
}

func click(_ options: Options) {
    requirePostEventAccess()
    let (app, pid) = target(options)
    activate(app)
    let path = options.positional[1]
    let resolved = resolvePointTarget(app, pid, path)
    switch resolved.outcome {
    case .ok(let at):
        let (button, down, up): (CGMouseButton, CGEventType, CGEventType) = options.right
            ? (.right, .rightMouseDown, .rightMouseUp) : (.left, .leftMouseDown, .leftMouseUp)
        postMouse(.mouseMoved, at, .left)
        for index in 1...options.count {
            postMouse(down, at, button, clicks: index, flags: options.modifiers)
            postMouse(up, at, button, clicks: index, flags: options.modifiers)
        }
        print("\(options.right ? "right-click" : "click")\t\(path)")
    case .unavailable(let reason):
        let canFallbackPress = !options.right && options.count == 1 && options.modifiers.isEmpty
        guard canFallbackPress else {
            fail("\(reason)（右键/多次点击/修饰键点击不支持回退到 \(kAXPressAction)）")
        }
        let available = actions(resolved.element)
        if !available.names.isEmpty && !available.names.contains(kAXPressAction) {
            fail("\(reason)；且 \(path) 不支持回退动作 \(kAXPressAction)（可用动作：\(available.names.joined(separator: ", "))）")
        }
        let pressError = AXUIElementPerformAction(resolved.element, kAXPressAction as CFString)
        guard pressError == .success else {
            fail("\(reason)；回退执行 \(kAXPressAction) 亦失败：AXError \(pressError.rawValue)")
        }
        let scrollNote = resolved.scrolled ? "（已先尝试 AXScrollToVisible）" : ""
        let roleNote = menuRoles.contains(resolved.attributes.role) ? "菜单元素 " : ""
        FileHandle.standardError.write(
            Data("提示：\(roleNote)\(path) 坐标点击不可用（\(reason)）\(scrollNote)，已回退执行 \(kAXPressAction)\n".utf8)
        )
        print("click\t\(path)\tfallback=\(kAXPressAction)")
    }
}

func clickPoint(_ options: Options) {
    requirePostEventAccess()
    let (app, pid) = target(options)
    activate(app)
    let resolved = resolve(app, options.positional[1])
    guard resolved.attributes.role == "AXWindow", let frame = resolved.attributes.frame,
          let x = Double(options.positional[2]), let y = Double(options.positional[3]),
          (0...1).contains(x), (0...1).contains(y) else { fail("click-point 须使用窗口及 0 到 1 的相对坐标") }
    let at = CGPoint(x: frame.minX + frame.width * x, y: frame.minY + frame.height * y)
    var hit: AXUIElement?
    let error = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(at.x), Float(at.y), &hit)
    guard error == .success, let hit else { fail("无法核实坐标位置所属进程") }
    var owner: pid_t = 0
    AXUIElementGetPid(hit, &owner)
    guard owner == pid else { fail("坐标位置被其他 App 遮挡") }
    postMouse(.mouseMoved, at, .left)
    postMouse(.leftMouseDown, at, .left)
    postMouse(.leftMouseUp, at, .left)
    print("click-point\t\(options.positional[1])\t\(x),\(y)")
}

func hover(_ options: Options) {
    requirePostEventAccess()
    let (app, pid) = target(options)
    activate(app)
    let path = options.positional[1], at = point(app, pid, path)
    // 先移到旁边再移入，触发 tracking area 的进入事件。
    postMouse(.mouseMoved, CGPoint(x: at.x - 8, y: at.y - 8), .left)
    postMouse(.mouseMoved, at, .left)
    usleep(useconds_t(options.seconds * 1_000_000))
    print("hover\t\(path)")
}

func drag(_ options: Options) {
    requirePostEventAccess()
    let (app, pid) = target(options)
    activate(app)
    let from = point(app, pid, options.positional[1]), to = point(app, pid, options.positional[2])
    postMouse(.mouseMoved, from, .left)
    postMouse(.leftMouseDown, from, .left)
    for step in 1...12 {
        let ratio = CGFloat(step) / 12
        postMouse(.leftMouseDragged, CGPoint(x: from.x + (to.x - from.x) * ratio, y: from.y + (to.y - from.y) * ratio), .left)
    }
    postMouse(.leftMouseUp, to, .left)
    print("drag\t\(options.positional[1])\t\(options.positional[2])")
}

let arguments = Array(CommandLine.arguments.dropFirst())
let rest = Array(arguments.dropFirst())
switch arguments.first {
case "ready": ready(parse(rest, positional: 1))
case "dump": await dumpAX(parse(rest, positional: 1))
case "perform": perform(parse(rest, positional: 2))
case "set": setAttribute(parse(rest, positional: 3))
case "key": key(parse(rest, positional: 2))
case "key-global": key(parse(rest, positional: 2), global: true)
case "type": typeText(parse(rest, positional: 2))
case "click": click(parse(rest, positional: 2))
case "click-point": clickPoint(parse(rest, positional: 4))
case "hover": hover(parse(rest, positional: 2))
case "drag": drag(parse(rest, positional: 3))
case "-h", "--help": print(usage)
default: fail(usage)
}
