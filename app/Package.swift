// swift-tools-version:6.0
import PackageDescription

let package = Package(
    name: "UlakBar",
    platforms: [.macOS(.v14)],
    targets: [
        .target(name: "UlakBarCore"),
        .executableTarget(name: "UlakBar", dependencies: ["UlakBarCore"]),
        .testTarget(name: "UlakBarCoreTests", dependencies: ["UlakBarCore"]),
    ],
    swiftLanguageModes: [.v5]
)
