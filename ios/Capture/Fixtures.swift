#if targetEnvironment(simulator)
import SwiftUI
private let screen = CommandLine.arguments.dropFirst().first ?? "setup"
let captureTab = ["calls": 1, "callbacks": 1, "campaigns": 2, "business": 3][screen] ?? 0
let captureCallbacks = screen == "callbacks"
struct AuthDataResult { let user = Auth() }
struct Auth {
    static func auth() -> Auth { Auth() }
    var currentUser: Auth? { nil }
    let isEmailVerified = false
    let email: String? = nil
    func delete() async throws {}
    func signOut() throws {}
    func createUser(withEmail: String, password: String) async throws -> AuthDataResult { throw CancellationError() }
    func signIn(withEmail: String, password: String) async throws -> AuthDataResult { throw CancellationError() }
    func sendPasswordReset(withEmail: String) async throws {}
    func sendEmailVerification() async throws {}
}
struct DeskAPI {
    let base = URL(string: "https://example.invalid")!
    func send<T: Decodable>(_ path: String, method: String = "POST", body: (any Encodable)? = nil) async throws -> T {
        let json: String
        switch path {
        case "receptionist":
            if screen == "verify" {
                json = #"{"state":"approved","version":1,"business_name":"Lotus Dental","language":"en","verification_available":false,"greeting":"Welcome to Lotus Dental. How may I help you?"}"#
                break
            }
            json = screen == "setup" ? #"{"state":"new","version":0,"verification_available":false}"# :
                #"{"state":"test_call","version":1,"business_name":"Lotus Dental","language":"en","greeting":"Welcome to Lotus Dental. How may I help you?","verification_available":true,"number":"+91 80 0000 0000","questions":[{"id":"1","question":"Are weekend appointments available?"}]}"#
        case "onboarding/phone":
            json = #"{"status":"not_started","message":"Verify your business to get your own number.","business_types":["individual","proprietorship"],"suggested_business_type":"individual"}"#
        case "onboarding/business/me":
            json = #"{"business_name":"Lotus Dental","plan_id":"starter","plan_status":"active","total_minutes_consumed":124.5,"retention_days":90}"#
        case "voice-agents/calls":
            json = #"[{"id":"1","user_phone":"+91 ••••• 04126","status":"completed","duration_seconds":139,"created_at":"2027-01-02T06:06:00Z"},{"id":"2","user_phone":"+91 ••••• 21844","status":"no_answer","created_at":"2027-01-02T05:36:00Z"}]"#
        case "agent-callbacks":
            json = #"[{"id":"1","caller_name":"Anil Kumar","caller_phone":"+91 ••••• 04126","status":"new","preferred_time":"After 4 pm","service":"Consultation","notes":"Asked about Saturday appointments."}]"#
        case "campaigns":
            json = #"[{"id":"1","name":"Saturday appointments","goal":"Visit confirmed","mode":"simulation","status":"running","success_count":18,"target_count":25,"contacts_total":80,"counts":{"connected":46}}]"#
        default: throw CancellationError()
        }
        return try JSONDecoder().decode(T.self, from: Data(json.utf8))
    }
}
@main struct PreviewApp: App {
    var body: some Scene {
        WindowGroup {
            Group {
                if screen == "login" { AccessView(api: DeskAPI()) }
                else { OwnerTabs(api: DeskAPI(), signOut: {}) }
            }.tint(Color(red: 0.04, green: 0.49, blue: 0.41))
        }
    }
}
#endif
