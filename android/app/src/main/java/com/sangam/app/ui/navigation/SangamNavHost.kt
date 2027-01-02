package com.sangam.app.ui.navigation

import androidx.compose.runtime.Composable
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.navArgument
import com.sangam.app.ui.screens.*

object Routes {
    const val LOGIN = "login"
    const val DASHBOARD = "dashboard"
    const val ONBOARDING_WIZARD = "onboarding_wizard"
    const val CALL_INBOX = "call_inbox"
    const val WORKFLOWS = "workflows"
    const val WORKFLOW_DETAIL = "workflows/{workflowId}"
    const val APPROVALS = "approvals"
    const val ACTORS = "actors"
    const val AI_ASSISTANT = "ai_assistant"
    const val VOICE_WORKFLOW = "voice_workflow"
    const val VOICE_AGENTS = "voice_agents"
    const val CAMPAIGNS = "campaigns"
    const val CAMPAIGN_LIVE = "campaigns/{campaignId}"
    const val VENDORS = "vendors"
    const val VENDOR_ADD = "vendors/add"
    const val VENDOR_DETAIL = "vendors/{vendorId}"
    const val BUSINESS_SETTINGS = "business_settings"
    const val AGENTS = "agents"
    const val AGENT_EDIT = "agents/edit?agentId={agentId}"
    const val AGENT_TEST = "agents/{agentId}/test"
    const val LINES = "lines"
    const val RECEPTIONIST = "receptionist"
    const val CALLS = "calls"
    const val CALL_DETAIL = "calls/{callId}"
    const val VOICES = "voices"
    const val CONNECTORS = "connectors"

    fun workflowDetail(id: String) = "workflows/$id"
    fun vendorDetail(id: String) = "vendors/$id"
    fun campaignLive(id: String) = "campaigns/$id"
    fun agentEdit(id: String? = null) = if (id == null) "agents/edit" else "agents/edit?agentId=$id"
    fun agentTest(id: String) = "agents/$id/test"
    fun callDetail(id: String) = "calls/$id"
}

@Composable
fun SangamNavHost(
    navController: NavHostController,
    startDestination: String,
) {
    NavHost(navController = navController, startDestination = startDestination) {
        composable(Routes.LOGIN) {
            LoginScreen(
                onLoginSuccess = { isNewUser ->
                    // Dashboard is always the root, so Back from onboarding lands there.
                    navController.navigate(Routes.DASHBOARD) {
                        popUpTo(Routes.LOGIN) { inclusive = true }
                    }
                    if (isNewUser) {
                        navController.navigate(Routes.ONBOARDING_WIZARD)
                    }
                },
            )
        }
        composable(Routes.DASHBOARD) {
            DashboardScreen(
                onNavigateToOnboarding = { navController.navigate(Routes.ONBOARDING_WIZARD) },
                onNavigateToCallInbox = { navController.navigate(Routes.CALL_INBOX) },
                onNavigateToWorkflows = { navController.navigate(Routes.WORKFLOWS) },
                onNavigateToApprovals = { navController.navigate(Routes.APPROVALS) },
                onNavigateToActors = { navController.navigate(Routes.ACTORS) },
                onNavigateToAIAssistant = { navController.navigate(Routes.AI_ASSISTANT) },
                onNavigateToVoiceWorkflow = { navController.navigate(Routes.VOICE_WORKFLOW) },
                onNavigateToVoiceAgents = { navController.navigate(Routes.VOICE_AGENTS) },
                onNavigateToCampaigns = { navController.navigate(Routes.CAMPAIGNS) },
                onNavigateToVendors = { navController.navigate(Routes.VENDORS) },
                onNavigateToBusinessSettings = { navController.navigate(Routes.BUSINESS_SETTINGS) },
                onOpenWorkflow = { id -> navController.navigate(Routes.workflowDetail(id)) },
                onNavigate = { route -> navController.navigate(route) },
                onSignOut = {
                    navController.navigate(Routes.LOGIN) {
                        popUpTo(0) { inclusive = true }
                    }
                },
            )
        }
        composable(Routes.BUSINESS_SETTINGS) {
            BusinessSettingsScreen(onBack = { navController.popBackStack() })
        }
        composable(Routes.ONBOARDING_WIZARD) {
            OnboardingWizardScreen(
                onBack = { navController.popBackStack() },
                onOpenCallInbox = { navController.navigate(Routes.CALL_INBOX) },
                onAccountDeleted = {
                    navController.navigate(Routes.LOGIN) {
                        popUpTo(0) { inclusive = true }
                    }
                },
            )
        }
        composable(Routes.RECEPTIONIST) {
            ReceptionistScreen(onBack = { navController.popBackStack() })
        }
        composable(Routes.CALL_INBOX) {
            CallInboxScreen(
                onBack = { navController.popBackStack() },
            )
        }
        composable(Routes.VENDORS) {
            VendorListScreen(
                onBack = { navController.popBackStack() },
                onVendorClick = { id -> navController.navigate(Routes.vendorDetail(id)) },
                onAddVendor = { navController.navigate(Routes.VENDOR_ADD) },
            )
        }
        composable(Routes.VENDOR_ADD) {
            val ctx = androidx.compose.ui.platform.LocalContext.current
            AddVendorScreen(
                onDone = { id ->
                    navController.navigate(Routes.vendorDetail(id)) {
                        popUpTo(Routes.VENDORS)
                    }
                },
                onBack = { navController.popBackStack() },
                // Bundled synthetic licence stands in for the camera so the
                // flow is demonstrable on an emulator with no camera.
                sampleLicenceBytes = {
                    ctx.assets.open("sample_cdsco_licence.pdf").use { it.readBytes() }
                },
            )
        }
        composable(
            route = Routes.VENDOR_DETAIL,
            arguments = listOf(navArgument("vendorId") { type = NavType.StringType }),
        ) { backStackEntry ->
            val vendorId = backStackEntry.arguments?.getString("vendorId") ?: return@composable
            VendorDetailScreen(
                vendorId = vendorId,
                onBack = { navController.popBackStack() },
                onQualificationSubmitted = { },
            )
        }
        composable(Routes.WORKFLOWS) {
            WorkflowListScreen(
                onBack = { navController.popBackStack() },
                onWorkflowClick = { id -> navController.navigate(Routes.workflowDetail(id)) },
                onVoiceCreate = { navController.navigate(Routes.VOICE_WORKFLOW) },
            )
        }
        composable(
            route = Routes.WORKFLOW_DETAIL,
            arguments = listOf(navArgument("workflowId") { type = NavType.StringType }),
        ) { backStackEntry ->
            val workflowId = backStackEntry.arguments?.getString("workflowId") ?: return@composable
            WorkflowDetailScreen(
                workflowId = workflowId,
                onBack = { navController.popBackStack() },
            )
        }
        composable(Routes.APPROVALS) {
            ApprovalsScreen(
                onBack = { navController.popBackStack() },
                onWorkflowClick = { id -> navController.navigate(Routes.workflowDetail(id)) },
            )
        }
        composable(Routes.ACTORS) {
            ActorsScreen(onBack = { navController.popBackStack() })
        }
        composable(Routes.AI_ASSISTANT) {
            AIAssistantScreen(
                onBack = { navController.popBackStack() },
            )
        }
        composable(Routes.VOICE_AGENTS) {
            VoiceAgentsScreen(onBack = { navController.popBackStack() })
        }
        composable(Routes.CAMPAIGNS) {
            CampaignsScreen(
                onBack = { navController.popBackStack() },
                onOpenCampaign = { id -> navController.navigate(Routes.campaignLive(id)) },
            )
        }
        composable(
            route = Routes.CAMPAIGN_LIVE,
            arguments = listOf(navArgument("campaignId") { type = NavType.StringType }),
        ) { entry ->
            CampaignLiveScreen(
                campaignId = entry.arguments?.getString("campaignId") ?: "",
                onBack = { navController.popBackStack() },
            )
        }
        composable(Routes.VOICE_WORKFLOW) {
            VoiceWorkflowScreen(
                onBack = { navController.popBackStack() },
                onWorkflowCreated = {
                    navController.navigate(Routes.WORKFLOWS) {
                        popUpTo(Routes.DASHBOARD)
                    }
                },
            )
        }
            composable(Routes.AGENTS) {
            AgentsScreen(
                onBack = { navController.popBackStack() },
                onOpenAgent = { id -> navController.navigate(Routes.agentEdit(id)) },
                onCreateAgent = { navController.navigate(Routes.agentEdit()) },
            )
        }
        composable(
            route = Routes.AGENT_EDIT,
            arguments = listOf(navArgument("agentId") { type = NavType.StringType; nullable = true; defaultValue = null }),
        ) { entry ->
            AgentBuilderScreen(
                agentId = entry.arguments?.getString("agentId"),
                onBack = { navController.popBackStack() },
                onSaved = { id ->
                    navController.navigate(Routes.agentEdit(id)) { popUpTo(Routes.AGENTS) }
                },
                onTest = { id -> navController.navigate(Routes.agentTest(id)) },
            )
        }
        composable(
            route = Routes.AGENT_TEST,
            arguments = listOf(navArgument("agentId") { type = NavType.StringType }),
        ) { entry ->
            AgentTestScreen(
                agentId = entry.arguments?.getString("agentId") ?: "",
                onBack = { navController.popBackStack() },
            )
        }
        composable(Routes.LINES) {
            IncomingCallsScreen(
                onBack = { navController.popBackStack() },
                onCreateAgent = { navController.navigate(Routes.agentEdit()) },
            )
        }
        composable(Routes.CALLS) {
            CallHistoryScreen(
                onBack = { navController.popBackStack() },
                onOpenCall = { id -> navController.navigate(Routes.callDetail(id)) },
            )
        }
        composable(
            route = Routes.CALL_DETAIL,
            arguments = listOf(navArgument("callId") { type = NavType.StringType }),
        ) { entry ->
            CallDetailScreen(
                callId = entry.arguments?.getString("callId") ?: "",
                onBack = { navController.popBackStack() },
            )
        }
        composable(Routes.VOICES) { VoicesScreen(onBack = { navController.popBackStack() }) }
        composable(Routes.CONNECTORS) { ConnectorsScreen(onBack = { navController.popBackStack() }) }
    }
}
