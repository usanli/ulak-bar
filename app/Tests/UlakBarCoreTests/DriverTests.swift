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

    #expect(!clipboard.contains("## Warnings"))
    #expect(!clipboard.contains("@@ DONE") && !clipboard.contains("@@ PLAN"))

    let fence = "````"
    driver.pasted()
    driver.copied(
        "I will fix the sign.\n\n\(fence)\n@@ REPLY t1\n@@ EDIT calc.py\n@@ SEARCH\n    return a - b\n"
            + "@@ REPLACE\n    return a + b\n@@ END\n@@ RUN echo merhaba\n\(fence)\n")
    try await until("approval") { driver.flow.light == .approval }
    #expect(driver.flow.prompt?.text.contains("echo merhaba") == true)
    driver.answer("y")
    try await until("second request") { clipboard.hasPrefix("# ulak t2") }
    #expect(driver.flow.light == .paste)
    #expect(clipboard.contains("merhaba"))
    #expect(try String(contentsOf: source, encoding: .utf8).contains("a + b"))

    // A size changes while the text waits; the relay goes on.
    driver.setSize("reply", 9000)
    driver.pasted()
    try await Task.sleep(nanoseconds: 500_000_000)
    driver.copied("\(fence)\n@@ REPLY t2\n@@ READ calc.py\n\(fence)\n")
    try await until("third request") { clipboard.hasPrefix("# ulak t3") }
    #expect(clipboard.contains("under 9,000 characters"))

    driver.setMode(.plan)
    try await until("the plan mode's request") { clipboard.contains(", mode plan)") }
    #expect(driver.flow.light == .pasteAndType)
    #expect(!clipboard.contains("@@ EDIT"))

    driver.newChat()
    let before = clipboard
    try await until("the new chat's request") { clipboard != before }
    #expect(clipboard.contains("(session "))

    // The app was closed; the folder goes on with the same browser chat and the same turn.
    let session = driver.flow.session
    let turn = clipboard.split(separator: " ")[2]
    driver.stop()
    clipboard = ""
    driver.open(
        project.path, session: session, command: [launcher!], environment: environment, home: home)
    try await until("the chat goes on") { driver.flow.light == .reply }
    #expect(clipboard.isEmpty)
    #expect(driver.flow.session == session)
    #expect(driver.flow.mode == .plan)
    driver.copied("\(fence)\n@@ REPLY \(turn)\n@@ READ calc.py\n\(fence)\n")
    try await until("the next text") { clipboard.contains("return a + b") }
}

@Test(.enabled(if: launcher != nil))
func sizesAreMeasuredAndKept() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    try files.createDirectory(at: base, withIntermediateDirectories: true)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    let server = try Server(command: [launcher!], environment: environment, home: base)
    defer { server.stop() }
    try await server.start()
    let check = try await server.measure("request")
    #expect(check.hasPrefix("ulak size check (request)"))
    let line = check.components(separatedBy: "\n").last { $0.hasPrefix("L0") }!
    let word = line.split(separator: " ")
    let result = try await server.measured("ULAK-LAST \(word[0]) \(word[1])")
    #expect(result.measured == check.count)
    try await server.set("request", result.suggested)
    try await server.set("output", 5000)
    let sizes = try await server.sizes()
    #expect(sizes["request"] == result.suggested)
    #expect(sizes["output"] == 5000)
    await #expect(throws: ServerError.self) { try await server.set("output", 3) }
}
