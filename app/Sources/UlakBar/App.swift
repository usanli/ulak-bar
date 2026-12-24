import AppKit
import UlakBarCore
import UserNotifications

@MainActor
final class App: NSObject, NSApplicationDelegate, NSMenuDelegate, UNUserNotificationCenterDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let driver = Driver()
    private var panel: ApprovalPanel?
    private var hotKey: HotKey?
    private var seenClipboard = NSPasteboard.general.changeCount
    private var shown: Light?
    private var blink: Timer?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        panel = ApprovalPanel { [weak self] in self?.driver.answer($0) }
        hotKey = HotKey { [weak self] in self?.next() }
        driver.place = { [weak self] in self?.place($0) }
        driver.changed = { [weak self] in self?.refresh() }
        UNUserNotificationCenter.current().delegate = self
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
        let timer = Timer(timeInterval: 0.4, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.lookAtClipboard() }
        }
        RunLoop.main.add(timer, forMode: .common)
        refresh()
    }

    func applicationWillTerminate(_ notification: Notification) { driver.stop() }

    // Clipboard

    private func place(_ text: String) {
        let clipboard = NSPasteboard.general
        clipboard.clearContents()
        clipboard.setString(text, forType: .string)
        seenClipboard = clipboard.changeCount
    }

    private func lookAtClipboard() {
        let clipboard = NSPasteboard.general
        guard clipboard.changeCount != seenClipboard else { return }
        seenClipboard = clipboard.changeCount
        // Read only while a request is open; the text is kept only when it is a reply.
        guard [.paste, .pasteAndType, .trouble].contains(driver.flow.light),
            let text = clipboard.string(forType: .string)
        else { return }
        driver.copied(text)
    }

    // The icon and the notifications

    private func refresh() {
        let light = driver.flow.light
        panel?.show(driver.flow.prompt)
        guard light != shown else { return }
        shown = light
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
        if let text = Self.notice(light) { notify(text, light == .paste ? "" : detail(160)) }
    }

    private func draw(_ light: Light, bright: Bool) {
        let (colour, label): (NSColor?, String) =
            switch light {
            case .off: (nil, "")
            case .working: (nil, "…")
            case .paste: (.systemOrange, words("Yapıştır", "Paste"))
            case .pasteAndType: (.systemOrange, words("Yapıştır + yaz", "Paste + type"))
            case .approval: (.systemRed, words("İzin", "Allow?"))
            case .done: (.systemGreen, "✓")
            case .trouble: (.systemYellow, "!")
            }
        guard let button = item.button else { return }
        button.image = Pigeon.image(bright ? colour : nil, Self.title(light))
        button.imagePosition = label.isEmpty ? .imageOnly : .imageLeading
        button.title = label.isEmpty ? "" : " " + label
        button.toolTip = "ulak: " + Self.title(light)
    }

    private static func title(_ light: Light) -> String {
        switch light {
        case .off: return words("Klasör seçilmedi", "No folder chosen")
        case .working: return words("Çalışıyor", "Working")
        case .paste: return words("Copilot'a yapıştır ve gönder", "Paste into Copilot and send")
        case .pasteAndType:
            return words("Yapıştır, altına yaz ve gönder", "Paste, type below it and send")
        case .approval: return words("İznin gerekiyor", "Needs your permission")
        case .done: return words("Görev bitti", "Task finished")
        case .trouble: return words("Bakman gerekiyor", "Needs a look")
        }
    }

    private static func notice(_ light: Light) -> String? {
        light == .off || light == .working ? nil : title(light)
    }

    private func detail(_ length: Int) -> String {
        let text = driver.flow.detail.split(whereSeparator: \.isNewline)
            .filter { !$0.hasPrefix("```") }.joined(separator: " ")
        return text.count > length ? text.prefix(length) + "…" : text
    }

    private func notify(_ title: String, _ body: String) {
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
        await MainActor.run { NSApp.hide(nil) }
    }

    // The menu

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let light = driver.flow.light
        menu.addItem(withTitle: Self.title(light), action: nil, keyEquivalent: "")
        if let folder = driver.folder {
            let name = URL(fileURLWithPath: folder).lastPathComponent
            menu.addItem(withTitle: words("Klasör: ", "Folder: ") + name, action: nil, keyEquivalent: "")
        }
        if !driver.flow.detail.isEmpty {
            menu.addItem(withTitle: detail(90), action: nil, keyEquivalent: "")
        }
        menu.addItem(.separator())
        if driver.folder != nil, ![.off, .working, .approval].contains(light) {
            let title =
                light == .done ? words("Yeni görev", "New task")
                : light == .trouble ? words("Devam et", "Go on")
                : words("Metni tekrar kopyala", "Copy the text again")
            let next = add(menu, title, #selector(next))
            next.keyEquivalent = "u"
            next.keyEquivalentModifierMask = [.control, .option]
        }
        add(menu, words("Klasör seç ve başla…", "Choose a folder and start…"), #selector(choose))
        for path in recent where path != driver.folder {
            let name = URL(fileURLWithPath: path).lastPathComponent
            let entry = add(menu, words("Başla: ", "Start: ") + name, #selector(openRecent(_:)))
            entry.representedObject = path
            entry.toolTip = path
        }
        menu.addItem(.separator())
        if driver.folder != nil { add(menu, words("Durdur", "Stop"), #selector(halt)) }
        add(menu, words("Çıkış", "Quit"), #selector(quit))
    }

    @discardableResult
    private func add(_ menu: NSMenu, _ title: String, _ action: Selector) -> NSMenuItem {
        let entry = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
        entry.target = self
        return entry
    }

    private var recent: [String] {
        get { UserDefaults.standard.stringArray(forKey: "recent") ?? [] }
        set { UserDefaults.standard.set(Array(newValue.prefix(5)), forKey: "recent") }
    }

    @objc private func next() { driver.press() }

    @objc private func halt() { driver.stop() }

    @objc private func quit() { NSApp.terminate(nil) }

    @objc private func openRecent(_ sender: NSMenuItem) {
        if let path = sender.representedObject as? String { open(path) }
    }

    @objc private func choose() {
        let before = NSWorkspace.shared.frontmostApplication
        let dialog = NSOpenPanel()
        dialog.canChooseDirectories = true
        dialog.canChooseFiles = false
        dialog.message = words(
            "ulak hangi klasörde çalışsın?", "Which folder should ulak work in?")
        dialog.prompt = words("Burada çalış", "Work here")
        NSApp.activate()
        let answer = dialog.runModal()
        before?.activate()
        if answer == .OK, let url = dialog.url { open(url.path) }
    }

    private func open(_ path: String) {
        Task {
            let environment = await Launch.environment()
            guard let ulak = Launch.ulak(environment), let home = try? Launch.home() else {
                notify(
                    words("Python bulunamadı", "Python was not found"),
                    words("ulak için Python 3.11 veya üstünü kur.", "ulak needs Python 3.11 or newer."))
                return
            }
            recent = [path] + recent.filter { $0 != path }
            driver.open(path, command: ulak, environment: environment, home: home)
        }
    }
}
