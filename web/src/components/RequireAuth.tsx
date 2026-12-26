import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { FullPageLoader } from "./States";

/** Signed-in and verified users only. Unverified email accounts go to /verify-email. */
export function RequireAuth() {
  const { isLoading, isAuthenticated, needsVerification } = useAuth();
  const location = useLocation();
  if (isLoading) return <FullPageLoader />;
  if (!isAuthenticated) {
    const next = location.pathname + location.search;
    return <Navigate to={`/login${next && next !== "/" ? `?next=${encodeURIComponent(next)}` : ""}`} replace />;
  }
  if (needsVerification) return <Navigate to="/verify-email" replace />;
  return <Outlet />;
}
