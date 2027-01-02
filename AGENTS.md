# Working on Sangamitra

Read [the engineering and launch guide](docs/Sangamitra_Agent_Guide.md) for the launch backlog, source map, test matrix, credentials by environment and handoff format. Check the active branch and intervening commits first. The guide records a point in time.

## Preserve the customer promise

- A business owner can describe the business or give a public website. Let the owner inspect, correct or remove suggestions before approving them. Keep the preview accessible before payment or carrier verification.
- For the self-service receptionist, both phone and text must use the same approved answers. Keep unknowns out of the model. Ask the owner once and save answers only on explicit approval. Test a leading question, two conflicting prices, another tenant and a stale edit.
- Keep the existing full agent builder distinct. Its edit, publish, voice and line endpoints must never weaken the self-service flow.
- Treat a provider redirect as a navigation event. Verify identity and eligibility server-side, enforce a valid plan, reserve one approved route and confirm an inbound exchange. Quarantine an ambiguous assignment. Never share a line across tenants.
- Preserve opt-outs and version history. Tie settlement to the right attempt. Report completed bookings and transfers only with independent evidence.
- Use synthetic identities and mocked provider replies for development. Keep customer data, credentials, signed URLs and signing material out of git and test output. Use only the deployment’s designated secret store. Get release-owner authorization for real purchases, customer contact or publishing.

## Before handing off a change

1. State which user outcome and guide item the change addresses. Reproduce the failure and add a regression test. Inspect schema, Android and iOS callers whenever a route changes.
2. Run the relevant checks in section 7. Distinguish a parser check from a native build, a fixture from a real provider and a review branch from a release.
3. Update the guide with measured results, remaining gaps and the next specific action. Keep claims about speed, quality and launch timing tied to evidence. Leave unrelated work intact.
