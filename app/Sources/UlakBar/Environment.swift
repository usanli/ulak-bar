import Foundation
import UlakBarCore

/// Where the engine is and what it runs with.
enum Launch {
    static var noPython: String {
        words("Python 3.11 veya üstü gerekiyor.", "Python 3.11 or newer is needed.")
    }

    /// `defaults write app.ulak.bar ulak /path/to/launcher` names another engine.
    static func ulak(_ environment: [String: String]) -> [String]? {
        Launcher.command(
            named: UserDefaults.standard.string(forKey: "ulak"),
            bundled: Bundle.main.path(forResource: "ulak", ofType: "pyz"),
            path: environment["PATH"] ?? "")
    }

    /// An engine without a folder, for the settings and the memory.
    static func server() async throws -> Server {
        let environment = await environment()
        guard let ulak = ulak(environment) else { throw ServerError(noPython) }
        let server = Server(command: ulak, environment: environment, home: try home(environment))
        try await server.start()
        return server
    }

    /// A folder that is no project, so that ulak starts without opening one.
    static func home(_ environment: [String: String]) throws -> URL {
        let folder = Launcher.home(environment).appendingPathComponent("state/idle")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder
    }

    /// The environment of the user's terminal. An app started from the Finder has a
    /// short PATH, and the project's checks would not find their programs with it.
    static func environment() async -> [String: String] {
        var values = ProcessInfo.processInfo.environment
        if let path = await loginPath() { values["PATH"] = path }
        return values
    }

    private static func loginPath() async -> String? {
        await withCheckedContinuation { done in
            DispatchQueue.global().async {
                let mark = "ulak-bar-path:"
                let shell = Process()
                let pipe = Pipe()
                shell.executableURL = URL(
                    fileURLWithPath: ProcessInfo.processInfo.environment["SHELL"] ?? "/bin/zsh")
                shell.arguments = ["-lic", "printf '\\n\(mark)%s\\n' \"$PATH\""]
                shell.standardInput = FileHandle.nullDevice
                shell.standardOutput = pipe
                shell.standardError = FileHandle.nullDevice
                guard (try? shell.run()) != nil else {
                    done.resume(returning: nil)
                    return
                }
                // A start-up file that waits for something must not stop the app.
                DispatchQueue.global().asyncAfter(deadline: .now() + 5) {
                    if shell.isRunning { shell.terminate() }
                }
                let text = String(decoding: pipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
                let line = text.components(separatedBy: "\n").last { $0.hasPrefix(mark) }
                done.resume(returning: line.map { String($0.dropFirst(mark.count)) })
            }
        }
    }
}
