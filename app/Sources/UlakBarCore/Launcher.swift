import Foundation

/// Finds the ulak to run: the one named by the user, the one in the app, an installed one.
public enum Launcher {
    /// ulak needs Python 3.11 or newer; the `python3` of macOS itself is older.
    static let pythons = ["python3.13", "python3.14", "python3.12", "python3.11", "python3.15"]

    /// The command and its fixed arguments, nil when there is none that can run.
    public static func command(
        named: String?, bundled: String?, path: String, home: String,
        extra: [String] = ["/opt/homebrew/bin", "/usr/local/bin"]
    ) -> [String]? {
        let files = FileManager.default
        if let named, files.isExecutableFile(atPath: named) { return [named] }
        let folders = path.split(separator: ":").map(String.init) + extra
        if let bundled, files.fileExists(atPath: bundled) {
            for name in pythons {
                for folder in folders where files.isExecutableFile(atPath: "\(folder)/\(name)") {
                    return ["\(folder)/\(name)", bundled]
                }
            }
        }
        let installed = (["\(home)/.local/bin"] + folders).map { "\($0)/ulak" }
        return installed.first { files.isExecutableFile(atPath: $0) }.map { [$0] }
    }
}
