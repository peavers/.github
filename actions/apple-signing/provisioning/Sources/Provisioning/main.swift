// Installs App Store provisioning profiles for CI signing, creating them through the App Store Connect API
// when they're missing, invalid, or don't include the signing certificate.
//
//   swift run --package-path provisioning provisioning --key AuthKey_ABC.p8 --key-id ABC --issuer <uuid> \
//       --certificate-serial <hex> --output profiles.txt com.example.reveille com.example.reveille.widgets
//
// Each profile is named "<prefix> <bundle ID>" (e.g. --name-prefix "Budget CI") and
// installed to ~/Library/MobileDevice/Provisioning Profiles.
// `--output` gets one "<bundle ID> <profile name>" line per bundle for the archive and export steps.
//
// `--register-missing` additionally registers a bundle identifier that doesn't exist yet
// (POST /v1/bundleIds), so the only step left in a browser is the App Store Connect *app record*,
// which Apple's API cannot create at any role.
//
// Used by the apple-signing action (peavers/.github); apps no longer carry their own copy.
import CryptoKit
import Foundation

struct Failure: Error, CustomStringConvertible {
    let description: String
}

// MARK: Arguments

var arguments = Array(CommandLine.arguments.dropFirst())
@MainActor func option(_ name: String) -> String? {
    guard let index = arguments.firstIndex(of: name), index + 1 < arguments.count else { return nil }
    let value = arguments[index + 1]
    arguments.removeSubrange(index...(index + 1))
    return value
}

guard let keyPath = option("--key"), let keyID = option("--key-id"), let issuer = option("--issuer"),
      let certificateSerial = option("--certificate-serial"), let outputPath = option("--output")
else {
    print("usage: provisioning --key <p8> --key-id <id> --issuer <uuid> --certificate-serial <hex> --output <file> <bundle id>…")
    exit(64)
}
let profileType = option("--profile-type") ?? "IOS_APP_STORE"
let namePrefix = option("--name-prefix") ?? "CI"
@MainActor func flag(_ name: String) -> Bool {
    guard let index = arguments.firstIndex(of: name) else { return false }
    arguments.remove(at: index)
    return true
}
let registerMissing = flag("--register-missing")
let bundleIdentifiers = arguments
guard !bundleIdentifiers.isEmpty else {
    print("error: no bundle identifiers")
    exit(64)
}

// MARK: App Store Connect API

let privateKey = try P256.Signing.PrivateKey(pemRepresentation: String(contentsOfFile: keyPath, encoding: .utf8))

func base64URL(_ data: Data) -> String {
    data.base64EncodedString()
        .replacingOccurrences(of: "+", with: "-")
        .replacingOccurrences(of: "/", with: "_")
        .replacingOccurrences(of: "=", with: "")
}

@MainActor func token() throws -> String {
    let now = Int(Date().timeIntervalSince1970)
    let header = try JSONSerialization.data(withJSONObject: ["alg": "ES256", "kid": keyID, "typ": "JWT"])
    let claims = try JSONSerialization.data(withJSONObject: [
        "iss": issuer, "iat": now, "exp": now + 900, "aud": "appstoreconnect-v1",
    ])
    let signingInput = base64URL(header) + "." + base64URL(claims)
    let signature = try privateKey.signature(for: Data(signingInput.utf8))
    return signingInput + "." + base64URL(signature.rawRepresentation)
}

typealias JSON = [String: Any]

@MainActor func request(_ method: String, _ path: String, query: [String: String] = [:], body: JSON? = nil) async throws -> JSON {
    var components = URLComponents(string: "https://api.appstoreconnect.apple.com" + path)!
    if !query.isEmpty { components.queryItems = query.map { URLQueryItem(name: $0.key, value: $0.value) } }
    var request = URLRequest(url: components.url!)
    request.httpMethod = method
    request.setValue("Bearer \(try token())", forHTTPHeaderField: "Authorization")
    if let body {
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
    }
    let (data, response) = try await URLSession.shared.data(for: request)
    let status = (response as? HTTPURLResponse)?.statusCode ?? 0
    guard (200..<300).contains(status) else {
        let detail = String(data: data, encoding: .utf8) ?? "Unreadable response"
        throw Failure(description: "\(method) \(path) → HTTP \(status): \(detail)")
    }
    if data.isEmpty { return [:] }
    return (try JSONSerialization.jsonObject(with: data) as? JSON) ?? [:]
}

func items(_ json: JSON) -> [JSON] { json["data"] as? [JSON] ?? [] }
func attributes(_ item: JSON) -> JSON { item["attributes"] as? JSON ?? [:] }

/// Serial numbers as hex without leading zeros, upper-cased: the portal and `openssl` format them differently.
func normalizedSerial(_ serial: String) -> String {
    let hex = serial.uppercased().filter(\.isHexDigit)
    let trimmed = hex.drop { $0 == "0" }
    return trimmed.isEmpty ? "0" : String(trimmed)
}

// MARK: Profiles

let certificates = try await request("GET", "/v1/certificates", query: ["limit": "200"])
guard let certificate = items(certificates).first(where: {
    normalizedSerial(attributes($0)["serialNumber"] as? String ?? "") == normalizedSerial(certificateSerial)
}), let certificateID = certificate["id"] as? String else {
    print("error: no certificate with serial \(certificateSerial) in this team. Is IOS_CERTIFICATE_BASE64 a current Apple Distribution certificate?")
    exit(1)
}
print("Signing certificate: \(attributes(certificate)["name"] as? String ?? certificateID)")

let profilesDirectory = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/MobileDevice/Provisioning Profiles")
try FileManager.default.createDirectory(at: profilesDirectory, withIntermediateDirectories: true)

var lines: [String] = []
for bundleIdentifier in bundleIdentifiers {
    let bundles = try await request("GET", "/v1/bundleIds", query: ["filter[identifier]": bundleIdentifier, "limit": "200"])
    var bundle = items(bundles).first { attributes($0)["identifier"] as? String == bundleIdentifier }
    if bundle == nil {
        guard registerMissing else {
            throw Failure(description: "bundle ID \(bundleIdentifier) isn't registered in this team. Pass --register-missing to create it.")
        }
        print("Registering bundle ID \(bundleIdentifier)")
        // Apple rejects dots and other punctuation in the portal's display name.
        let displayName = bundleIdentifier.map { $0.isLetter || $0.isNumber ? $0 : " " }
        let created = try await request("POST", "/v1/bundleIds", body: ["data": [
            "type": "bundleIds",
            "attributes": ["identifier": bundleIdentifier, "name": String(displayName), "platform": "IOS"],
        ]])
        bundle = created["data"] as? JSON
    }
    guard let bundle, let bundleID = bundle["id"] as? String else {
        throw Failure(description: "no bundle ID record for \(bundleIdentifier)")
    }

    let name = "\(namePrefix) \(bundleIdentifier)"
    let requirement = ProfileRequirement(name: name, bundleID: bundleID, profileType: profileType, certificateID: certificateID)
    let existing = try await request("GET", "/v1/profiles", query: [
        "filter[name]": name, "include": "bundleId,certificates", "limit": "200",
    ])
    var profile: JSON?
    for candidate in items(existing) {
        switch requirement.disposition(of: candidate) {
        case .reuse:
            if profile == nil { profile = candidate }
        case .replace:
            if let id = candidate["id"] as? String {
                print("Replacing stale profile \"\(name)\"")
                _ = try await request("DELETE", "/v1/profiles/\(id)")
            }
        case .unrelated:
            continue
        }
    }
    if profile == nil {
        print("Creating profile \"\(name)\"")
        let created = try await request("POST", "/v1/profiles", body: ["data": [
            "type": "profiles",
            "attributes": ["name": name, "profileType": profileType],
            "relationships": [
                "bundleId": ["data": ["type": "bundleIds", "id": bundleID]],
                "certificates": ["data": [["type": "certificates", "id": certificateID]]],
            ],
        ]])
        profile = created["data"] as? JSON
    }

    guard let profile, let content = attributes(profile)["profileContent"] as? String,
          let data = Data(base64Encoded: content), let uuid = attributes(profile)["uuid"] as? String else {
        throw Failure(description: "no profile content for \(bundleIdentifier)")
    }
    let fileExtension = profileType.hasPrefix("MAC_") ? "provisionprofile" : "mobileprovision"
    try data.write(to: profilesDirectory.appendingPathComponent("\(uuid).\(fileExtension)"))
    print("Installed \"\(name)\" (\(uuid))")
    lines.append("\(bundleIdentifier) \(name)")
}

try (lines.joined(separator: "\n") + "\n").write(toFile: outputPath, atomically: true, encoding: .utf8)
