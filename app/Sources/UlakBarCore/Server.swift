import Foundation

public struct ServerError: Error, CustomStringConvertible {
    public var description: String
    /// ulak refused because it is busy or something changed since.
    public var conflict = false
    public init(_ description: String, conflict: Bool = false) {
        self.description = description
        self.conflict = conflict
    }
}

/// One `ulak gui` run without a browser, and its JSON API (ulak/web/server.py).
///
/// ulak gets a private file as its clipboard, so only this app touches the real one.
public final class Server: @unchecked Sendable {
    private let process = Process()
    private let scratch: URL
    private var base = URL(string: "http://127.0.0.1")!
    private var token = ""
    private let session: URLSession

    /// `command` is the ulak launcher and its fixed arguments; `home` a folder with no project in it.
    public init(command: [String], environment: [String: String], home: URL) throws {
        scratch = FileManager.default.temporaryDirectory
            .appendingPathComponent("ulak-bar-\(UUID().uuidString)")
        try FileManager.default.createDirectory(
            at: scratch, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let configuration = URLSessionConfiguration.ephemeral
        configuration.connectionProxyDictionary = [:]
        configuration.timeoutIntervalForRequest = 60
        session = URLSession(configuration: configuration)
        let clipboard = scratch.appendingPathComponent("clipboard.txt")
        try Data().write(to: clipboard)
        process.executableURL = URL(fileURLWithPath: command[0])
        process.arguments =
            command.dropFirst() + [
                "--backend", "clipboard", "--clipboard-file", clipboard.path, "gui", "--no-browser",
                "--plain-replies", "--app-approval",
            ]
        process.environment = environment.merging(
            [
                "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1",
                // One browser chat goes on over many tasks, and the user sends every text by hand.
                "ULAK_AUTO_MAX_ITERATIONS": "500", "ULAK_AUTO_MAX_TURNS": "1000",
            ], uniquingKeysWith: { _, new in new })
        process.currentDirectoryURL = home
        process.standardInput = FileHandle.nullDevice
    }

    /// Run ulak and wait for the address it prints.
    public func start() async throws {
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let output = pipe.fileHandleForReading
        let (address, said): (String?, String) = await withCheckedContinuation { done in
            DispatchQueue.global().async {
                var text = ""
                while true {
                    let data = output.availableData
                    if data.isEmpty { break }
                    text += String(decoding: data, as: UTF8.self)
                    if let found = Server.address(in: text) {
                        done.resume(returning: (found, text))
                        // Keep the pipe empty, so that ulak never blocks on it.
                        while !output.availableData.isEmpty {}
                        return
                    }
                }
                done.resume(returning: (nil, text))
            }
        }
        guard let address, let hash = address.range(of: "/#t="),
            let url = URL(string: String(address[..<hash.lowerBound]))
        else {
            stop()
            throw ServerError(said.trimmingCharacters(in: .whitespacesAndNewlines))
        }
        base = url
        token = String(address[hash.upperBound...])
    }

    static func address(in text: String) -> String? {
        for line in text.components(separatedBy: "\n").dropLast() {
            if let start = line.range(of: "http://127.0.0.1:"), line.contains("/#t=") {
                return line[start.lowerBound...].trimmingCharacters(in: .whitespaces)
            }
        }
        return nil
    }

    public var running: Bool { process.isRunning }

    public func stop() {
        if process.isRunning { process.terminate() }
        session.invalidateAndCancel()
        try? FileManager.default.removeItem(at: scratch)
    }

    public func poll(after: Int, version: Int) async throws -> PollResult {
        let data = try await call("/api/poll?after=\(after)&version=\(version)&wait=20", nil)
        return try JSONDecoder().decode(PollResult.self, from: data)
    }

    public func command(_ name: String, _ payload: [String: String]) async throws {
        _ = try await call("/api/command", ["name": name, "payload": payload])
    }

    /// The message sizes in force, and the check that measures one when it is open.
    public func sizes() async throws -> Sizes {
        try JSONDecoder().decode(Settings.self, from: try await call("/api/settings", nil)).limits
    }

    /// What ulak put on its private clipboard, such as a size check.
    public func clipboard() throws -> String {
        try String(contentsOf: scratch.appendingPathComponent("clipboard.txt"), encoding: .utf8)
    }

    public func answer(_ id: Int, _ value: String) async throws {
        _ = try await call("/api/answer", ["id": id, "value": value])
    }

    public func review() async throws -> Review {
        try JSONDecoder().decode(Review.self, from: try await call("/api/review", nil))
    }

    public func diff(_ path: String) async throws -> Review.File {
        let data = try await call("/api/review", ["action": "diff", "path": path])
        return try JSONDecoder().decode(Review.File.self, from: data)
    }

    /// Undo, bring back or commit. The hooks of a commit may take minutes.
    public func review(_ action: String, _ values: [String: Any]) async throws -> ReviewResult {
        let body = values.merging(["action": action]) { _, new in new }
        return try JSONDecoder().decode(
            ReviewResult.self, from: try await call("/api/review", body, timeout: 400))
    }

    private func call(_ path: String, _ body: [String: Any]?, timeout: Double = 60) async throws -> Data {
        guard let url = URL(string: path, relativeTo: base) else { throw ServerError("bad path") }
        var request = URLRequest(url: url, timeoutInterval: timeout)
        request.setValue(token, forHTTPHeaderField: "X-Ulak-Token")
        if let body {
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, response) = try await session.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let said = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            throw ServerError(said?["error"] as? String ?? "ulak: HTTP \(status)", conflict: status == 409)
        }
        return data
    }
}

/// Settings, on a server of their own that has no folder open.
extension Server {
    /// Save one size; throws ulak's reason when it refuses.
    public func set(_ what: String, _ value: Int) async throws {
        _ = try await run("limit_set", ["what": what, "value": String(value)])
    }

    /// The text of a size check, to be sent to the chat.
    public func measure(_ what: String) async throws -> String {
        _ = try await run("measure", ["what": what])
        return try clipboard()
    }

    /// What the chat's answer to the check says.
    public func measured(_ reply: String) async throws -> Measure.Result {
        guard let result = try await run("measure_check", ["text": reply]).state.measure?.result
        else { throw ServerError("no result") }
        return result
    }

    /// Run a command and wait until ulak has carried it out: its last block tells.
    private func run(_ name: String, _ payload: [String: String]) async throws -> PollResult {
        let before = try await poll(after: 0, version: -1).blocks.last?.seq ?? 0
        try await command(name, payload)
        for _ in 0..<200 {
            let now = try await poll(after: before, version: -1)
            if !now.blocks.isEmpty, !now.state.busy {
                if let error = now.blocks.last(where: { $0.kind == "error" }) {
                    throw ServerError(error.text)
                }
                return now
            }
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        throw ServerError("ulak did not answer")
    }
}
