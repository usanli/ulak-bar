import CryptoKit
import Foundation
import Testing

@testable import UlakBarCore

@Test func newerVersions() {
    for (new, old) in [("0.5.0", "0.4.0"), ("0.10.0", "0.9.9"), ("1.0", "0.9.9"), ("0.5.0.1", "0.5.0")] {
        #expect(Updates.isNewer(new, than: old))
        #expect(!Updates.isNewer(old, than: new))
    }
    #expect(!Updates.isNewer("0.5", than: "0.5.0"))
}

@Test func theVersionIsInTheAddressOfTheRelease() {
    func version(_ end: String) -> String? {
        Updates.version(of: Updates.page.appendingPathComponent(end))
    }
    #expect(version("tag/v0.5.0") == "0.5.0")
    // Without a release GitHub shows the list; a sign-in page of a network has any address.
    for end in ["", "latest", "tag/nightly", "tag/v0.5.0-beta", "v0.5.0", "tag/v1"] {
        #expect(version(end) == nil)
    }
}

/// A release in a folder, with an app that says `version`, and an installed 0.4.0 next to it.
private struct Fake {
    let base = FileManager.default.temporaryDirectory
        .appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    var app: URL { base.appendingPathComponent("Applications/Ulak Bar.app") }
    var release: URL { base.appendingPathComponent("releases/download/v0.5.0") }
    var updates: Updates { Updates(page: base.appendingPathComponent("releases")) }

    init(version: String = "0.5.0", identifier: String = "app.ulak.bar") throws {
        try make(app, "0.4.0", "app.ulak.bar")
        let new = base.appendingPathComponent("new/Ulak Bar.app")
        try make(new, version, identifier)
        try FileManager.default.createDirectory(at: release, withIntermediateDirectories: true)
        try pack(new)
    }

    func make(_ app: URL, _ version: String, _ identifier: String) throws {
        let programs = app.appendingPathComponent("Contents/MacOS")
        try FileManager.default.createDirectory(at: programs, withIntermediateDirectories: true)
        try FileManager.default.copyItem(
            at: URL(fileURLWithPath: "/usr/bin/true"), to: programs.appendingPathComponent("UlakBar"))
        let info: NSDictionary = [
            "CFBundleIdentifier": identifier, "CFBundleShortVersionString": version,
            "CFBundleExecutable": "UlakBar", "CFBundlePackageType": "APPL",
        ]
        try info.write(to: app.appendingPathComponent("Contents/Info.plist"))
        try run("/usr/bin/codesign", "--force", "--sign", "-", app.path)
    }

    func pack(_ app: URL) throws {
        let zip = release.appendingPathComponent("Ulak-Bar.zip")
        try run("/usr/bin/ditto", "-c", "-k", "--norsrc", "--keepParent", app.path, zip.path)
        let sum = SHA256.hash(data: try Data(contentsOf: zip)).map { String(format: "%02x", $0) }
        try Data((sum.joined() + "  Ulak-Bar.zip\n").utf8)
            .write(to: release.appendingPathComponent("Ulak-Bar.zip.sha256"))
    }

    func run(_ program: String, _ arguments: String...) throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: program)
        process.arguments = arguments
        process.standardError = FileHandle.nullDevice
        try process.run()
        process.waitUntilExit()
        #expect(process.terminationStatus == 0)
    }

    var installed: String? {
        NSDictionary(contentsOf: app.appendingPathComponent("Contents/Info.plist"))?[
            "CFBundleShortVersionString"] as? String
    }

    func remove() { try? FileManager.default.removeItem(at: base) }
}

@Test func anUpdateTakesThePlaceOfTheApp() async throws {
    let fake = try Fake()
    defer { fake.remove() }
    try await fake.updates.install("0.5.0", over: fake.app)
    #expect(fake.installed == "0.5.0")
    try fake.run("/usr/bin/codesign", "--verify", "--strict", fake.app.path)
    let left = try FileManager.default.contentsOfDirectory(
        atPath: fake.app.deletingLastPathComponent().path)
    #expect(left == ["Ulak Bar.app"])
}

@Test func aDamagedOrOtherDownloadChangesNothing() async throws {
    let damaged = try Fake()
    defer { damaged.remove() }
    let zip = damaged.release.appendingPathComponent("Ulak-Bar.zip")
    try (try Data(contentsOf: zip) + Data([0])).write(to: zip)
    await #expect(throws: ServerError.self) {
        try await damaged.updates.install("0.5.0", over: damaged.app)
    }
    #expect(damaged.installed == "0.4.0")

    for other in [try Fake(version: "0.4.9"), try Fake(identifier: "app.other")] {
        defer { other.remove() }
        await #expect(throws: ServerError.self) {
            try await other.updates.install("0.5.0", over: other.app)
        }
        #expect(other.installed == "0.4.0")
    }

    // The checksum is right, but a file inside was changed after signing.
    let changed = try Fake()
    defer { changed.remove() }
    let app = changed.base.appendingPathComponent("new/Ulak Bar.app")
    let info = app.appendingPathComponent("Contents/Info.plist")
    try (try Data(contentsOf: info) + Data("\n".utf8)).write(to: info)
    try FileManager.default.removeItem(at: changed.release.appendingPathComponent("Ulak-Bar.zip"))
    try changed.pack(app)
    await #expect(throws: ServerError.self) {
        try await changed.updates.install("0.5.0", over: changed.app)
    }
    #expect(changed.installed == "0.4.0")
}
