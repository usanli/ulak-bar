import Foundation

private let turkish = Locale.preferredLanguages.first?.hasPrefix("tr") ?? false

/// The app's own words, in Turkish on a Turkish Mac and in English elsewhere.
func words(_ tr: String, _ en: String) -> String { turkish ? tr : en }
