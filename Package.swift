// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "dopush",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .executable(name: "dopush", targets: ["dopush"])
    ],
    targets: [
        .executableTarget(
            name: "dopush",
            path: "Sources/DoPush"
        )
    ]
)
