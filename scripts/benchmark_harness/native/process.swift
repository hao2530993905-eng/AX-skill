import AppKit
import Darwin
import Foundation

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}
func emit(_ value: Any) {
    do {
        let data = try JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
        FileHandle.standardOutput.write(data + Data([10]))
    } catch { fail(error.localizedDescription) }
}
func canonicalPath(_ url: URL?) -> String {
    guard let url else { return "" }
    if let resolved = Darwin.realpath(url.path, nil) {
        defer { free(resolved) }
        return String(cString: resolved)
    }
    return url.resolvingSymlinksInPath().path
}
func identity(_ app: NSRunningApplication) -> [String: Any] {
    ["pid": Int(app.processIdentifier), "bundle_id": app.bundleIdentifier ?? "",
     "app_path": canonicalPath(app.bundleURL),
     "executable": canonicalPath(app.executableURL),
     "terminated": app.isTerminated]
}
func resolveApp(pidArg: String, appPathArg: String?) -> (pid: Int32, app: NSRunningApplication)? {
    guard let pid = Int32(pidArg), let app = NSRunningApplication(processIdentifier: pid) else {
        return nil
    }
    if let expected = appPathArg {
        guard canonicalPath(app.bundleURL) == canonicalPath(URL(fileURLWithPath: expected)) else {
            return nil
        }
    }
    return (pid, app)
}
let args = Array(CommandLine.arguments.dropFirst())
guard let op = args.first else {
    fail("用法：process list [EXECUTABLE]|launch REQUEST.json|ready PID [APP_PATH]|windows PID [APP_PATH]|stop PID APP_PATH|quit PID [APP_PATH]|kill PID [APP_PATH]")
}
switch op {
case "list":
    if args.count == 1 {
        emit(NSWorkspace.shared.runningApplications.map(identity))
    } else if args.count == 2 {
        let executable = canonicalPath(URL(fileURLWithPath: args[1]))
        var pids = [pid_t](repeating: 0, count: Int(proc_listallpids(nil, 0)) + 64)
        let count = proc_listallpids(&pids, Int32(pids.count * MemoryLayout<pid_t>.stride))
        guard count >= 0 else { fail("无法读取进程列表") }
        var path = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
        let processIDs = pids.prefix(Int(count)).filter {
            $0 > 1 && proc_pidpath($0, &path, UInt32(path.count)) > 0 && String(cString: path) == executable
        }.map { Int($0) }
        // NSWorkspace can observe a newly launched App before proc_listallpids
        // exposes it through the filter above. Require the same resolved path.
        let workspaceIDs = NSWorkspace.shared.runningApplications.compactMap { app -> Int? in
            guard app.processIdentifier > 1,
                  canonicalPath(app.executableURL) == executable else { return nil }
            return Int(app.processIdentifier)
        }
        emit(Array(Set(processIDs + workspaceIDs)).sorted())
    } else {
        fail("list 最多接受一个可执行文件路径参数")
    }
case "launch":
    guard args.count == 2 else { fail("launch 缺少请求文件") }
    do {
        let data = try Data(contentsOf: URL(fileURLWithPath: args[1]))
        guard let spec = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let path = (spec["path"] as? String) ?? (spec["app_path"] as? String) else { fail("launch 请求无效") }
        let arguments: [String]
        if let rawArgs = spec["arguments"] {
            guard let parsed = rawArgs as? [String] else { fail("launch arguments 无效") }
            arguments = parsed
        } else {
            arguments = []
        }
        let environment: [String: String]
        if let rawEnv = spec["environment"] {
            guard let parsed = rawEnv as? [String: String] else { fail("launch environment 无效") }
            environment = parsed
        } else {
            environment = [:]
        }
        let activate: Bool
        if let rawActivate = spec["activate"] {
            guard let parsed = rawActivate as? Bool else { fail("launch activate 无效") }
            activate = parsed
        } else {
            activate = true
        }
        let config = NSWorkspace.OpenConfiguration()
        config.arguments = arguments
        config.environment = environment
        config.activates = activate
        config.createsNewApplicationInstance = true
        let lock = NSLock()
        let semaphore = DispatchSemaphore(value: 0)
        var launched: [String: Any]?
        var launchError: String?
        NSWorkspace.shared.openApplication(at: URL(fileURLWithPath: path).resolvingSymlinksInPath(), configuration: config) { app, error in
            lock.lock()
            if let error {
                launchError = error.localizedDescription
            } else if let app, app.processIdentifier > 0 {
                launched = identity(app)
            } else {
                launchError = "启动未返回有效进程"
            }
            lock.unlock()
            semaphore.signal()
        }
        let deadline = Date().addingTimeInterval(30)
        var signaled = false
        while Date() < deadline {
            if semaphore.wait(timeout: .now()) == .success {
                signaled = true
                break
            }
            RunLoop.current.run(until: Date().addingTimeInterval(0.02))
        }
        guard signaled else { fail("启动超时") }
        lock.lock()
        let errorMessage = launchError
        let result = launched
        lock.unlock()
        if let errorMessage { fail(errorMessage) }
        guard let result else { fail("启动未返回有效进程") }
        emit(result)
    } catch { fail(error.localizedDescription) }
case "ready":
    guard (2...3).contains(args.count),
          let target = resolveApp(pidArg: args[1], appPathArg: args.count == 3 ? args[2] : nil)
    else { fail("就绪检查目标身份不符") }
    let (pid, app) = target
    let deadline = Date().addingTimeInterval(10)
    while !app.isFinishedLaunching && !app.isTerminated && Date() < deadline {
        RunLoop.current.run(until: Date().addingTimeInterval(0.02))
    }
    guard app.isFinishedLaunching && !app.isTerminated else { fail("目标进程未完成启动") }
    emit(["pid": Int(pid), "ready": true, "ax_used": false])
case "windows":
    guard (2...3).contains(args.count),
          let target = resolveApp(pidArg: args[1], appPathArg: args.count == 3 ? args[2] : nil),
          !target.app.isTerminated else { fail("窗口清单目标身份不符") }
    let pid = target.pid
    guard let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
        as? [[String: Any]] else { fail("无法读取窗口清单") }
    let filtered = windows.filter { ($0[kCGWindowOwnerPID as String] as? Int) == Int(pid) }
        .map { window -> [String: Any] in
            guard let id = window[kCGWindowNumber as String] as? Int,
                  let bounds = window[kCGWindowBounds as String] as? [String: Any] else { fail("窗口 ID 或边界缺失") }
            return ["id": id, "owner_pid": Int(pid), "bounds": bounds]
        }
    emit(["pid": Int(pid), "windows": filtered, "ax_used": false])
case "stop":
    guard args.count == 3, let target = resolveApp(pidArg: args[1], appPathArg: args[2])
    else { fail("目标进程不存在或身份已变化") }
    let (pid, app) = target
    guard app.terminate() else { fail("App 拒绝正常退出") }
    let deadline = Date().addingTimeInterval(10)
    while !app.isTerminated && Date() < deadline { RunLoop.current.run(until: Date().addingTimeInterval(0.05)) }
    guard app.isTerminated else { fail("App 正常退出超时，可能存在保存对话框") }
    emit(["pid": Int(pid), "terminated": true])
case "quit":
    guard (2...3).contains(args.count),
          let target = resolveApp(pidArg: args[1], appPathArg: args.count == 3 ? args[2] : nil)
    else { fail("目标进程不存在或身份已变化") }
    guard target.app.terminate() else { fail("App 拒绝正常退出") }
    emit(["requested": true])
case "kill":
    guard (2...3).contains(args.count),
          let target = resolveApp(pidArg: args[1], appPathArg: args.count == 3 ? args[2] : nil)
    else { fail("目标进程不存在或身份已变化") }
    let (pid, app) = target
    guard app.forceTerminate() || Darwin.kill(pid, SIGKILL) == 0 else { fail("强制终止目标进程失败") }
    let deadline = Date().addingTimeInterval(5)
    while !app.isTerminated && Date() < deadline { RunLoop.current.run(until: Date().addingTimeInterval(0.05)) }
    guard app.isTerminated else { fail("目标进程强制终止超时") }
    emit(["pid": Int(pid), "killed": true, "requested": true, "signal": "SIGKILL"])
default: fail("未知命令 \(op)")
}
