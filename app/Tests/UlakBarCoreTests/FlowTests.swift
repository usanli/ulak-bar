import Foundation
import Testing

@testable import UlakBarCore

private let folder = "/work/demo"

private func waiting(_ turn: String, part: Int = 1, of parts: Int = 1) -> ServerState {
    ServerState(
        root: folder, phase: "waiting", busy: true, waiting: true, session: .init(id: "s1"),
        relay: .init(turnId: turn, part: part, parts: parts), request: "# ulak \(turn) \(part)")
}

private func idle(_ phase: String = "ready", root: String = folder) -> ServerState {
    ServerState(root: root, phase: phase, session: .init(id: "s1"))
}

private func started() -> Flow {
    var flow = Flow()
    _ = flow.open(folder)
    _ = flow.receive(idle())
    _ = flow.receive(waiting("t1"))
    return flow
}

@Test func sendsNothingBeforeTheChosenFolderIsOpen() {
    var flow = Flow()
    #expect(flow.open(folder) == [.command("chat_new", ["root": folder])])
    #expect(flow.receive(idle(root: "/work/other")).isEmpty)
    #expect(flow.receive(idle(root: "/work/other"), [Block(seq: 1, kind: "error", text: "refused")]).isEmpty)
    #expect(flow.light == .trouble)
    #expect(flow.detail == "refused")
    #expect(flow.press().isEmpty)
}

@Test func firstRequestIsPlacedOnceAndAsksTheUserToType() {
    var flow = Flow()
    _ = flow.open(folder)
    #expect(flow.receive(idle()) == [.command("message", ["text": Flow.messageBelow])])
    #expect(flow.receive(idle()).isEmpty)
    #expect(flow.receive(waiting("t1")) == [.place("# ulak t1 1")])
    #expect(flow.light == .pasteAndType)
    #expect(flow.receive(waiting("t1")).isEmpty)
}

@Test func aCopiedReplyGoesToUlakAndTheNextRequestIsPlaced() {
    var flow = started()
    let reply = "@@ REPLY t1\n````\n@@ READ a.py\n````"
    #expect(flow.copied(reply) == [.command("reply", ["text": reply])])
    #expect(flow.light == .working)
    #expect(flow.receive(waiting("t2")) == [.place("# ulak t2 1")])
    #expect(flow.light == .paste)
}

@Test func otherClipboardTextIsLeftAlone() {
    var flow = started()
    #expect(flow.copied("my password").isEmpty)
    #expect(flow.copied("# ulak t1 (session s1)\n@@ REPLY t1").isEmpty)
    #expect(flow.copied("@@ REPLY t9\n@@ DONE").isEmpty)
    #expect(flow.light == .pasteAndType)
}

@Test func theUserTypesOnlyBelowTheLastPart() {
    var flow = Flow()
    _ = flow.open(folder)
    _ = flow.receive(idle())
    _ = flow.receive(waiting("t1", part: 1, of: 2))
    #expect(flow.light == .paste)
    #expect(flow.copied("@@ WAITING") == [.command("reply", ["text": "@@ WAITING"])])
    #expect(flow.receive(waiting("t1", part: 2, of: 2)) == [.place("# ulak t1 2")])
    #expect(flow.light == .pasteAndType)
}

@Test func anApprovalStopsTheFlowUntilItIsAnswered() {
    var flow = started()
    var asking = waiting("t1")
    asking.waiting = false
    asking.prompt = .init(id: 4, kind: "choice", text: "RUN x: run?", letters: ["y", "n"])
    _ = flow.receive(asking)
    #expect(flow.light == .approval)
    #expect(flow.prompt?.id == 4)
    #expect(flow.press().isEmpty)
    #expect(flow.copied("@@ REPLY t1\n@@ DONE").isEmpty)
}

@Test func aQuestionOfTheModelIsAnsweredInTheChat() {
    var flow = started()
    #expect(flow.receive(idle("awaiting_user")) == [.command("message", ["text": Flow.messageBelow])])
    #expect(flow.receive(idle("awaiting_user")).isEmpty)
    _ = flow.receive(waiting("t2"))
    #expect(flow.light == .pasteAndType)
}

@Test func afterTheEndTheButtonPreparesTheNextTask() {
    var flow = started()
    #expect(flow.receive(idle()).isEmpty)
    #expect(flow.light == .done)
    #expect(flow.press() == [.command("message", ["text": Flow.messageBelow])])
}

@Test func aRefusedReplyShowsWhyAndCanBeCopiedAgain() {
    var flow = started()
    let reply = "@@ REPLY t1\n@@ DONE"
    _ = flow.copied(reply)
    _ = flow.receive(waiting("t1"), [Block(seq: 3, kind: "notice", text: "not a reply")])
    #expect(flow.light == .trouble)
    #expect(flow.detail == "not a reply")
    #expect(!flow.copied(reply).isEmpty)
}

@Test func theButtonPlacesAnOpenRequestAgain() {
    var flow = started()
    #expect(flow.press() == [.place("# ulak t1 1")])
}

@Test func aStoppedRunGoesOnWithTheButton() {
    var flow = started()
    _ = flow.receive(idle("results_pending"))
    #expect(flow.light == .trouble)
    #expect(flow.press() == [.command("continue", [:])])
}

@Test func aMessageUlakCannotTakeDoesNotHang() {
    var flow = Flow()
    _ = flow.open(folder)
    _ = flow.receive(idle())
    _ = flow.receive(idle(), [Block(seq: 1, kind: "error", text: "disk full")])
    #expect(flow.light == .trouble)
    #expect(flow.press() == [.command("message", ["text": Flow.messageBelow])])
}

@Test func anOpenRequestLightsUpAgainAfterAPause() {
    var flow = started()
    _ = flow.receive(idle("paused"))
    _ = flow.press()
    #expect(flow.light == .working)
    _ = flow.receive(waiting("t1"))
    #expect(flow.light == .paste)
}

@Test func decodesTheServersPoll() throws {
    let json = """
        {"version": 7, "blocks": [{"seq": 1, "kind": "user", "text": "x", "meta": {}}],
         "state": {"root": "/r", "needs_folder": false, "phase": "waiting", "busy": true,
          "waiting": true, "session": {"id": "s", "mode": "edit"}, "extra": 1,
          "relay": {"turn_id": "t1", "parts": 1, "part": 1, "again": false},
          "request": "q", "prompt": null}}
        """
    let poll = try JSONDecoder().decode(PollResult.self, from: Data(json.utf8))
    #expect(poll.state.relay?.turnId == "t1")
    #expect(poll.blocks.count == 1)
}
