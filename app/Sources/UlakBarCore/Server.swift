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

/// The engine as a program of its own, and its JSON API (engine/ulak/app/server.py).
public final class Server: @unchecked Sendable {
    private let process = Process()
    private var base = URL(string: "http://127.0.0.1")!
    private var token = ""
    private let session: URLSession

    /// `command` starts the engine; `home` is a folder with no project in it.
    public init(command: [String], environment: [String: String], home: URL) {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.connectionProxyDictionary = [:]
        configuration.timeoutIntervalForRequest = 60
        session = URLSession(configuration: configuration)
        process.executableURL = URL(fileURLWithPath: command[0])
        process.arguments = Array(command.dropFirst())
        process.environment = environment.merging(
            ["PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"], uniquingKeysWith: { _, new in new })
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
    }

    public func poll(after: Int, version: Int) async throws -> PollResult {
        let data = try await call("/api/poll?after=\(after)&version=\(version)&wait=20", nil)
        return try JSONDecoder().decode(PollResult.self, from: data)
    }

    public func command(_ name: String, _ payload: [String: String]) async throws {
        _ = try await call("/api/command", ["name": name, "payload": payload])
    }

    /// The message sizes in force.
    public func sizes() async throws -> Sizes {
        try JSONDecoder().decode(Settings.self, from: try await call("/api/settings", nil)).limits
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

    public func memory() async throws -> Memory {
        try JSONDecoder().decode(Memory.self, from: try await call("/api/memory", nil))
    }

    /// What the user does on the Memory page; the answer has a `note`, `text` or `path`.
    public func memory(_ action: String, _ values: [String: Any]) async throws -> MemoryAnswer {
        let body = values.merging(["action": action]) { _, new in new }
        return try JSONDecoder().decode(MemoryAnswer.self, from: try await call("/api/memory", body))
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

/// The message sizes; a server without a folder has them too.
extension Server {
    /// Save one size; throws ulak's reason when it refuses.
    public func set(_ what: String, _ value: Int) async throws {
        _ = try await call("/api/size", ["what": what, "value": String(value)])
    }

    /// The text of a size check, to be sent to the chat.
    public func measure(_ what: String) async throws -> String {
        struct Check: Decodable { var text: String }
        return try JSONDecoder().decode(
            Check.self, from: try await call("/api/measure", ["what": what])
        ).text
    }

    /// What the chat's answer to the check says.
    public func measured(_ what: String, _ reply: String) async throws -> Measure {
        try JSONDecoder().decode(
            Measure.self, from: try await call("/api/measure", ["what": what, "reply": reply]))
    }
}
