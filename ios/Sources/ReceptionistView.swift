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
    @State private var line: PhoneStatus?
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
            // Coming back from the identity check page never proves it passed, so it is read again.
            if value == .active && !review && !busy { refresh() }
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
                    line = try await api.send("onboarding/phone", method: "GET") as PhoneStatus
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
                        TextField("Public answer", text: Binding(
                            get: { resolutions[q.id] ?? "" },
                            set: { resolutions[q.id] = $0 }), axis: .vertical)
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
            } else if let line {
                if line.status == "ready" {
                    Button("Answer my number with these answers") { activate() }
                } else {
                    Text(line.message)
                }
                if line.status == "payment_needed" {
                    PlanPurchase(api: api, paid: { refresh() })
                }
                if line.status == "not_started" {
                    Picker("Business type", selection: $kind) {
                        ForEach(line.business_types, id: \.self) { id in
                            Text(id.replacingOccurrences(of: "_", with: " ").capitalized).tag(id)
                        }
                    }
                    TextField("Email", text: $email).keyboardType(.emailAddress).textInputAutocapitalization(.never)
                    Text("Vobiz gets your business name, email and business type, and checks your identity on its own page.")
                    Button("Verify your business") {
                        openCheck("onboarding/phone", body: ["business_type": kind, "email": email])
                    }.disabled(!email.contains("@"))
                }
                if line.status == "identity_check_pending" || line.status == "identity_check_failed" {
                    Button("Open the check again") { openCheck("onboarding/phone/retry", body: [:]) }
                }
            }
        }
    }

    private func openCheck(_ path: String, body: [String: String]) {
        perform {
            let result: PhoneStatus = try await api.send(path, body: body)
            line = result
            guard let url = result.verification_url else { return }
            guard url.scheme == "https", url.host == "kyc.vobiz.ai", url.user == nil, url.port == nil else {
                throw AlertError(detail: "Invalid verification link.")
            }
            openURL(url)
        }
    }

    private func activate() {
        perform { desk = try await api.send("receptionist/activate") as Desk }
    }

    private func refresh() {
        perform {
            desk = try await api.send("receptionist", method: "GET") as Desk
            if (desk?.version ?? 0) > 0 {
                line = try await api.send("onboarding/phone", method: "GET") as PhoneStatus
                if let suggested = line?.suggested_business_type { kind = suggested }
            }
        }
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

private struct PlanList: Decodable {
    struct Plan: Decodable { let product_id: String }
    let plans: [Plan]
}

private struct PlanReceipt: Decodable { let plan_id: String }

/// Apple checkout for a verified business that has no plan yet. A purchase counts
/// only once the server has confirmed it with Apple, and stays unfinished until then.
private struct PlanPurchase: View {
    let api: DeskAPI
    let paid: () -> Void
    @State private var products: [Product] = []
    @State private var busy = false
    @State private var message = ""

    var body: some View {
        Group {
            if busy { ProgressView() }
            if !message.isEmpty { Text(message).font(.callout) }
            ForEach(products, id: \.id) { product in
                Button { buy(product) } label: {
                    VStack(alignment: .leading) {
                        Text(product.displayName).bold()
                        Text(product.description).font(.footnote)
                        Text(product.displayPrice)
                    }
                }
            }
            if products.isEmpty { Button("Load plans again") { load() } }
            Button("Restore purchases") { restore() }
            Link("Subscription terms", destination: api.base.appendingPathComponent("legal/terms"))
            Link("Privacy policy", destination: api.base.appendingPathComponent("legal/privacy"))
        }
        .disabled(busy)
        .onAppear { if products.isEmpty { load() } }
    }

    private func load() {
        run {
            let list: PlanList = try await api.send("billing/plans", method: "GET")
            products = try await Product.products(for: list.plans.map(\.product_id))
                .sorted { $0.price < $1.price }
            if products.isEmpty { message = "Plans are unavailable in the App Store." }
            // A payment the server never confirmed, or one approved later.
            _ = try await confirmUnfinished()
        }
    }

    private func buy(_ product: Product) {
        run {
            switch try await product.purchase() {
            case .success(let result): try await confirm(result)
            case .pending: message = "Payment pending. Check again after approval."
            case .userCancelled: break
            @unknown default: message = "Check your purchase status before trying again."
            }
        }
    }

    private func restore() {
        run {
            try await AppStore.sync()
            if try await confirmUnfinished() { return }
            // Subscriptions only: a finished 7-day pilot must not be sent again.
            for await result in StoreKit.Transaction.currentEntitlements {
                if case .verified(let tx) = result, tx.productType == .autoRenewable {
                    try await confirm(result)
                    return
                }
            }
            message = "No active purchase found."
        }
    }

    @MainActor private func confirmUnfinished() async throws -> Bool {
        var found = false
        for await result in StoreKit.Transaction.unfinished {
            try await confirm(result)
            found = true
        }
        return found
    }

    @MainActor private func confirm(_ result: VerificationResult<StoreKit.Transaction>) async throws {
        guard case .verified(let tx) = result else {
            throw AlertError(detail: "Apple could not verify this purchase.")
        }
        let _: PlanReceipt = try await api.send("billing/apple/verify",
            body: ["product_id": tx.productID, "transaction_id": String(tx.id)])
        await tx.finish()
        paid()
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
