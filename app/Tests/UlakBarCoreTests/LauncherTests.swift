import Foundation
import Testing

@testable import UlakBarCore

@Test func findsAnEngineThatCanRun() throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    func make(_ name: String) throws -> String {
        let url = base.appendingPathComponent(name)
        try files.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        files.createFile(atPath: url.path, contents: Data(), attributes: [.posixPermissions: 0o755])
        return url.path
    }
    let bin = base.appendingPathComponent("bin").path
    func find(_ named: String? = nil, _ bundled: String? = nil) -> [String]? {
        Launcher.command(named: named, bundled: bundled, path: bin, extra: [])
    }
    #expect(find() == nil)
    let bundled = try make("app/ulak.pyz")
    _ = try make("bin/python3")
    #expect(find(nil, bundled) == nil)
    let python = try make("bin/python3.12")
    #expect(find(nil, bundled) == [python, bundled])
    let named = try make("mine/ulak")
    #expect(find(named, bundled) == [named])
}
