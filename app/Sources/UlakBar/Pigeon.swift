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
