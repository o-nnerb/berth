// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "berth",
    platforms: [.macOS(.v13)],
    targets: [
        .target(name: "BerthCore"),
        .executableTarget(name: "berth", dependencies: ["BerthCore"]),
        .testTarget(name: "BerthCoreTests", dependencies: ["BerthCore"]),
    ]
)
