import Carbon.HIToolbox

/// One system-wide shortcut, Control+Option+U. It needs no permission.
@MainActor
final class HotKey {
    private static var action: (() -> Void)?
    private var key: EventHotKeyRef?

    init(_ action: @escaping () -> Void) {
        HotKey.action = action
        var pressed = EventTypeSpec(
            eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(
            GetApplicationEventTarget(),
            { _, _, _ in
                MainActor.assumeIsolated { HotKey.action?() }
                return noErr
            }, 1, &pressed, nil, nil)
        RegisterEventHotKey(
            UInt32(kVK_ANSI_U), UInt32(controlKey | optionKey),
            EventHotKeyID(signature: 0x756C_616B, id: 1), GetApplicationEventTarget(), 0, &key)
    }
}
