import Foundation
import Testing

@testable import UlakBarCore

/// The whole relay against a real ulak. Set ULAK_BAR_TEST_ULAK to a launcher to run it.
private let launcher = ProcessInfo.processInfo.environment["ULAK_BAR_TEST_ULAK"]

@MainActor
private func until(_ what: String, _ ok: () -> Bool) async throws {
    for _ in 0..<150 {
        if ok() { return }
        try await Task.sleep(nanoseconds: 100_000_000)
    }
    throw ServerError("timed out: \(what)")
}

@MainActor
@Test(.enabled(if: launcher != nil))
func aTaskRunsFromTheClipboardOnly() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    let project = base.appendingPathComponent("proje ğüş")
    let home = base.appendingPathComponent("home")
    try files.createDirectory(at: project.appendingPathComponent(".git"), withIntermediateDirectories: true)
    try files.createDirectory(at: home, withIntermediateDirectories: true)
    let source = project.appendingPathComponent("calc.py")
    try "def add(a, b):\n    return a - b\n".write(to: source, atomically: true, encoding: .utf8)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path

    var clipboard = ""
    let driver = Driver()
    driver.place = { clipboard = $0 }
    defer { driver.stop() }
    driver.open(project.path, command: [launcher!], environment: environment, home: home)

    try await until("first request") { driver.flow.light == .pasteAndType || driver.flow.light == .trouble }
    #expect(driver.flow.detail.isEmpty || driver.flow.light == .pasteAndType, "\(driver.flow.detail)")
    #expect(clipboard.hasPrefix("# ulak t1 "))
    #expect(clipboard.contains(Flow.messageBelow))

    let fence = "````"
    driver.copied(
        "@@ REPLY t1\n\n\(fence)\n@@ EDIT calc.py\n@@ SEARCH\n    return a - b\n@@ REPLACE\n"
            + "    return a + b\n@@ END\n\(fence)\n\n\(fence)\n@@ RUN echo merhaba\n\(fence)\n")
    try await until("approval") { driver.flow.light == .approval }
    #expect(driver.flow.prompt?.text.contains("echo merhaba") == true)
    driver.answer("y")
    try await until("second request") { clipboard.hasPrefix("# ulak t2") }
    #expect(driver.flow.light == .paste)
    #expect(clipboard.contains("merhaba"))
    #expect(try String(contentsOf: source, encoding: .utf8).contains("a + b"))

    driver.copied("@@ REPLY t2\n\n\(fence)\n@@ ASK\nTests too?\n@@ END\n\(fence)\n")
    try await until("the answer's request") { clipboard.hasPrefix("# ulak t3") }
    #expect(driver.flow.light == .pasteAndType)
    #expect(clipboard.contains(Flow.messageBelow))

    driver.copied("@@ REPLY t3\n\n\(fence)\n@@ DONE\nadd returns the sum.\n@@ END\n\(fence)\n")
    try await until("done") { driver.flow.light == .done }
    driver.press()
    try await until("the next task") { clipboard.hasPrefix("# ulak t4") }
    #expect(driver.flow.light == .pasteAndType)
}
