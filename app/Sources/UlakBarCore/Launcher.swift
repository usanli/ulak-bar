import Foundation

/// Finds what starts the engine: the one in the app with a Python for it, or one the user named.
public enum Launcher {
    /// ulak's own folder, as the engine finds it (engine/ulak/core/home.py, `ulak_home`).
    public static func home(_ environment: [String: String]) -> URL {
        for name in ["ULAK_HOME", "ULAK_CONFIG_DIR"] {
            if let path = environment[name], path.hasPrefix("/") { return URL(fileURLWithPath: path) }
        }
        if let base = environment["XDG_CONFIG_HOME"], base.hasPrefix("/") {
            return URL(fileURLWithPath: base).appendingPathComponent("ulak")
        }
        return URL(fileURLWithPath: environment["HOME"] ?? NSHomeDirectory())
            .appendingPathComponent(".config/ulak")
    }

    /// The engine needs Python 3.11 or newer; the `python3` of macOS itself is older.
    static let pythons = ["python3.13", "python3.14", "python3.12", "python3.11", "python3.15"]

    /// The command and its first arguments, nil when there is none that can run.
    public static func command(
        named: String?, bundled: String?, path: String,
        extra: [String] = ["/opt/homebrew/bin", "/usr/local/bin"]
    ) -> [String]? {
        let files = FileManager.default
        if let named, files.isExecutableFile(atPath: named) { return [named] }
        guard let bundled, files.fileExists(atPath: bundled) else { return nil }
        let folders = path.split(separator: ":").map(String.init) + extra
        for name in pythons {
            for folder in folders where files.isExecutableFile(atPath: "\(folder)/\(name)") {
                return ["\(folder)/\(name)", bundled]
            }
        }
        return nil
    }
}
