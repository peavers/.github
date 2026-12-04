// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "Provisioning",
    platforms: [.macOS(.v15)],
    products: [.executable(name: "provisioning", targets: ["Provisioning"])],
    targets: [
        .executableTarget(name: "Provisioning"),
        .testTarget(name: "ProvisioningTests", dependencies: ["Provisioning"]),
    ]
)
