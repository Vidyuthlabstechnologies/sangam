import SwiftUI
import FirebaseAuth

struct ReceptionistView: View {
    let api: DeskAPI
    let signOut: () -> Void
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var phase
    @State private var desk: Desk?
    @State private var website = ""
    @State private var words = ""
    @State private var name = ""
    @State private var language = "hi"
    @State private var answers: [Fact] = []
    @State private var review = false
    @State private var notes: [String] = []
    @State private var question = ""
    @State private var reply = ""
    @State private var resolutions: [String: String] = [:]
    @State private var kind = "individual"
    @State private var email = Auth.auth().currentUser?.email ?? ""
    @State private var busy = false
    @State private var error = ""
    @State private var deleting = false
    private let languages = ["hi": "हिन्दी", "en": "English", "kn": "ಕನ್ನಡ", "ta": "தமிழ்", "te": "తెలుగు",
                             "ml": "മലയാളം", "mr": "मराठी", "bn": "বাংলা", "gu": "ગુજરાતી", "pa": "ਪੰਜਾਬੀ", "od": "ଓଡ଼ିଆ"]

    var body: some View {
        Form {
            if busy { ProgressView() }
            if !error.isEmpty { Text(error).foregroundStyle(.red) }
            if let current = desk {
                if review || current.version == 0 { builder }
                if review { factEditor }
                if !review && current.version > 0 {
                    tryIt(current)
                    pending(current)
                    activation(current)
                }
            }
            Section {
                Button("Refresh status and questions") { refresh() }.disabled(review)
                Link("Privacy policy", destination: api.base.appendingPathComponent("legal/privacy"))
                Button("Sign out", action: signOut)
                Button("Delete account", role: .destructive) { deleting = true }
            }
        }
        .disabled(busy)
        .navigationTitle("Sangamitra")
        .onAppear { if desk == nil { refresh() } }
        .onChange(of: phase) { value in
            if value == .active && !review && !busy {
                if desk?.state == "verifying" { activate() } else { refresh() }
            }
        }
        .confirmationDialog("Delete your account and business data?", isPresented: $deleting) {
            Button("Delete permanently", role: .destructive) {
                perform {
                    let me: Account = try await api.send("auth/me", method: "GET")
                    let _: Deleted = try await api.send("onboarding/delete-account/" + me.actor_id, method: "DELETE")
                    try await Auth.auth().currentUser?.delete()
                    signOut()
                }
            }
        }
    }

    private var builder: some View {
        Section("Tell us about your business") {
            Picker("Answer in", selection: $language) {
                ForEach(languages.keys.sorted(), id: \.self) { code in
                    Text(languages[code] ?? code).tag(code)
                }
            }
            TextField("Website • optional", text: $website).textInputAutocapitalization(.never).keyboardType(.URL)
            TextField("Describe your services, hours or fees", text: $words, axis: .vertical).lineLimit(3...8)
            Button(review ? "Rebuild preview" : "Build my preview") {
                perform {
                    let result: Preview = try await api.send("receptionist/preview",
                        body: ["website": website, "description": words, "language": language])
                    name = result.business_name
                    answers = result.facts
                    notes = result.warnings + result.questions
                    review = true
                }
            }.disabled(website.isEmpty && words.isEmpty)
        }
    }

    @ViewBuilder private var factEditor: some View {
        Section("Review what callers will hear") {
            ForEach(notes.indices, id: \.self) { i in Text(notes[i]).font(.callout) }
            TextField("Business name", text: $name)
            ForEach(answers.indices, id: \.self) { i in
                VStack(alignment: .leading) {
                    Text(answers[i].source ?? "Your answer").font(.caption).foregroundStyle(.secondary)
                    TextField("Question or topic", text: $answers[i].label)
                    TextField("Approved answer", text: $answers[i].value, axis: .vertical)
                    Button("Remove", role: .destructive) { answers.remove(at: i) }.buttonStyle(.borderless)
                }
            }
            Button("Add an answer") { answers.append(Fact(label: "", value: "")) }
            Button("Approve answers and try it") {
                perform {
                    desk = try await api.send("receptionist/approve", body: Submission(
                        business_name: name, language: language, version: desk?.version ?? 0,
                        facts: answers, confirmed: true)) as Desk
                    review = false
                    words = ""
                    website = ""
                    reply = ""
                }
            }.disabled(name.isEmpty || answers.isEmpty || answers.contains { $0.label.isEmpty || $0.value.isEmpty })
            Button("Cancel changes") { review = false }
        }
    }

    private func tryIt(_ current: Desk) -> some View {
        Section("Try your receptionist") {
            Text(current.greeting ?? "").font(.headline)
            Button("Edit approved answers") {
                answers = current.facts ?? []
                language = current.language ?? "hi"
                name = current.business_name ?? ""
                notes = []
                review = true
            }
            TextField("Ask as a caller", text: $question)
            Button("Try question") {
                perform {
                    let result: Trial = try await api.send("receptionist/try", body: ["text": question])
                    desk = result.desk
                    reply = result.reply
                }
            }.disabled(question.isEmpty)
            if !reply.isEmpty { Text(reply) }
        }
    }

    @ViewBuilder private func pending(_ current: Desk) -> some View {
        if let questions = current.questions, !questions.isEmpty {
            Section("Needs your answer") {
                ForEach(questions) { q in
                    VStack(alignment: .leading) {
                        Text(q.question)
                        TextField("Public answer", text: $resolutions[q.id, default: ""], axis: .vertical)
                        Button("Use on future calls") {
                            perform {
                                desk = try await api.send("receptionist/questions/" + q.id,
                                    body: Resolution(answer: resolutions[q.id] ?? "", version: current.version)) as Desk
                                resolutions[q.id] = nil
                                reply = ""
                            }
                        }.buttonStyle(.borderless).disabled((resolutions[q.id] ?? "").isEmpty)
                    }
                }
            }
        }
    }

    private func activation(_ current: Desk) -> some View {
        Section("Your dedicated number") {
            if let number = current.number {
                Text(current.state == "live" ? "Live" : "Make a test call and exchange a few words.")
                if let url = URL(string: "tel:" + number) { Link(number, destination: url) }
            } else if !current.verification_available {
                Text("Number activation is unavailable. Your answers are saved.")
            } else if ["creating", "assigning"].contains(current.state) {
                Text("Waiting for the carrier. Refresh to check progress.")
            } else {
                Picker("Business type", selection: $kind) {
                    ForEach(["individual", "proprietorship", "partnership", "llp", "private_limited",
                             "public_limited", "trust", "society"], id: \.self) { id in
                        Text(id.replacingOccurrences(of: "_", with: " ").capitalized).tag(id)
                    }
                }
                TextField("Email", text: $email).keyboardType(.emailAddress).textInputAutocapitalization(.never)
                Text("Share your name, email and business type with Vobiz to verify and assign one line. Complete identity checks on its secure page.")
                Button("Agree and verify with Vobiz") {
                    perform {
                        let result: LinkResult = try await api.send("receptionist/verify",
                            body: Verification(email: email, kind: kind, consent: true))
                        guard result.url.scheme == "https", result.url.host == "kyc.vobiz.ai" else {
                            throw AlertError(detail: "Invalid verification link.")
                        }
                        desk = try await api.send("receptionist", method: "GET") as Desk
                        openURL(result.url)
                    }
                }.disabled(!email.contains("@"))
                if current.state == "verifying" { Button("Check verification and activate") { activate() } }
                if current.state == "correction" { Text("The carrier needs a correction. Verify again.") }
            }
        }
    }

    private func activate() {
        perform { desk = try await api.send("receptionist/activate") as Desk }
    }

    private func refresh() {
        perform { desk = try await api.send("receptionist", method: "GET") as Desk }
    }

    private func perform(_ action: @escaping @MainActor () async throws -> Void) {
        guard !busy else { return }
        error = ""
        busy = true
        Task { @MainActor in
            defer { busy = false }
            do { try await action() } catch { self.error = error.localizedDescription }
        }
    }
}
