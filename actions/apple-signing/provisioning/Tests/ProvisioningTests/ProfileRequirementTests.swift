@testable import Provisioning
import Testing

@Suite("Provisioning profile isolation")
struct ProfileRequirementTests {
    private let bundles = ["com.example.meridian", "com.example.meridian.widgets",
                           "com.example.meridian.watchkitapp", "com.example.meridian.watchkitapp.widgets"]

    @Test func repeatDeploymentKeepsEachTargetsOwnProfile() {
        // Reproduce the failed run: the Watch profile is first in the app's broad name search.
        let results = [profile(bundles[2]), profile(bundles[0]), profile(bundles[3]), profile(bundles[1])]
        for bundle in bundles {
            let wanted = requirement(bundle)
            let reusable = results.filter { wanted.disposition(of: $0) == .reuse }
            #expect(reusable.count == 1)
            #expect(reusable.first?["id"] as? String == bundle)
            #expect(!results.contains { wanted.disposition(of: $0) == .replace })
        }
    }

    @Test func missingAppProfileDoesNotReuseOrDeleteItsExtensions() {
        let wanted = requirement(bundles[0])
        for bundle in bundles.dropFirst() {
            #expect(wanted.disposition(of: profile(bundle)) == .unrelated)
            #expect(wanted.disposition(of: profile(bundle, state: "INVALID")) == .unrelated)
        }
    }

    @Test func onlyAnExactStaleProfileCanBeReplaced() {
        let app = bundles[0]
        let wanted = requirement(app)
        #expect(wanted.disposition(of: profile(app, state: "INVALID")) == .replace)
        #expect(wanted.disposition(of: profile(app, certificate: "old-certificate")) == .replace)
        #expect(wanted.disposition(of: profile(app, certificate: "distribution")) == .reuse)
        // Matching text alone is insufficient: wrong bundle/type and missing identity fail closed.
        #expect(wanted.disposition(of: profile(app, bundleID: "different-bundle")) == .unrelated)
        #expect(wanted.disposition(of: profile(app, type: "IOS_APP_DEVELOPMENT")) == .unrelated)
        var unidentified = profile(app)
        unidentified.removeValue(forKey: "relationships")
        #expect(wanted.disposition(of: unidentified) == .unrelated)
        #expect(wanted.disposition(of: [:]) == .unrelated)
    }

    @Test func similarlyNamedProfileForTheSameBundleIsNotOurs() {
        let app = bundles[0]
        var other = profile(app)
        var values = attributes(other)
        values["name"] = "Dayside CI \(app) manual backup"
        values["profileState"] = "INVALID"
        other["attributes"] = values
        #expect(requirement(app).disposition(of: other) == .unrelated)
    }

    private func requirement(_ bundle: String) -> ProfileRequirement {
        ProfileRequirement(name: "Dayside CI \(bundle)", bundleID: bundle, profileType: "IOS_APP_STORE", certificateID: "distribution")
    }

    private func profile(_ bundle: String, state: String = "ACTIVE", certificate: String = "distribution",
                         bundleID: String? = nil, type: String = "IOS_APP_STORE") -> JSON {
        [
            "id": bundle,
            "attributes": ["name": "Dayside CI \(bundle)", "profileState": state, "profileType": type],
            "relationships": [
                "bundleId": ["data": ["id": bundleID ?? bundle, "type": "bundleIds"]],
                "certificates": ["data": [["id": certificate, "type": "certificates"]]],
            ],
        ]
    }
}
