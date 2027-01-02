import { Routes, Route, Navigate } from "react-router-dom";
import { Dashboard } from "./pages/Dashboard";
import { Onboarding } from "./pages/Onboarding";
import { WorkflowList } from "./pages/WorkflowList";
import { WorkflowDetail } from "./pages/WorkflowDetail";
import { Approvals } from "./pages/Approvals";
import { Actors } from "./pages/Actors";
import { Templates } from "./pages/Templates";
import { Capabilities } from "./pages/Capabilities";
import { WorkflowBuilder } from "./components/workflow-builder/WorkflowBuilder";
import { Layout } from "./components/Layout";
import { LoginPage } from "./pages/LoginPage";
import { AuthProvider } from "./lib/auth";

function App() {
  return (
    <AuthProvider>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route element={<Layout />}>
          <Route path="/" element={<Dashboard />} />
          <Route path="/onboarding" element={<Onboarding />} />
          <Route path="/workflows" element={<WorkflowList />} />
          <Route path="/workflows/new" element={<WorkflowBuilder />} />
          <Route path="/workflows/:id" element={<WorkflowDetail />} />
          <Route path="/approvals" element={<Approvals />} />
          <Route path="/actors" element={<Actors />} />
          <Route path="/templates" element={<Templates />} />
          <Route path="/capabilities" element={<Capabilities />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Route>
      </Routes>
    </AuthProvider>
  );
}

export default App;
