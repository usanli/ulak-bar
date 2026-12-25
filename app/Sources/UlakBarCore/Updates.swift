import CryptoKit
import Foundation

/// New versions on GitHub: whether there is one, and putting it in the place of this app.
public struct Updates: Sendable {
    public static let page = URL(string: "https://github.com/usanli/ulak-bar/releases")!
    static let identifier = "app.ulak.bar"

    private let page: URL
    private let session: URLSession

    /// `page` is the releases page.
    public init(page: URL = Updates.page) {
        self.page = page
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpAdditionalHeaders = ["User-Agent": "Ulak-Bar"]
        configuration.timeoutIntervalForRequest = 30
        session = URLSession(configuration: configuration)
    }

    /// The latest version when it is newer than `version`.
    ///
    /// The address `latest` leads to the page of the newest release, whose name is the version.
    /// GitHub's API says the same, but counts the requests of an address, which a company shares.
    public func newer(than version: String) async throws -> String? {
        var request = URLRequest(url: page.appendingPathComponent("latest"))
        request.httpMethod = "HEAD"
        let (_, response) = try await session.data(for: request)
        guard let found = response.url.flatMap(Self.version), Self.isNewer(found, than: version)
        else { return nil }
        return found
    }

    /// `0.5.0` of `…/releases/tag/v0.5.0`.
    static func version(of release: URL) -> String? {
        let name = release.lastPathComponent
        guard release.deletingLastPathComponent().lastPathComponent == "tag",
            name.range(of: #"^v\d{1,6}(\.\d{1,6}){1,3}$"#, options: .regularExpression) != nil
        else { return nil }
        return String(name.dropFirst())
    }

    static func isNewer(_ version: String, than other: String) -> Bool {
        let (new, old) = (numbers(version), numbers(other))
        for index in 0..<max(new.count, old.count) {
            let (a, b) = (index < new.count ? new[index] : 0, index < old.count ? old[index] : 0)
            if a != b { return a > b }
        }
        return false
    }

    private static func numbers(_ version: String) -> [Int] {
        version.split(separator: ".").map { Int($0) ?? 0 }
    }

    /// Download `version`, check it and put it where `app` is. Until all of that worked, `app` stays.
    public func install(_ version: String, over app: URL) async throws {
        let files = FileManager.default
        let release = page.appendingPathComponent("download/v\(version)")
        let zip = try await fetch(release.appendingPathComponent("Ulak-Bar.zip"))
        let sum = try await fetch(release.appendingPathComponent("Ulak-Bar.zip.sha256"))
        let expected = String(decoding: sum, as: UTF8.self).prefix { !$0.isWhitespace }.lowercased()
        let actual = SHA256.hash(data: zip).map { String(format: "%02x", $0) }.joined()
        guard expected == actual else { throw ServerError("the download is damaged") }

        // A folder on the disk of the app, so that the last step is a move.
        let work = try files.url(
            for: .itemReplacementDirectory, in: .userDomainMask, appropriateFor: app, create: true)
        defer { try? files.removeItem(at: work) }
        let archive = work.appendingPathComponent("Ulak-Bar.zip")
        try zip.write(to: archive)
        try await Self.run("/usr/bin/ditto", "-x", "-k", archive.path, work.path)
        let new = work.appendingPathComponent("Ulak Bar.app")
        try await Self.run("/usr/bin/codesign", "--verify", "--strict", new.path)
        let info = NSDictionary(contentsOf: new.appendingPathComponent("Contents/Info.plist"))
        guard info?["CFBundleIdentifier"] as? String == Self.identifier,
            info?["CFBundleShortVersionString"] as? String == version
        else { throw ServerError("the download is not Ulak Bar \(version)") }
        _ = try files.replaceItemAt(app, withItemAt: new, options: .usingNewMetadataOnly)
    }

    /// Open `app` once this process has ended.
    public static func reopen(_ app: URL) throws {
        let shell = Process()
        shell.executableURL = URL(fileURLWithPath: "/bin/sh")
        shell.arguments = [
            "-c", "while kill -0 \"$1\" 2>/dev/null; do sleep 0.2; done; exec open \"$2\"", "sh",
            String(ProcessInfo.processInfo.processIdentifier), app.path,
        ]
        try shell.run()
    }

    private func fetch(_ url: URL) async throws -> Data {
        let (data, response) = try await session.data(from: url)
        if let status = (response as? HTTPURLResponse)?.statusCode, status != 200 {
            throw ServerError("the download failed (HTTP \(status))")
        }
        return data
    }

    private static func run(_ program: String, _ arguments: String...) async throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: program)
        process.arguments = arguments
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let status = try await withCheckedThrowingContinuation {
            (done: CheckedContinuation<Int32, Error>) in
            process.terminationHandler = { done.resume(returning: $0.terminationStatus) }
            do { try process.run() } catch {
                process.terminationHandler = nil
                done.resume(throwing: error)
            }
        }
        guard status == 0 else { throw ServerError("the download is damaged") }
    }
}
