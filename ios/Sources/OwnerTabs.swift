import SwiftUI
import FirebaseAuth

struct OwnerTabs: View {
    let api: DeskAPI
    let signOut: () -> Void

    var body: some View {
        TabView {
            NavigationStack { ReceptionistView(api: api) }
                .tabItem { Label("Agent", systemImage: "waveform") }
            NavigationStack { CallsTab(api: api) }
                .tabItem { Label("Calls", systemImage: "phone.fill") }
            NavigationStack { Campaigns(api: api) }
                .tabItem { Label("Campaigns", systemImage: "megaphone.fill") }
            NavigationStack { BusinessSettings(api: api, signOut: signOut) }
                .tabItem { Label("Business", systemImage: "building.2.fill") }
        }
    }
}

struct OwnerHeader: View {
    let label: String
    let title: String
    let icon: String
    let detail: String

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(label).font(.subheadline.bold())
                Spacer()
                Image(systemName: icon).accessibilityHidden(true)
            }.foregroundStyle(Color(red: 1, green: 0.74, blue: 0.35))
            Text(title).font(.title.bold()).fixedSize(horizontal: false, vertical: true)
            Text(detail).font(.callout).foregroundStyle(.white.opacity(0.88))
        }
        .foregroundStyle(.white)
        .padding(20)
        .background(LinearGradient(colors: [Color(red: 0.06, green: 0.27, blue: 0.32),
                                            Color(red: 0.06, green: 0.12, blue: 0.19)],
                                   startPoint: .topLeading, endPoint: .bottomTrailing))
        .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
        .listRowInsets(EdgeInsets()).listRowBackground(Color.clear)
        .accessibilityElement(children: .combine).accessibilityAddTraits(.isHeader)
    }
}

private struct ServiceList<Value: Decodable, Content: View>: View {
    let api: DeskAPI
    let path: String
    @ViewBuilder let content: (Value) -> Content
    @State private var data: Value?
    @State private var error: String?
    @State private var loading = false

    var body: some View {
        List {
            if let error {
                Section {
                    Text(error).foregroundStyle(.red)
                    Button("Try again") { Task { await load() } }
                }
            }
            if let data {
                content(data)
            } else if error == nil {
                ProgressView("Loading")
            }
        }
        .listStyle(.insetGrouped)
        .task { await load() }
        .refreshable { await load() }
    }

    @MainActor private func load() async {
        guard !loading else { return }
        loading = true
        defer { loading = false }
        error = nil
        do {
            let result: Value = try await api.send(path, method: "GET")
            if !Task.isCancelled { data = result }
        } catch {
            if !Task.isCancelled { self.error = error.localizedDescription }
        }
    }
}

private struct PhoneCall: Decodable, Identifiable {
    let id: String
    let user_phone: String
    let status: String
    let duration_seconds: Double?
    let created_at: String

    var time: String {
        let parser = ISO8601DateFormatter()
        let raw = created_at.contains("Z") || created_at.contains("+") ? created_at : created_at + "Z"
        parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let precise = parser.date(from: raw)
        parser.formatOptions = [.withInternetDateTime]
        guard let date = precise ?? parser.date(from: raw) else { return created_at }
        return date.formatted(date: .abbreviated, time: .shortened)
    }
}

private struct Transcript: Decodable {
    struct Turn: Decodable { let role: String; let content: String }
    let messages: [Turn]
}

private struct CallsTab: View {
    let api: DeskAPI
    @State private var callbacks = false

    var body: some View {
        VStack(spacing: 0) {
            Picker("Calls", selection: $callbacks) {
                Text("History").tag(false)
                Text("Callbacks").tag(true)
            }.pickerStyle(.segmented).padding(.horizontal).padding(.vertical, 8)
            if callbacks {
                CallbackInbox(api: api)
            } else {
                CallHistory(api: api)
            }
        }
        .background(Color(uiColor: .systemGroupedBackground))
        .navigationTitle("Calls")
    }
}

private struct Callback: Identifiable, Decodable {
    let id: String
    let caller_name: String?
    let caller_phone: String
    let preferred_time: String?
    let urgency: String?
    let service: String?
    let notes: String?
    let status: String
}

private struct CallbackInbox: View {
    let api: DeskAPI
    @State private var reload = UUID()
    @State private var busy: String?
    @State private var error: String?

    var body: some View {
        ServiceList(api: api, path: "agent-callbacks") { (items: [Callback]) in
            let fresh = items.filter { $0.status == "new" }.count
            OwnerHeader(label: "Recent requests", title: "\(fresh) new", icon: "phone.arrow.up.right",
                        detail: "\(items.count) requests in this list")
            if let error { Text(error).foregroundStyle(.red) }
            if items.isEmpty { Text("Callback requests will appear here.") }
            ForEach(items) { item in
                Section {
                    VStack(alignment: .leading, spacing: 8) {
                        if item.urgency == "urgent" {
                            Label("Urgent", systemImage: "exclamationmark.circle.fill")
                                .font(.caption.bold()).foregroundStyle(.red)
                        }
                        Text(item.caller_name ?? "Caller").font(.headline)
                        Text(item.caller_phone).font(.subheadline.monospacedDigit()).textSelection(.enabled)
                        if let service = item.service, !service.isEmpty { Text(service).font(.subheadline.bold()) }
                        if let notes = item.notes, !notes.isEmpty { Text(notes).font(.callout) }
                        if let time = item.preferred_time, !time.isEmpty {
                            Label(time, systemImage: "clock").font(.footnote).foregroundStyle(.secondary)
                        }
                    }.padding(.vertical, 4)
                    Menu {
                        ForEach(["new", "contacted", "closed"], id: \.self) { status in
                            Button(status.capitalized) { update(item, status: status) }
                                .disabled(status == item.status)
                        }
                    } label: {
                        LabeledContent("Status", value: busy == item.id ? "Saving…" : item.status.capitalized)
                    }.disabled(busy != nil)
                }
            }
        }.id(reload)
    }

    private func update(_ item: Callback, status: String) {
        busy = item.id
        error = nil
        Task { @MainActor in
            defer { busy = nil }
            do {
                let _: Callback = try await api.send("agent-callbacks/" + item.id, method: "PATCH",
                                                     body: ["status": status])
                reload = UUID()
            } catch { self.error = error.localizedDescription }
        }
    }
}

private struct CallHistory: View {
    let api: DeskAPI
    @State private var search = ""

    var body: some View {
        ServiceList(api: api, path: "voice-agents/calls") { (calls: [PhoneCall]) in
            let completed = calls.filter { $0.status == "completed" }.count
            let failed = calls.filter { $0.status == "failed" }.count
            let matches = calls.filter {
                search.isEmpty || $0.user_phone.contains(search) || $0.status.localizedCaseInsensitiveContains(search)
            }
            OwnerHeader(label: "Recent calls", title: "\(calls.count) total", icon: "phone.fill",
                        detail: "\(completed) completed · \(failed) failed")
            Section("History") {
                if matches.isEmpty {
                    Text(calls.isEmpty ? "Your first call will appear here." : "No matching calls.")
                }
                ForEach(matches) { call in
                    NavigationLink {
                        ServiceList(api: api, path: "voice-agents/calls/" + call.id + "/transcript") { (log: Transcript) in
                            Section(call.time) {
                                if log.messages.isEmpty { Text("No transcript available.") }
                                ForEach(log.messages.indices, id: \.self) { index in
                                    let turn = log.messages[index]
                                    VStack(alignment: .leading, spacing: 6) {
                                        Text(turn.role.capitalized).font(.caption.bold()).foregroundStyle(.secondary)
                                        Text(turn.content)
                                    }.padding(.vertical, 4)
                                }
                            }
                        }.navigationTitle(call.user_phone).navigationBarTitleDisplayMode(.inline)
                    } label: {
                        VStack(alignment: .leading, spacing: 5) {
                            Text(call.user_phone).font(.headline.monospacedDigit())
                            Text(call.time).font(.subheadline).foregroundStyle(.secondary)
                            HStack {
                                Text(call.status.replacingOccurrences(of: "_", with: " ").capitalized)
                                if let seconds = call.duration_seconds {
                                    Spacer()
                                    Text(Duration.seconds(seconds).formatted(.time(pattern: .minuteSecond)))
                                        .monospacedDigit()
                                }
                            }.font(.caption.bold())
                        }.padding(.vertical, 5)
                    }
                }
            }
        }
        .searchable(text: $search, prompt: "Phone or status")
    }
}

private struct Campaign: Decodable, Identifiable {
    let id: String
    let name: String
    let goal: String
    let mode: String
    let status: String
    let success_count: Int
    let target_count: Int
    let contacts_total: Int
    let counts: [String: Int]
    let hold_reason: String?

    var caption: String {
        let state = hold_reason == nil ? status.replacingOccurrences(of: "_", with: " ").capitalized : "On hold"
        return (mode == "simulation" ? "Simulation" : "Live mode") + " · " + state
    }
}

private struct Campaigns: View {
    let api: DeskAPI
    @State private var busy = false
    @State private var error: String?
    @State private var reload = UUID()

    var body: some View {
        ServiceList(api: api, path: "campaigns") { (items: [Campaign]) in
            let real = items.filter { $0.mode == "live" }
            let running = real.filter { $0.status == "running" && $0.hold_reason == nil }.count
            OwnerHeader(label: "Live campaigns", title: "\(running) running", icon: "megaphone.fill",
                        detail: "\(real.count) in the latest results · Simulations excluded")
            Section {
                Button {
                    busy = true
                    error = nil
                    Task { @MainActor in
                        defer { busy = false }
                        do {
                            let _: Campaign = try await api.send("campaigns/demo", body: ["start": true])
                            reload = UUID()
                        } catch { self.error = error.localizedDescription }
                    }
                } label: {
                    Label(busy ? "Starting…" : "Run a simulation", systemImage: "play.circle.fill")
                }.disabled(busy)
                if let error { Text(error).foregroundStyle(.red) }
            } footer: {
                Text("Creates a saved example with sample contacts. No phone calls are placed.")
            }
            ForEach(items) { campaign in
                Section {
                    DisclosureGroup {
                        LabeledContent("Contacts", value: String(campaign.contacts_total))
                        LabeledContent("Answered", value: String(campaign.counts["connected"] ?? 0))
                        LabeledContent("No answer", value: String(campaign.counts["no_answer"] ?? 0))
                        LabeledContent("Failed", value: String(campaign.counts["failed"] ?? 0))
                        if let reason = campaign.hold_reason { Text(reason).font(.callout) }
                    } label: {
                        VStack(alignment: .leading, spacing: 9) {
                            Text(campaign.caption).font(.caption.bold()).foregroundStyle(.secondary)
                            Text(campaign.name).font(.headline)
                            ProgressView(value: min(Double(campaign.success_count) / Double(max(1, campaign.target_count)), 1))
                                .accessibilityLabel(campaign.goal)
                            Text("\(campaign.success_count) of \(campaign.target_count) · \(campaign.goal)").font(.subheadline)
                        }.padding(.vertical, 6)
                    }
                }
            }
        }
        .id(reload)
        .navigationTitle("Campaigns")
    }
}

private struct BusinessProfile: Decodable {
    let business_name: String
    let plan_id: String?
    let plan_status: String?
    let total_minutes_consumed: Double?
    let retention_days: Int

    var plan: String {
        switch plan_status {
        case "active": return (plan_id?.capitalized ?? "Plan") + " · Active"
        case "expired": return (plan_id?.capitalized ?? "Plan") + " · Expired"
        case "none": return "No active plan"
        default: return "Plan status unavailable"
        }
    }
}

private struct BusinessSettings: View {
    let api: DeskAPI
    let signOut: () -> Void
    @State private var deleting = false
    @State private var busy = false
    @State private var message = ""
    @State private var profile: BusinessProfile?
    @State private var name = ""
    @State private var days = 90

    private struct Changes: Encodable {
        let business_name: String
        let retention_days: Int
    }

    var body: some View {
        Form {
            if busy { ProgressView() }
            if !message.isEmpty { Text(message).font(.callout) }
            if let profile {
                OwnerHeader(label: "Plan and usage", title: profile.business_name,
                            icon: "chart.bar.fill", detail: profile.plan)
                if let minutes = profile.total_minutes_consumed {
                    LabeledContent("Call minutes to date", value: minutes.formatted())
                        .monospacedDigit()
                }
                Section("Business profile") {
                    TextField("Business name", text: $name)
                    Picker("Keep transcripts", selection: $days) {
                        ForEach(Array(Set([30, 90, 180, 365, profile.retention_days])).sorted(), id: \.self) { n in
                            Text("\(n) days").tag(n)
                        }
                    }
                    Button("Save changes") {
                        perform {
                            let edit = Changes(business_name: name.trimmingCharacters(in: .whitespacesAndNewlines),
                                               retention_days: days)
                            let _: BusinessProfile = try await api.send("onboarding/business/me", method: "PATCH", body: edit)
                            try await load()
                            message = "Changes saved."
                        }
                    }.disabled(!(2...120).contains(name.trimmingCharacters(in: .whitespacesAndNewlines).count)
                        || (name == profile.business_name && days == profile.retention_days))
                }
            }
            Section {
                Button("Refresh profile") { perform { try await load() } }
                    .disabled(profile.map { name != $0.business_name || days != $0.retention_days } ?? false)
                Link("Privacy policy", destination: api.base.appendingPathComponent("legal/privacy"))
                Button("Sign out", action: signOut)
            }
            Section {
                Button("Delete account", role: .destructive) { deleting = true }
            }
        }
        .navigationTitle("Business")
        .disabled(busy)
        .scrollDismissesKeyboard(.interactively)
        .onAppear { if profile == nil && !busy { perform { try await load() } } }
        .confirmationDialog("Delete your account and business data?", isPresented: $deleting,
                            titleVisibility: .visible) {
            Button("Delete permanently", role: .destructive) {
                perform {
                    let me: Account = try await api.send("auth/me", method: "GET")
                    let _: Deleted = try await api.send("onboarding/delete-account/" + me.actor_id, method: "DELETE")
                    try await Auth.auth().currentUser?.delete()
                    signOut()
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("This permanently removes your profile and releases your agent’s phone number.")
        }
    }

    @MainActor private func load() async throws {
        let result: BusinessProfile = try await api.send("onboarding/business/me", method: "GET")
        profile = result
        name = result.business_name
        days = result.retention_days
    }

    private func perform(_ work: @escaping @MainActor () async throws -> Void) {
        busy = true
        message = ""
        Task { @MainActor in
            defer { busy = false }
            do { try await work() } catch { message = error.localizedDescription }
        }
    }
}
