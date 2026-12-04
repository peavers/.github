/// Classifies API search results before any profile is reused or deleted.
/// A name filter can return the app, its widgets and its Watch app together.
struct ProfileRequirement {
    var name: String
    var bundleID: String
    var profileType: String
    var certificateID: String

    enum Disposition: Equatable {
        case reuse, replace, unrelated
    }

    func disposition(of candidate: JSON) -> Disposition {
        let values = attributes(candidate)
        let relationships = candidate["relationships"] as? JSON
        let bundle = (relationships?["bundleId"] as? JSON)?["data"] as? JSON
        // Fail closed: never select or delete a sibling, another type, or an unidentified bundle.
        guard values["name"] as? String == name,
              values["profileType"] as? String == profileType,
              bundle?["id"] as? String == bundleID else { return .unrelated }
        let certificates = (relationships?["certificates"] as? JSON)?["data"] as? [JSON] ?? []
        return values["profileState"] as? String == "ACTIVE"
            && certificates.contains { $0["id"] as? String == certificateID } ? .reuse : .replace
    }
}
