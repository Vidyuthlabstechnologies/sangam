import { Navigate, Route, Routes } from "react-router-dom";
import { AppLayout } from "./components/AppLayout";
import { RequireAuth } from "./components/RequireAuth";
import { AuthProvider } from "./lib/auth";
import { AgentBuilderPage } from "./pages/AgentBuilderPage";
import { AgentsPage } from "./pages/AgentsPage";
import { BillingPage } from "./pages/BillingPage";
import { CallsPage } from "./pages/CallsPage";
import { CampaignDetailPage } from "./pages/CampaignDetailPage";
import { CampaignsPage } from "./pages/CampaignsPage";
import { ConnectorsPage } from "./pages/ConnectorsPage";
import { DashboardPage } from "./pages/DashboardPage";
import { ForgotPasswordPage } from "./pages/ForgotPasswordPage";
import { LandingPage } from "./pages/LandingPage";
import { LoginPage } from "./pages/LoginPage";
import { NumbersPage } from "./pages/NumbersPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SignupPage } from "./pages/SignupPage";
import { VerifyEmailPage } from "./pages/VerifyEmailPage";
import { VoicesPage } from "./pages/VoicesPage";
// The old workflow dashboard, kept reachable under /legacy but out of the nav.
import { Dashboard as LegacyDashboard } from "./pages/legacy/Dashboard";
import { WorkflowList } from "./pages/legacy/WorkflowList";
import { WorkflowDetail } from "./pages/legacy/WorkflowDetail";
import { Approvals } from "./pages/legacy/Approvals";
import { Actors } from "./pages/legacy/Actors";
import { Templates } from "./pages/legacy/Templates";
import { Capabilities } from "./pages/legacy/Capabilities";
import { WorkflowBuilder } from "./components/workflow-builder/WorkflowBuilder";

function App() {
  return (
    <AuthProvider>
      <Routes>
        <Route path="/welcome" element={<LandingPage />} />
        <Route path="/pricing" element={<Navigate to="/welcome#pricing" replace />} />
        <Route path="/login" element={<LoginPage />} />
        <Route path="/signup" element={<SignupPage />} />
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/verify-email" element={<VerifyEmailPage />} />
        <Route element={<RequireAuth />}>
          <Route element={<AppLayout />}>
            <Route path="/" element={<DashboardPage />} />
            <Route path="/agents" element={<AgentsPage />} />
            <Route path="/agents/new" element={<AgentBuilderPage />} />
            <Route path="/agents/:id/edit" element={<AgentBuilderPage />} />
            <Route path="/calls" element={<CallsPage />} />
            <Route path="/campaigns" element={<CampaignsPage />} />
            <Route path="/campaigns/:id" element={<CampaignDetailPage />} />
            <Route path="/voices" element={<VoicesPage />} />
            <Route path="/connectors" element={<ConnectorsPage />} />
            <Route path="/numbers" element={<NumbersPage />} />
            <Route path="/billing" element={<BillingPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/legacy" element={<LegacyDashboard />} />
            <Route path="/legacy/workflows" element={<WorkflowList />} />
            <Route path="/legacy/workflows/new" element={<WorkflowBuilder />} />
            <Route path="/legacy/workflows/:id" element={<WorkflowDetail />} />
            <Route path="/legacy/approvals" element={<Approvals />} />
            <Route path="/legacy/actors" element={<Actors />} />
            <Route path="/legacy/templates" element={<Templates />} />
            <Route path="/legacy/capabilities" element={<Capabilities />} />
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </AuthProvider>
  );
}

export default App;
