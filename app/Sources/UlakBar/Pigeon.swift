import AppKit

/// The ulak pigeon for the menu bar, one point per pixel.
///
/// The pixels are the sitting pigeon of the ulak shell without its empty edges.
enum Pigeon {
    private static let pixels = [
        "...........III...",
        "..........IIIII..",
        "..........IIkIIAA",
        "..........IIIII..",
        "........AAAAAAA..",
        ".....AAMMIIIIII..",
        "..MMMMMMMMIIIII..",
        ".MMMTTMMMMMIIII..",
        "MMTTMMMMMMMIIII..",
        "...TTMMMMMMMII...",
        ".....MMMMMM......",
        ".......D..D......",
        "......DD.DD......",
    ]

    static let night = rgb(0x0E1A2B)
    static let cream = rgb(0xF5F1E8)
    static let amber = rgb(0xE8A33D)
    static let blue = rgb(0x8FA3BC)

    private static func rgb(_ value: Int) -> NSColor {
        NSColor(
            srgbRed: CGFloat(value >> 16) / 255, green: CGFloat(value >> 8 & 255) / 255,
            blue: CGFloat(value & 255) / 255, alpha: 1)
    }

    /// In its own colours, `size` points per pixel, for a `night` background.
    static func portrait(_ size: CGFloat) -> NSImage {
        let colours: [Character: NSColor] = [
            "I": cream, "A": amber, "M": blue, "T": rgb(0x5B7290), "D": rgb(0xB97A1E),
        ]
        let whole = NSSize(width: size * CGFloat(pixels[0].count), height: size * CGFloat(pixels.count))
        return NSImage(size: whole, flipped: true) { _ in
            for (y, row) in pixels.enumerated() {
                for (x, pixel) in row.enumerated() {
                    guard let colour = colours[pixel] else { continue }
                    colour.setFill()
                    NSRect(x: CGFloat(x) * size, y: CGFloat(y) * size, width: size, height: size).fill()
                }
            }
            return true
        }
    }

    /// In `colour`, or in the menu bar's own ink without one. The scarf and the
    /// wing tips are lighter, so that the shape reads as a bird at this size.
    static func image(_ colour: NSColor?, _ description: String) -> NSImage {
        let size = NSSize(width: pixels[0].count, height: pixels.count)
        let image = NSImage(size: size, flipped: true) { _ in
            for (y, row) in pixels.enumerated() {
                for (x, pixel) in row.enumerated() where pixel != "." && pixel != "k" {
                    (colour ?? .black).withAlphaComponent("AT".contains(pixel) ? 0.55 : 1).setFill()
                    NSRect(x: x, y: y, width: 1, height: 1).fill()
                }
            }
            return true
        }
        image.isTemplate = colour == nil
        image.accessibilityDescription = description
        return image
    }
}
