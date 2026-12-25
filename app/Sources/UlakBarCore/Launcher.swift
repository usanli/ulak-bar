import Foundation

/// Finds what starts the engine: the one in the app with a Python for it, or one the user named.
public enum Launcher {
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
