import SwiftUI
import StoreKit
import FirebaseAuth

struct ReceptionistView: View {
    let api: DeskAPI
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
    private let languages = ["hi": "हिन्दी", "en": "English", "kn": "ಕನ್ನಡ", "ta": "தமிழ்", "te": "తెలుగు",
                             "ml": "മലയാളം", "mr": "मराठी", "bn": "বাংলা", "gu": "ગુજરાતી", "pa": "ਪੰਜਾਬੀ", "od": "ଓଡ଼ିଆ"]

    var body: some View {
        Form {
            if busy { ProgressView() }
            if !error.isEmpty { Text(error).foregroundStyle(.red) }
            if let current = desk {
                progressHeader(current)
                if !review && current.version == 0 { builder }
                if review { factEditor }
                if !review && current.version > 0 {
                    tryIt(current)
                    pending(current)
                    activation(current)
                }
            }
            if !review && desk?.version != 0 {
                Button("Refresh status and questions") { refresh() }
            }
        }
        .disabled(busy)
        .navigationTitle("Sangamitra")
        .navigationBarTitleDisplayMode(.inline)
        .scrollDismissesKeyboard(.interactively)
        .onAppear { if desk == nil { refresh() } }
        .onChange(of: phase) { value in
            if value == .active && !review && !busy {
                if desk?.state == "verifying" { activate() } else { refresh() }
            }
        }
    }

    private func progressHeader(_ current: Desk) -> some View {
        let step = review ? 2 : current.version == 0 ? 1 : 3
        let live = !review && current.state == "live"
        let title = review ? "Review the answers" : current.business_name ?? "Tell us about your business"
        let gold = Color(red: 1, green: 0.74, blue: 0.35)
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(live ? "Live" : "Step \(step) of 3").font(.subheadline.bold())
                Spacer()
                Image(systemName: live ? "phone.fill" : "waveform").accessibilityHidden(true)
            }.foregroundStyle(gold)
            Text(title).font(.title2.bold()).foregroundStyle(.white)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 6) {
                ForEach(1...3, id: \.self) { position in
                    Capsule().fill(position <= step ? gold : Color.white.opacity(0.24)).frame(height: 4)
                }
            }.accessibilityHidden(true)
        }
        .padding(18)
        .background(Color(red: 0.06, green: 0.17, blue: 0.22))
        .clipShape(RoundedRectangle(cornerRadius: 20))
        .listRowInsets(EdgeInsets())
        .listRowBackground(Color.clear)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }

    private var languagePicker: some View {
        Picker("Answer in", selection: $language) {
            ForEach(languages.keys.sorted(), id: \.self) { code in
                Text(languages[code] ?? code).tag(code)
            }
        }
    }

    private var builder: some View {
        Section {
            Text("A short description or a website is enough. You can also use both.")
                .font(.callout).foregroundStyle(.secondary)
            TextField("Describe your services, hours or fees", text: $words, axis: .vertical)
                .lineLimit(3...8).accessibilityLabel("Business description")
            TextField("Website (optional)", text: $website).textInputAutocapitalization(.never)
                .keyboardType(.URL).autocorrectionDisabled()
            languagePicker
            Button {
                perform {
                    let result: Preview = try await api.send("receptionist/preview",
                        body: ["website": website, "description": words, "language": language])
                    name = result.business_name
                    answers = result.facts
                    notes = result.warnings + result.questions
                    review = true
                }
            } label: {
                Label("Build my preview", systemImage: "arrow.right").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(website.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                      words.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
    }

    @ViewBuilder private var factEditor: some View {
        Section {
            Text("Your receptionist reads approved answers word for word. Remove anything uncertain.")
                .font(.callout).foregroundStyle(.secondary)
            languagePicker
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
            Button("Cancel changes") {
                language = desk?.language ?? language
                error = ""
                review = false
            }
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
            if !reply.isEmpty {
                Text(reply).padding(14).frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.orange.opacity(0.14), in: RoundedRectangle(cornerRadius: 14))
            }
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
                ManagedNumber(api: api, activate: activate)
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

private struct PhoneStatus: Decodable {
    let status: String
    let message: String
    let verification_url: URL?
    let business_types: [String]?
    let suggested_business_type: String?
}

private struct PlanList: Decodable {
    struct Plan: Decodable { let product_id: String }
    let plans: [Plan]
}

private struct PlanReceipt: Decodable { let plan_id: String }

private struct ManagedNumber: View {
    let api: DeskAPI
    let activate: () -> Void
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var phase
    @State private var phone: PhoneStatus?
    @State private var kind = ""
    @State private var email = Auth.auth().currentUser?.email ?? ""
    @State private var products: [Product] = []
    @State private var busy = false
    @State private var message = ""

    var body: some View {
        Group {
            if busy { ProgressView() }
            if !message.isEmpty { Text(message).font(.callout) }
            if let phone {
                Text(phone.message)
                switch phone.status {
                case "not_started":
                    Picker("Business type", selection: $kind) {
                        Text("Select").tag("")
                        ForEach(phone.business_types ?? [], id: \.self) { item in
                            Text(item.replacingOccurrences(of: "_", with: " ").capitalized).tag(item)
                        }
                    }
                    TextField("Email", text: $email)
                        .keyboardType(.emailAddress).textInputAutocapitalization(.never)
                    Text("Continue to share your business details and email with Vobiz. Upload documents on its secure page.")
                        .font(.footnote).foregroundStyle(.secondary)
                    Button("Agree and verify with Vobiz") { verify(retry: false) }
                        .disabled(kind.isEmpty || !email.contains("@"))
                case "identity_check_failed", "identity_check_pending":
                    Button("Reopen verification") { verify(retry: true) }
                case "payment_needed":
                    ForEach(products, id: \.id) { product in
                        Button {
                            run {
                                switch try await product.purchase() {
                                case .success(let result): try await confirm(result)
                                case .pending: message = "Payment pending. Check again after approval."
                                case .userCancelled: break
                                @unknown default: message = "Check your purchase status before trying again."
                                }
                            }
                        } label: {
                            VStack(alignment: .leading) {
                                Text(product.displayName).bold()
                                Text(product.description).font(.footnote)
                                Text(product.displayPrice)
                            }
                        }
                    }
                    Button("Restore purchases") {
                        run {
                            try await AppStore.sync()
                            for await result in StoreKit.Transaction.currentEntitlements {
                                if case .verified(let tx) = result, products.contains(where: { $0.id == tx.productID }) {
                                    try await confirm(result)
                                    return
                                }
                            }
                            message = "No active purchase found."
                        }
                    }
                    Link("Subscription terms", destination: api.base.appendingPathComponent("legal/terms"))
                    Link("Privacy policy", destination: api.base.appendingPathComponent("legal/privacy"))
                case "ready":
                    Button("Connect my receptionist for a test call", action: activate)
                default: EmptyView()
                }
            }
            Button("Refresh number status") { run { try await load() } }
        }
        .disabled(busy)
        .onAppear { if phone == nil { run { try await load() } } }
        .onChange(of: phase) { value in
            if value == .active { run { try await load() } }
        }
    }

    @MainActor private func confirm(_ result: VerificationResult<StoreKit.Transaction>) async throws {
        guard case .verified(let tx) = result else {
            throw AlertError(detail: "Apple could not verify this purchase.")
        }
        let _: PlanReceipt = try await api.send("billing/apple/verify",
            body: ["product_id": tx.productID, "transaction_id": String(tx.id)])
        await tx.finish()
        try await load()
    }

    private func verify(retry: Bool) {
        run {
            let body = retry ? [:] : ["business_type": kind, "email": email]
            let response: PhoneStatus = try await api.send(retry ? "onboarding/phone/retry" : "onboarding/phone", body: body)
            phone = response
            guard let url = response.verification_url else { try await load(); return }
            guard url.scheme == "https", url.host == "kyc.vobiz.ai", url.user == nil, url.port == nil else {
                throw AlertError(detail: "Invalid verification link.")
            }
            openURL(url)
        }
    }

    @MainActor private func load() async throws {
        let next: PhoneStatus = try await api.send("onboarding/phone", method: "GET")
        phone = next
        if kind.isEmpty { kind = next.suggested_business_type ?? "" }
        if next.status == "payment_needed" {
            let list: PlanList = try await api.send("billing/plans", method: "GET")
            let ids = list.plans.map(\.product_id)
            products = try await Product.products(for: ids).sorted { $0.price < $1.price }
            if products.isEmpty { message = "Plans are unavailable in the App Store. Refresh to try again." }
        }
    }

    private func run(_ work: @escaping @MainActor () async throws -> Void) {
        guard !busy else { return }
        busy = true
        message = ""
        Task { @MainActor in
            defer { busy = false }
            do { try await work() } catch { message = error.localizedDescription }
        }
    }
}
