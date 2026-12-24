import Foundation

public struct ServerError: Error, CustomStringConvertible {
    public var description: String
    public init(_ description: String) { self.description = description }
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
            ]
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
        try? FileManager.default.removeItem(at: scratch)
    }

    public func poll(after: Int, version: Int) async throws -> PollResult {
        let data = try await call("/api/poll?after=\(after)&version=\(version)&wait=20", nil)
        return try JSONDecoder().decode(PollResult.self, from: data)
    }

    public func command(_ name: String, _ payload: [String: String]) async throws {
        _ = try await call("/api/command", ["name": name, "payload": payload])
    }

    public func answer(_ id: Int, _ value: String) async throws {
        _ = try await call("/api/answer", ["id": id, "value": value])
    }

    private func call(_ path: String, _ body: [String: Any]?) async throws -> Data {
        guard let url = URL(string: path, relativeTo: base) else { throw ServerError("bad path") }
        var request = URLRequest(url: url)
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
            throw ServerError(said?["error"] as? String ?? "ulak: HTTP \(status)")
        }
        return data
    }
}
