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

/// Say yes to the question whether the folder is a new project in memory.
@MainActor
private func makeProject(_ driver: Driver) async throws {
    try await until("the question about the folder") { driver.flow.prompt?.title == "Project memory" }
    #expect(driver.flow.prompt?.titles?["o"] == "New project")
    #expect(!driver.flow.asksPermission)
    driver.answer("o")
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

    try await makeProject(driver)
    try await until("first request") { driver.flow.light == .pasteAndType || driver.flow.light == .trouble }
    #expect(driver.flow.detail.isEmpty || driver.flow.light == .pasteAndType, "\(driver.flow.detail)")
    #expect(clipboard.hasPrefix("# ulak t1 "))
    #expect(clipboard.contains(Flow.messageBelow))

    #expect(!clipboard.contains("## Warnings"))
    #expect(!clipboard.contains("@@ ASK") && !clipboard.contains("@@ PLAN"))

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

@MainActor
@Test(.enabled(if: launcher != nil))
func autoAsksForDeletionsAndMadBirdForNothing() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    let project = base.appendingPathComponent("p")
    let home = base.appendingPathComponent("home")
    try files.createDirectory(at: project.appendingPathComponent(".git"), withIntermediateDirectories: true)
    try files.createDirectory(at: home, withIntermediateDirectories: true)
    for name in ["a.txt", "b.txt", "c.txt"] {
        try "x\n".write(to: project.appendingPathComponent(name), atomically: true, encoding: .utf8)
    }
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    var clipboard = ""
    let driver = Driver()
    driver.place = { clipboard = $0 }
    defer { driver.stop() }
    driver.open(project.path, mode: .auto, command: [launcher!], environment: environment, home: home)
    try await makeProject(driver)
    try await until("first request") { clipboard.hasPrefix("# ulak t1 ") }

    // Ordinary commands run; the first deletion asks, and the button ends all questions.
    driver.copied("````\n@@ REPLY t1\n@@ RUN echo bir\n@@ RUN rm a.txt\n@@ RUN rm b.txt\n````")
    try await until("the deletion asks") { driver.flow.light == .approval }
    #expect(driver.flow.prompt?.text.contains("rm a.txt") == true)
    driver.stopAsking()
    try await until("second request") { clipboard.hasPrefix("# ulak t2") }
    #expect(clipboard.contains("bir"))
    #expect(!files.fileExists(atPath: project.appendingPathComponent("b.txt").path))

    driver.copied("````\n@@ REPLY t2\n@@ DELETE c.txt\n````")
    try await until("third request") { clipboard.hasPrefix("# ulak t3") }
    #expect(!files.fileExists(atPath: project.appendingPathComponent("c.txt").path))
}

@Test(.enabled(if: launcher != nil))
func sizesAreMeasuredAndKept() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    try files.createDirectory(at: base, withIntermediateDirectories: true)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    let server = Server(command: [launcher!], environment: environment, home: base)
    defer { server.stop() }
    try await server.start()
    let check = try await server.measure("request")
    #expect(check.hasPrefix("ulak size check (request)"))
    let line = check.components(separatedBy: "\n").last { $0.hasPrefix("L0") }!
    let word = line.split(separator: " ")
    let result = try await server.measured("request", "ULAK-LAST \(word[0]) \(word[1])")
    #expect(result.measured == check.count)
    try await server.set("request", result.suggested)
    try await server.set("output", 5000)
    let sizes = try await server.sizes()
    #expect(sizes["request"] == result.suggested)
    #expect(sizes["output"] == 5000)
    await #expect(throws: ServerError.self) { try await server.set("output", 3) }
}

@MainActor
@Test(.enabled(if: launcher != nil))
func aFinishedTaskAsksForNoPasteAndTheChatGoesOn() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    let project = base.appendingPathComponent("p")
    try files.createDirectory(at: project.appendingPathComponent(".git"), withIntermediateDirectories: true)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    var clipboard = ""
    let driver = Driver()
    driver.place = { clipboard = $0 }
    defer { driver.stop() }
    driver.open(project.path, mode: .mad, command: [launcher!], environment: environment, home: base)
    try await makeProject(driver)
    try await until("first request") { clipboard.hasPrefix("# ulak t1") }
    let first = clipboard
    driver.pasted()

    driver.copied("Hazır.\n````\n@@ REPLY t1\n@@ CREATE a.txt\nbir\n@@ END\n@@ RUN echo iki\n@@ DONE\n````")
    try await until("nothing to paste") { driver.flow.light == .done }
    #expect(clipboard == first)
    #expect(files.fileExists(atPath: project.appendingPathComponent("a.txt").path))

    // The next wish was typed into the chat, which still knows t1 only. A failure is shown to it.
    driver.copied("````\n@@ REPLY t1\n@@ RUN cat a.txt\n@@ RUN exit 3\n@@ DONE\n@@ END\n````")
    try await until("the results") { clipboard.hasPrefix("# ulak t3") }
    #expect(driver.flow.light == .paste)
    #expect(clipboard.contains("bir") && clipboard.contains("exit 3"))
}

@MainActor
@Test(.enabled(if: launcher != nil))
func notesAndReportsAreAnswered() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    let project = base.appendingPathComponent("p")
    try files.createDirectory(at: project.appendingPathComponent(".git"), withIntermediateDirectories: true)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    var clipboard = ""
    let driver = Driver()
    driver.place = { clipboard = $0 }
    defer { driver.stop() }
    driver.open(project.path, mode: .plan, command: [launcher!], environment: environment, home: base)
    try await makeProject(driver)
    try await until("first request") { clipboard.hasPrefix("# ulak t1") }
    driver.pasted()

    // A note alone needs no answer, so there is nothing to paste.
    let first = clipboard
    driver.copied("Not aldım.\n````\n@@ REPLY t1\n@@ NOTE\nSekme kullan\n@@ END\n````")
    try await until("the note is kept") { driver.flow.light == .done }
    #expect(clipboard == first)
    #expect(driver.flow.memoryLines == ["project/project.md: + Sekme kullan"])

    driver.copied("````\n@@ REPLY t1\n@@ REPORT\n@@ END\n````")
    try await until("the report") { clipboard.hasPrefix("# ulak t3") }
    #expect(clipboard.contains("REPORT: 2 replies so far"))
    driver.pasted()

    // With DONE there is nothing to paste, and the chat goes on.
    driver.copied("````\n@@ REPLY t3\n@@ NOTE Testler: make test\n@@ DONE\nNot alındı\n@@ END\n````")
    try await until("nothing to paste") { driver.flow.light == .done }
    driver.copied("````\n@@ REPLY t3\n@@ REPORT\n````")
    try await until("the second report") { clipboard.contains("REPORT: 4 replies so far") }
}

/// What a chat really sent: a here-document, then notes and a program, then a number too high.
@MainActor
@Test(.enabled(if: launcher != nil))
func longCommandsRunWholeAndTheChatDoesNotFallBack() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    let project = base.appendingPathComponent("p")
    try files.createDirectory(at: project.appendingPathComponent(".git"), withIntermediateDirectories: true)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    var clipboard = ""
    let driver = Driver()
    driver.place = { clipboard = $0 }
    defer { driver.stop() }
    driver.open(project.path, mode: .auto, command: [launcher!], environment: environment, home: base)
    try await makeProject(driver)
    try await until("first request") { clipboard.hasPrefix("# ulak t1") }
    driver.pasted()
    driver.copied("@@ REPLY t1\n@@ RUN cat > h.md <<'HANDOFF'\n# Devir\n\nBitti\nHANDOFF")
    try await until("the file") { clipboard.hasPrefix("# ulak t2") }
    let written = try String(contentsOf: project.appendingPathComponent("h.md"), encoding: .utf8)
    #expect(written == "# Devir\n\nBitti\n")
    driver.pasted()
    driver.copied("````\n@@ REPLY t2\n@@ NOTE bir\n@@ NOTE iki\n@@ RUN sh -c '\necho uzun\n'\n````")
    try await until("the long command") { driver.flow.light == .approval || clipboard.hasPrefix("# ulak t3") }
    if driver.flow.light == .approval { driver.answer("y") }
    try await until("its results") { clipboard.hasPrefix("# ulak t3") }
    #expect(clipboard.contains("uzun") && clipboard.contains("NOTE iki: ok, kept in project/project.md"))
    driver.pasted()
    driver.copied("````\n@@ REPLY t4\n@@ REPORT\n````")
    try await until("the report") { clipboard.contains("REPORT: 3 replies so far") }
}

@Test func limitsFollowTheInputLength() throws {
    #expect(Sizes.fitting(57_600).map(\.value) == [11_500, 43_200])
    #expect(Sizes.fitting(8_000).map(\.value) == [1_600, 6_000])
    #expect(Sizes.fitting(1_000).map(\.value) == [1_000, 1_000])
    func sizes(_ output: Int, _ file: Int) throws -> Sizes {
        let json = #"{"values":{"request":{"value":57600}},"other":{"output":\#(output),"file":\#(file)}}"#
        return try JSONDecoder().decode(Sizes.self, from: Data(json.utf8))
    }
    #expect(try !sizes(12_000, 60_000).chosen)
    #expect(try !sizes(11_500, 43_200).chosen)
    #expect(try sizes(30_000, 60_000).chosen)
}

/// The reason for the automatic limits: long outputs in a chat that takes little.
@MainActor
@Test(.enabled(if: launcher != nil), arguments: [false, true])
func fittingLimitsKeepLongOutputsInOneMessage(fitting: Bool) async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    let project = base.appendingPathComponent("p")
    try files.createDirectory(at: project.appendingPathComponent(".git"), withIntermediateDirectories: true)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    let settings = Server(command: [launcher!], environment: environment, home: base)
    try await settings.start()
    try await settings.set("request", 16_000)
    if fitting {
        for (name, value) in Sizes.fitting(16_000) { try await settings.set(name, value) }
    }
    settings.stop()
    var clipboard = ""
    let driver = Driver()
    driver.place = { clipboard = $0 }
    defer { driver.stop() }
    driver.open(project.path, mode: .mad, command: [launcher!], environment: environment, home: base)
    try await makeProject(driver)
    try await until("first request") { clipboard.hasPrefix("# ulak t1") }
    driver.copied("````\n@@ REPLY t1\n@@ RUN seq 1 9000\n@@ RUN seq 1 8000\n````")
    try await until("second request") { clipboard.hasPrefix("# ulak t2") }
    #expect(clipboard.count <= 16_000)
    #expect(clipboard.prefix(200).contains("part 1") == !fitting)
}

/// Look, undo, bring back and commit, with a real git repository.
@MainActor
@Test(.enabled(if: launcher != nil))
func changesAreShownUndoneAndCommitted() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    let project = base.appendingPathComponent("proje ğüş")
    try files.createDirectory(at: project, withIntermediateDirectories: true)
    let source = project.appendingPathComponent("calc.py")
    try "def add(a, b):\n    return a - b\n".write(to: source, atomically: true, encoding: .utf8)
    let settings = base.appendingPathComponent("gitconfig")
    try "[user]\n\tname = Test\n\temail = test@example.invalid\n[init]\n\tdefaultBranch = main\n"
        .write(to: settings, atomically: true, encoding: .utf8)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    environment["GIT_CONFIG_GLOBAL"] = settings.path
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    func git(_ words: String...) throws -> String {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/git")
        process.arguments = ["-C", project.path] + words
        process.environment = environment
        process.standardOutput = pipe
        try process.run()
        let said = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return String(decoding: said, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    }
    _ = try git("init", "-q")
    _ = try git("add", "calc.py")
    _ = try git("commit", "-qm", "start")

    var clipboard = ""
    let driver = Driver()
    driver.place = { clipboard = $0 }
    defer { driver.stop() }
    driver.open(project.path, mode: .auto, command: [launcher!], environment: environment, home: base)
    try await makeProject(driver)
    try await until("first request") { clipboard.hasPrefix("# ulak t1") }
    driver.pasted()
    driver.copied(
        "````\n@@ REPLY t1\n@@ EDIT calc.py\n@@ SEARCH\n    return a - b\n@@ REPLACE\n    return a + b\n"
            + "@@ END\n@@ DONE\nFix the sign in add\n````")
    try await until("done") { driver.flow.light == .done }

    var review = try #require(try await driver.review())
    #expect(review.files.map(\.path) == ["calc.py"] && review.git?.branch == "main")
    #expect(review.message == "Fix the sign in add")
    #expect(DiffLine.parse(review.files[0].diff ?? "").map(\.kind) == [.same, .removed, .added])

    let undone = try #require(try await driver.undo("all"))
    #expect(try String(contentsOf: source, encoding: .utf8).contains("a - b"))
    try await until("the note for the chat") { clipboard.contains("- calc.py") }
    #expect(driver.flow.light == .pasteAndType)
    _ = try await driver.redo(try #require(undone.review.redo).step)
    #expect(try String(contentsOf: source, encoding: .utf8).contains("a + b"))
    #expect(driver.flow.light == .done)

    review = try #require(try await driver.review())
    let done = try #require(try await driver.commit(review.files, review.message ?? ""))
    #expect(done.failed == nil && done.review.files.isEmpty)
    #expect(try git("log", "-1", "--format=%s") == "Fix the sign in add")
    #expect(try git("show", "--format=", "--name-only") == "calc.py")
    // A second time the list is out of date.
    await #expect(throws: ServerError.self) { _ = try await driver.commit(review.files, "again") }
}

/// Memory changes without a paste, and the user can see them and take them back.
@MainActor
@Test(.enabled(if: launcher != nil))
func memoryIsKeptShownAndTakenBack() async throws {
    let files = FileManager.default
    let base = files.temporaryDirectory.appendingPathComponent("ulak-bar-test-\(UUID().uuidString)")
    defer { try? files.removeItem(at: base) }
    let project = base.appendingPathComponent("p")
    try files.createDirectory(at: project, withIntermediateDirectories: true)
    var environment = ProcessInfo.processInfo.environment
    environment["ULAK_CONFIG_DIR"] = base.appendingPathComponent("config").path
    let rules = base.appendingPathComponent("config/memory/core/rules.md")
    func kept() throws -> String { try String(contentsOf: rules, encoding: .utf8) }
    var clipboard = ""
    let driver = Driver()
    driver.place = { clipboard = $0 }
    defer { driver.stop() }
    driver.open(project.path, command: [launcher!], environment: environment, home: base)
    try await makeProject(driver)
    try await until("first request") { clipboard.hasPrefix("# ulak t1") }
    let first = clipboard
    driver.pasted()

    driver.copied("Tamam.\n````\n@@ REPLY t1\n@@ MEM ADD core/rules.md Never push to main.\n````")
    try await until("kept") { driver.flow.light == .done }
    #expect(clipboard == first)
    #expect(driver.flow.memoryLines == ["core/rules.md: + Never push to main."])
    #expect(try kept().contains("Never push to main."))
    // The chat still counts t1; its next answers go to the open texts all the same.
    for text in ["Write commits in English.", "Ask before you delete."] {
        driver.copied("````\n@@ REPLY t1\n@@ MEM ADD core/rules.md \(text)\n````")
        try await until("the next line") { driver.flow.memoryLines == ["core/rules.md: + \(text)"] }
        try await until("its end") { driver.flow.light == .done }
        #expect(clipboard == first)
        #expect(driver.flow.detail != Flow.olderReply)
    }

    let page = try #require(try await driver.memory())
    #expect(page.enabled && page.git == "ok" && page.project?.slug == "p" && page.chat.count == 3)
    #expect(Memory.isCore(page.chat[0].lines[0]))
    try await driver.undoMemory(page.chat[0])
    #expect(try !kept().contains("Ask before"))
    #expect(driver.flow.light == .pasteAndType)
    try await until("the note") { clipboard.hasPrefix("I changed memory myself:") }
    #expect(clipboard.contains("- gone from core/rules.md: Ask before you delete."))
    driver.pasted()
    let undone = try #require(try await driver.memory()?.chat.first)
    #expect(undone.undone)
    try await driver.undoMemory(undone)
    #expect(try kept().contains("Ask before"))
    driver.pasted()

    // Tidying is a text of its own, and its answer goes to the open text.
    try await driver.tidyMemory()
    try await until("the text to tidy") { clipboard.hasPrefix("Tidy memory now") }
    driver.pasted()
    driver.copied("````\n@@ REPLY t1\n@@ MEM NEW project/project.md A small test\n````")
    try await until("tidied") { driver.flow.memoryLines.first?.hasPrefix("project/project.md") == true }

    try await until("the end") { driver.flow.light == .done }
    try await driver.memory("settings", ["enabled": false])
    #expect(try await driver.memory()?.enabled == false)
}
