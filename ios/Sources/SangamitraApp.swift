import SwiftUI
import FirebaseCore
import FirebaseAuth

@main
struct SangamitraApp: App {
    private let api: DeskAPI?

    init() {
        if Bundle.main.url(forResource: "GoogleService-Info", withExtension: "plist") != nil,
           let raw = Bundle.main.object(forInfoDictionaryKey: "APIBaseURL") as? String,
           let base = URL(string: raw), base.scheme == "https",
           let host = base.host, !host.hasSuffix(".invalid") {
            FirebaseApp.configure()
            api = DeskAPI(base: base)
        } else {
            api = nil
        }
    }

    var body: some Scene {
        WindowGroup {
            if let api {
                AccessView(api: api).tint(Color(red: 0.04, green: 0.49, blue: 0.41))
            } else {
                Text("This build needs an iOS Firebase configuration and an HTTPS API address.")
                    .padding()
            }
        }
    }
}

struct AccessView: View {
    let api: DeskAPI
    @State private var signedIn = Auth.auth().currentUser?.isEmailVerified == true
    @State private var email = ""
    @State private var password = ""
    @State private var message = ""
    @State private var busy = false

    var body: some View {
        Group {
            if signedIn {
                OwnerTabs(api: api) {
                    try? Auth.auth().signOut()
                    signedIn = false
                    password = ""
                    message = ""
                }
            } else {
                NavigationStack {
                    Form {
                        OwnerHeader(label: "Sangamitra", title: "Your AI receptionist", icon: "waveform",
                                    detail: "Set up your business, review answers and manage calls.")
                        Section {
                            TextField("Email", text: $email).keyboardType(.emailAddress)
                                .textContentType(.emailAddress).textInputAutocapitalization(.never)
                            SecureField("Password", text: $password).textContentType(.password)
                            Button { authenticate(create: false) } label: {
                                Text("Sign in").frame(maxWidth: .infinity)
                            }.buttonStyle(.borderedProminent).controlSize(.large)
                            Button("Create business account") { authenticate(create: true) }
                            Button("Send password reset email") {
                                perform {
                                    try await Auth.auth().sendPasswordReset(withEmail: email)
                                    message = "Check your inbox for a reset link."
                                }
                            }
                        }.disabled(busy)
                        if busy { ProgressView() }
                        if !message.isEmpty { Text(message) }
                        Link("Privacy policy", destination: api.base.appendingPathComponent("legal/privacy"))
                    }.scrollDismissesKeyboard(.interactively)
                }
            }
        }
    }

    private func perform(_ action: @escaping @MainActor () async throws -> Void) {
        busy = true
        message = ""
        Task { @MainActor in
            defer { busy = false }
            do { try await action() } catch { message = error.localizedDescription }
        }
    }

    private func authenticate(create: Bool) {
        perform {
            let result: AuthDataResult
            if create {
                result = try await Auth.auth().createUser(withEmail: email, password: password)
            } else {
                result = try await Auth.auth().signIn(withEmail: email, password: password)
            }
            guard result.user.isEmailVerified else {
                try await result.user.sendEmailVerification()
                try Auth.auth().signOut()
                message = "Open the verification email, then sign in."
                return
            }
            password = ""
            signedIn = true
        }
    }
}
