import AppKit
import ServiceManagement
import SwiftUI
import UlakBarCore
import UserNotifications

@MainActor
final class App: NSObject, NSApplicationDelegate, NSPopoverDelegate, NSWindowDelegate,
    UNUserNotificationCenterDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let driver = Driver()
    private let clipboard = Clipboard()
    private let state = PanelState()
    private let sizes = SizeSettings()
    private let changes = ChangesState()
    private let memory = MemoryState()
    private var changesWindow: NSWindow?
    private let popover = NSPopover()
    private var approval: ApprovalPanel?
    private var hotKey: HotKey?
    private var shown: Light?
    private var blink: Timer?
    private var clicks: Any?
    private var closedAt = Date.distantPast
    private let defaults = UserDefaults.standard
    private var lookedForUpdate = Date.distantPast

    func applicationDidFinishLaunching(_ notification: Notification) {
        defaults.register(defaults: ["notifications": true, "updates": true])
        item.button?.target = self
        item.button?.action = #selector(toggle)
        popover.behavior = .applicationDefined
        popover.animates = false
        popover.delegate = self
        let content = NSHostingController(rootView: PanelView(state: state, sizes: sizes, changes: changes, memory: memory))
        content.sizingOptions = .preferredContentSize
        popover.contentViewController = content
        connect()
        NSApp.mainMenu = Self.menu()
        approval = ApprovalPanel(
            answer: { [weak self] in self?.driver.answer($0) },
            stopAsking: { [weak self] in self?.stopAsking() })
        hotKey = HotKey { [weak self] in self?.driver.press() }
        driver.place = { [weak self] in self?.clipboard.place($0) }
        driver.changed = { [weak self] in self?.refresh() }
        clipboard.pasted = { [weak self] in
            guard let self, self.sizes.measuring == .no else { return }
            self.driver.pasted()
        }
        UNUserNotificationCenter.current().delegate = self
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
        let timer = Timer(timeInterval: 0.4, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.lookAtClipboard() }
        }
        RunLoop.main.add(timer, forMode: .common)
        refresh()
        lookForUpdate()
        // An update closed the app in the middle of a chat.
        if let folder = defaults.string(forKey: "reopen") {
            defaults.removeObject(forKey: "reopen")
            open(folder)
        }
        // The first start shows where the app lives, once the icon has its place.
        if recent.isEmpty {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
                if !self.popover.isShown { self.toggle() }
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        driver.stop()
        sizes.stopMeasuring()
        sizes.close()
        memory.close()
    }

    private func connect() {
        state.mode = defaults.string(forKey: "mode").flatMap(Mode.init(rawValue:)) ?? .edit
        state.notifications = defaults.bool(forKey: "notifications")
        state.answer = { [weak self] in self?.driver.answer($0) }
        state.stopAsking = { [weak self] in self?.stopAsking() }
        state.next = { [weak self] in self?.driver.press() }
        state.choose = { [weak self] in self?.choose() }
        state.start = { [weak self] in self?.open($0) }
        state.startOver = { [weak self] in
            guard let self, let folder = self.driver.folder else { return }
            self.open(folder, afresh: true)
        }
        state.newChat = { [weak self] in self?.driver.newChat() }
        state.setMode = { [weak self] mode in
            guard let self else { return }
            if self.driver.folder != nil { self.driver.setMode(mode) } else { self.state.mode = mode }
            self.defaults.set(self.state.mode.rawValue, forKey: "mode")
        }
        state.setNotifications = { [weak self] on in
            self?.state.notifications = on
            self?.defaults.set(on, forKey: "notifications")
        }
        state.setAtLogin = { [weak self] on in
            do {
                try on ? SMAppService.mainApp.register() : SMAppService.mainApp.unregister()
            } catch { NSSound.beep() }
            self?.state.atLogin = SMAppService.mainApp.status == .enabled
        }
        state.showChanges = { [weak self] in self?.showChanges() }
        state.installUpdate = { [weak self] in self?.installUpdate() }
        changes.driver = driver
        memory.driver = driver
        state.stop = { [weak self] in self?.driver.stop() }
        state.quit = { NSApp.terminate(nil) }
        sizes.place = { [weak self] in self?.clipboard.place($0) }
        sizes.changed = { [weak self] in self?.driver.setSize($0, $1) }
        sizes.measured = { [weak self] in
            guard let self else { return }
            // The check took the place of a text that is still to be pasted.
            if [.paste, .pasteAndType].contains(self.driver.flow.light) { self.driver.press() }
            if case .done(_, _, let suggested) = self.sizes.measuring {
                self.notify(
                    words("Ölçüm bitti", "Measured"),
                    words("Yeni uzunluk: ", "New length: ") + number(suggested))
            }
        }
    }

    private func stopAsking() {
        driver.stopAsking()
        defaults.set(state.mode.rawValue, forKey: "mode")
    }

    // The panel

    @objc private func toggle() {
        if popover.isShown {
            popover.close()
            return
        }
        // The click on the icon that closed the panel does not open it again.
        guard let button = item.button, Date().timeIntervalSince(closedAt) > 0.3 else { return }
        state.atLogin = SMAppService.mainApp.status == .enabled
        refresh()
        lookForUpdate()
        Task { await changes.load() }
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        // Typing a length needs the keyboard; a click elsewhere gives it back.
        popover.contentViewController?.view.window?.makeKey()
        clicks = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) {
            [weak self] _ in self?.popover.close()
        }
    }

    func popoverDidClose(_ notification: Notification) {
        if let clicks { NSEvent.removeMonitor(clicks) }
        clicks = nil
        closedAt = Date()
        if case .waiting = sizes.measuring { return }
        state.page = .main
        sizes.close()
        memory.close()
    }

    // Updates

    /// Where releases are; `defaults write app.ulak.bar releases <address>` names another place.
    private var updates: Updates {
        Updates(page: defaults.string(forKey: "releases").flatMap(URL.init(string:)) ?? Updates.page)
    }

    /// Ask GitHub at the start and when the panel opens, at most once an hour. Without a network
    /// nothing is said, and the next time asks again.
    private func lookForUpdate() {
        guard defaults.bool(forKey: "updates"), state.update == .none,
            Date().timeIntervalSince(lookedForUpdate) > 60 * 60,
            let version = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String
        else { return }
        lookedForUpdate = Date()
        Task {
            do {
                if let found = try await updates.newer(than: version) { state.update = .found(found) }
            } catch { lookedForUpdate = .distantPast }
        }
    }

    private func installUpdate() {
        let version: String
        switch state.update {
        case .found(let found), .failed(let found, _): version = found
        default: return
        }
        state.update = .installing(version)
        let app = Bundle.main.bundleURL
        Task {
            do {
                try await updates.install(version, over: app)
                try Updates.reopen(app)
                defaults.set(driver.folder, forKey: "reopen")
                NSApp.terminate(nil)
            } catch {
                let why = (error as? ServerError)?.description ?? error.localizedDescription
                state.update = .failed(version, why)
            }
        }
    }

    // The changes window

    private func showChanges() {
        popover.close()
        let window = changesWindow ?? makeChangesWindow()
        changesWindow = window
        NSApp.activate()
        window.makeKeyAndOrderFront(nil)
    }

    private func makeChangesWindow() -> NSWindow {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 960, height: 620),
            styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered,
            defer: false)
        window.contentViewController = NSHostingController(
            rootView: ChangesView(state: changes) { [weak self] in self?.driver.tell($0) })
        window.setContentSize(NSSize(width: 960, height: 620))
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("changes")
        return window
    }

    /// Files change outside this app too: look again whenever the user comes back.
    func windowDidBecomeKey(_ notification: Notification) {
        changesWindow?.title =
            words("Değişiklikler", "Changes")
            + (driver.folder.map { ": " + URL(fileURLWithPath: $0).lastPathComponent } ?? "")
        Task { await changes.load() }
    }

    /// Never seen in the menu bar, but without it no text field takes ⌘C, ⌘V or ⌘W.
    private static func menu() -> NSMenu {
        let edit = NSMenu(title: words("Düzen", "Edit"))
        edit.addItem(withTitle: words("Geri Al", "Undo"), action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: words("Kes", "Cut"), action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(
            withTitle: words("Kopyala", "Copy"), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(
            withTitle: words("Yapıştır", "Paste"), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(
            withTitle: words("Tümünü Seç", "Select All"), action: #selector(NSText.selectAll(_:)),
            keyEquivalent: "a")
        edit.addItem(
            withTitle: words("Pencereyi Kapat", "Close Window"),
            action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        let main = NSMenu()
        for menu in [NSMenu(), edit] {
            let item = NSMenuItem()
            item.submenu = menu
            main.addItem(item)
        }
        return main
    }

    // Clipboard

    private func lookAtClipboard() {
        guard clipboard.changed() else { return }
        // Read only while a text is out; the content is kept only when it is a reply.
        let measuring = sizes.measuring != .no
        guard measuring || [.paste, .pasteAndType, .reply, .done, .trouble].contains(driver.flow.light),
            let text = clipboard.read()
        else { return }
        if measuring, sizes.copied(text) { return }
        if !ReplyText.hasCommand(text), clipboard.taken {
            // Our text was read right after it was placed, so its paste could not be told from
            // that. Now something else was copied: the user has gone on.
            driver.pasted()
        }
        driver.copied(text)
    }

    // The icon and the notifications

    private func refresh() {
        let flow = driver.flow
        let light = flow.light
        approval?.show(flow.prompt, permission: flow.asksPermission)
        state.asksPermission = flow.asksPermission
        state.light = light
        state.prompt = flow.prompt
        state.detail = detail
        state.folder = driver.folder
        state.settled = flow.settled
        if driver.folder != nil { state.mode = flow.mode }
        if let folder = driver.folder, let session = flow.session, sessions[folder] != session {
            sessions[folder] = session
        }
        state.recent = recent
        state.kept = Set(sessions.keys)
        changes.working = light == .working || light == .approval
        memory.working = changes.working
        if state.memoryLines != flow.memoryLines {
            state.memoryLines = flow.memoryLines
            memory.refresh()
        }
        if state.openingNotes != flow.openingNotes { state.openingNotes = flow.openingNotes }
        guard light != shown else { return }
        shown = light
        if driver.folder == nil {
            changes.clear()
        } else if light != .working {
            Task {
                await changes.load()
                // After the work the notice says how much there is to look at.
                if light == .done, shown == .done { notifyDone() }
            }
        }
        blink?.invalidate()
        draw(light, bright: true)
        if [.paste, .pasteAndType, .approval].contains(light) {
            var left = 8
            blink = Timer.scheduledTimer(withTimeInterval: 0.35, repeats: true) { [weak self] timer in
                MainActor.assumeIsolated {
                    left -= 1
                    self?.draw(light, bright: left % 2 == 0)
                    if left == 0 { timer.invalidate() }
                }
            }
        }
        if light == .approval {
            // The permission window is the notice; a banner would lie on top of it.
            UNUserNotificationCenter.current().removeAllDeliveredNotifications()
        } else if ![.off, .working, .reply, .done].contains(light) {
            notify(light.title, detail)
        }
    }

    private func notifyDone() {
        let count = changes.files.count
        let kept = state.memoryLines.first.map { words("Hafıza: ", "Memory: ") + $0 + " " } ?? ""
        notify(Light.done.title, kept + (count == 0 ? "" : counted(count) + ". ") + Light.done.help)
    }

    private func draw(_ light: Light, bright: Bool) {
        guard let button = item.button else { return }
        button.image = Pigeon.image(bright ? light.colour : nil, light.title)
        button.imagePosition = light.label.isEmpty ? .imageOnly : .imageLeading
        button.title = light.label.isEmpty ? "" : " " + light.label
        button.toolTip = "Ulak: " + light.title
    }

    /// Why a look is needed; what the model says is in the chat already.
    private var detail: String {
        if driver.flow.detail == Flow.olderReply {
            return words(
                "Kopyaladığın cevap daha eski bir metne ait. Önce panodaki sonucu yapıştır; model oradan devam eder.",
                "The reply you copied belongs to an earlier text. Paste the waiting results first; the model goes on from there."
            )
        }
        guard driver.flow.light == .trouble else { return "" }
        let text = driver.flow.detail.split(whereSeparator: \.isNewline)
            .filter { !$0.hasPrefix("```") }.joined(separator: " ")
        return text.count > 220 ? text.prefix(220) + "…" : text
    }

    private func notify(_ title: String, _ body: String) {
        guard state.notifications else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        // One notification at a time: the last one says what to do now.
        UNUserNotificationCenter.current().removeAllDeliveredNotifications()
        UNUserNotificationCenter.current().add(
            UNNotificationRequest(identifier: "ulak", content: content, trigger: nil))
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter, willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions { [.banner] }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse
    ) async {
        // A click brings this app forward; give the browser its place back.
        await MainActor.run { if changesWindow?.isVisible != true { NSApp.hide(nil) } }
    }

    // Folders

    private var recent: [String] {
        get { defaults.stringArray(forKey: "recent") ?? [] }
        set { defaults.set(Array(newValue.prefix(5)), forKey: "recent") }
    }

    /// The last session of each folder, to go on with its browser chat.
    private var sessions: [String: String] {
        get { defaults.dictionary(forKey: "sessions") as? [String: String] ?? [:] }
        set { defaults.set(newValue, forKey: "sessions") }
    }

    private func choose() {
        popover.close()
        let before = NSWorkspace.shared.frontmostApplication
        let dialog = NSOpenPanel()
        dialog.canChooseDirectories = true
        dialog.canChooseFiles = false
        dialog.message = words(
            "Ulak hangi klasörde çalışsın?", "Which folder should Ulak work in?")
        dialog.prompt = words("Burada çalış", "Work here")
        NSApp.activate()
        let answer = dialog.runModal()
        before?.activate()
        if answer == .OK, let url = dialog.url { open(url.path) }
    }

    /// Work in `path`, and go on with its last chat unless `afresh`.
    private func open(_ path: String, afresh: Bool = false) {
        let folder = realpath(path, nil).map { real in
            defer { free(real) }
            return String(cString: real)
        } ?? path
        Task {
            let environment = await Launch.environment()
            guard let ulak = Launch.ulak(environment), let home = try? Launch.home(environment) else {
                notify(words("Python bulunamadı", "Python was not found"), Launch.noPython)
                return
            }
            recent = [folder] + recent.filter { $0 != folder }
            driver.open(
                folder, mode: state.mode, session: afresh ? nil : sessions[folder], command: ulak,
                environment: environment, home: home)
        }
    }
}
