import AppKit
import ApplicationServices
import CoreGraphics

let screens = NSScreen.screens.map { screen -> [String: Any] in
    ["name": screen.localizedName, "width": screen.frame.width, "height": screen.frame.height,
     "scale": screen.backingScaleFactor, "color_space": screen.colorSpace?.localizedName ?? "unknown"]
}
let theme = NSApplication.shared.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? "dark" : "light"
let value: [String: Any] = [
    "locale": Locale.current.identifier, "timezone": TimeZone.current.identifier, "theme": theme, "screens": screens,
    "permissions": ["accessibility": AXIsProcessTrusted(), "post_event": CGPreflightPostEventAccess(),
                    "screen_recording": CGPreflightScreenCaptureAccess()]
]
let data = try JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys])
FileHandle.standardOutput.write(data)
