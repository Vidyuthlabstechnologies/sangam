import Foundation
import FirebaseAuth

struct Fact: Codable, Hashable {
    var label: String
    var value: String
    var source: String?
}

struct OwnerQuestion: Decodable, Identifiable {
    let id: String
    let question: String
}

struct Desk: Decodable {
    let state: String
    let version: Int
    let business_name: String?
    let language: String?
    let greeting: String?
    let facts: [Fact]?
    let number: String?
    let questions: [OwnerQuestion]?
}

struct Preview: Decodable {
    let business_name: String
    let facts: [Fact]
    let warnings: [String]
    let questions: [String]
}

struct Trial: Decodable {
    let reply: String
    let desk: Desk
}

struct Submission: Encodable {
    let business_name: String
    let language: String
    let version: Int
    let facts: [Fact]
    let confirmed: Bool
}

struct Resolution: Encodable {
    let answer: String
    let version: Int
}

/// Where the business has got to in getting its own number (/onboarding/phone).
struct PhoneStatus: Decodable {
    let status: String
    let message: String
    let suggested_business_type: String?
    let business_types: [String]
    let verification_url: URL?
}

struct Account: Decodable { let actor_id: String }
struct Deleted: Decodable {}

struct AlertError: LocalizedError {
    let detail: String
    var errorDescription: String? { detail }
}

struct DeskAPI {
    let base: URL

    func send<Result: Decodable>(_ path: String, method: String = "POST",
                                 body: (any Encodable)? = nil) async throws -> Result {
        guard let user = Auth.auth().currentUser, user.isEmailVerified else {
            throw AlertError(detail: "Verify your email and sign in again.")
        }
        var request = URLRequest(url: base.appendingPathComponent(path))
        request.httpMethod = method
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 30
        let token = try await user.getIDToken()
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(body)
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let error = try? JSONDecoder().decode([String: String].self, from: data)
            throw AlertError(detail: error?["detail"] ?? "Request failed (\(status)). Refresh and try again.")
        }
        return try JSONDecoder().decode(Result.self, from: data)
    }
}
