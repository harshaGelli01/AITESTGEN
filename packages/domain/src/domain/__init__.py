"""packages/domain — SQLModel entities and their invariants (architecture Structural Seed).

Story 1.1's `ScaffoldProbe` proved the wiring end-to-end and has been
removed now that the real domain model supersedes it (its own docstring
called this out as safe to do). Stories 1.2/1.3 add the real model:
`Organization`, `PlatformUser`, `Application`, `DiscoveryRun`. Story 2.2 adds
the typed capture entities (`Page`/`Form`/`FormField`/`ValidationRule`/
`Action`/`ApiEndpoint`/`PageTransition` — there is no generic `Evidence`
table, removed 2026-07-18). Story 2.5 adds the derived entities
(`Component`/`ComponentLocator`/`Assertion`). Story 2.6 adds
`Journey`/`Capability`. Story 4.1 adds `Scenario`/`JourneyStep`. Story 4.2
adds `TestSuite`/`TestAsset` (one `TestSuite` per Journey per attempt,
auto-named from the Journey; one `TestAsset` per Scenario, belonging to its
Journey's `TestSuite`). Story 2.22 adds `DiagnosticRecord`, the single sink
table every Discovery Engine v2 heuristic (2.10-2.14, 2.19, 2.21) writes
observability through. The Run All Tests feature adds `ExecutionPolicy`
(per-Application execution allowlist/toggle), `TestRun`/`TestResult`
(one execution attempt and its per-`TestAsset` outcomes), and
`TestResultArtifact` (object-storage pointers for failure screenshots/
traces) — and adds `Scenario.safety_classification`. The Schedules feature
adds `Schedule` (a user-created recurring cadence, backed by a Temporal
Schedule) and `TestRun.schedule_id`.
"""

from domain.accessibility_application import AccessibilityApplication
from domain.accessibility_application_member import AccessibilityApplicationMember
from domain.accessibility_page import AccessibilityPage
from domain.accessibility_page_discovery import (
    A11Y_DISCOVERY_ACTIVE_STATUSES,
    A11Y_DISCOVERY_FINAL_STATUSES,
    AccessibilityPageDiscovery,
)
from domain.action import Action
from domain.activity_event import ActivityCategory, ActivityEvent, ActivityOutcome
from domain.api_endpoint import ApiEndpoint
from domain.application import Application, AuthMethod
from domain.application_access import application_role
from domain.application_environment import (
    ApplicationEnvironment,
    effective_application,
    find_environment,
)
from domain.application_member import (
    APP_ADMIN_ROLE,
    APP_ROLES,
    CONTRIBUTOR_ROLE,
    VIEWER_APP_ROLE,
    ApplicationMember,
)
from domain.approved_domain import ApprovedDomain
from domain.assertion import Assertion
from domain.blocked_task import BlockedTask, BlockedTaskStatus, RequiredType
from domain.capability import Capability, CapabilityStatus
from domain.component import Component
from domain.component_locator import ComponentLocator
from domain.diagnostic_record import DiagnosticRecord
from domain.discovery_error import DiscoveryError, ErrorCode
from domain.discovery_run import DiscoveryRun
from domain.discovery_settings import (
    GENERATION_KEYS,
    DiscoverySettings,
    InteractionLevel,
    RetentionPeriod,
    ScreenshotCapture,
    generation_settings_for,
)
from domain.execution_policy import ExecutionPolicy
from domain.exploration_step import ExplorationStep
from domain.failure_explanation import FailureExplanationRecord, FailureExplanationStatus
from domain.form import Form
from domain.form_field import FormField
from domain.invite import Invite
from domain.journey import Journey, JourneyStatus
from domain.journey_step import JourneyStep
from domain.key_normalization import aggregation_key
from domain.organization import Organization
from domain.organization_limits import (
    LIMITABLE_KEYS,
    RETENTION_ORDER,
    OrganizationLimits,
    capped,
    exceeded,
    limits_for,
    retention_too_short,
)
from domain.page import Page
from domain.page_transition import PageTransition
from domain.password_reset import PasswordReset
from domain.platform_user import STANDARD_USER_ROLE, SUPER_ADMIN_ROLE, PlatformUser
from domain.recording_session import RecordingAuthMode, RecordingSession, RecordingSessionStatus
from domain.run_target import (
    BROWSER_LABELS,
    BROWSERS,
    DEFAULT_BROWSER,
    DEFAULT_VIEWPORT_HEIGHT,
    DEFAULT_VIEWPORT_WIDTH,
    HEAL_BROWSER,
    Browser,
    normalize_browsers,
    validate_viewport,
)
from domain.scenario import Scenario, ScenarioSource, ScenarioType
from domain.schedule import Schedule, ScheduleCadenceType
from domain.synthetic_data_entry import SyntheticDataEntry
from domain.team import (
    DEFAULT_TEAM_NAME,
    TEAM_ADMIN_ROLE,
    TEAM_MEMBER_ROLE,
    TEAM_ROLES,
    Team,
    TeamMember,
)
from domain.test_asset import TestAsset
from domain.test_collection import TestCollection, TestCollectionMember
from domain.test_collection_resolver import runnable_asset_external_ids, runnable_by_scenario
from domain.test_data_entry import TestDataEntry
from domain.test_result import TestResult, TestResultStatus
from domain.test_result_artifact import ArtifactType, TestResultArtifact
from domain.test_run import TestRun, TestRunStatus
from domain.test_run_cancel import (
    CANCELLABLE_TEST_RUN_STATUSES,
    RUN_CANCELLED_MESSAGE,
    apply_test_run_cancel,
    count_tests,
    lock_test_run,
    tally_result_counts,
)
from domain.test_suite import TestSuite
from domain.validation_rule import ValidationRule
from domain.workspace_settings import (
    WorkspaceSettings,
    settings_for_application,
    settings_for_person,
    settings_for_team,
)

__all__ = [
    "AccessibilityApplication",
    "AccessibilityApplicationMember",
    "AccessibilityPage",
    "AccessibilityPageDiscovery",
    "A11Y_DISCOVERY_ACTIVE_STATUSES",
    "A11Y_DISCOVERY_FINAL_STATUSES",
    "WorkspaceSettings",
    "settings_for_application",
    "settings_for_person",
    "settings_for_team",
    "LIMITABLE_KEYS",
    "RETENTION_ORDER",
    "OrganizationLimits",
    "capped",
    "exceeded",
    "limits_for",
    "retention_too_short",
    "STANDARD_USER_ROLE",
    "SUPER_ADMIN_ROLE",
    "application_role",
    "APP_ADMIN_ROLE",
    "APP_ROLES",
    "CONTRIBUTOR_ROLE",
    "VIEWER_APP_ROLE",
    "ApplicationMember",
    "DEFAULT_TEAM_NAME",
    "TEAM_ADMIN_ROLE",
    "TEAM_MEMBER_ROLE",
    "TEAM_ROLES",
    "Team",
    "TeamMember",
    "Action",
    "ActivityCategory",
    "ActivityEvent",
    "ActivityOutcome",
    "ApiEndpoint",
    "Application",
    "ApplicationEnvironment",
    "Assertion",
    "AuthMethod",
    "BlockedTask",
    "BlockedTaskStatus",
    "RequiredType",
    "Capability",
    "CapabilityStatus",
    "Component",
    "ComponentLocator",
    "DiagnosticRecord",
    "DiscoveryError",
    "ErrorCode",
    "DiscoveryRun",
    "DiscoverySettings",
    "GENERATION_KEYS",
    "generation_settings_for",
    "InteractionLevel",
    "RetentionPeriod",
    "ScreenshotCapture",
    "ExecutionPolicy",
    "FailureExplanationRecord",
    "FailureExplanationStatus",
    "ExplorationStep",
    "Form",
    "FormField",
    "ApprovedDomain",
    "Invite",
    "Journey",
    "JourneyStatus",
    "JourneyStep",
    "Organization",
    "Page",
    "PageTransition",
    "PasswordReset",
    "PlatformUser",
    "RecordingAuthMode",
    "RecordingSession",
    "RecordingSessionStatus",
    "Scenario",
    "ScenarioSource",
    "ScenarioType",
    "Schedule",
    "ScheduleCadenceType",
    "SyntheticDataEntry",
    "ArtifactType",
    "TestAsset",
    "TestCollection",
    "TestCollectionMember",
    "runnable_asset_external_ids",
    "runnable_by_scenario",
    "TestDataEntry",
    "TestResult",
    "TestResultStatus",
    "TestResultArtifact",
    "TestRun",
    "TestRunStatus",
    "CANCELLABLE_TEST_RUN_STATUSES",
    "RUN_CANCELLED_MESSAGE",
    "apply_test_run_cancel",
    "count_tests",
    "lock_test_run",
    "tally_result_counts",
    "TestSuite",
    "ValidationRule",
    "aggregation_key",
    "effective_application",
    "find_environment",
    "BROWSERS",
    "BROWSER_LABELS",
    "DEFAULT_BROWSER",
    "DEFAULT_VIEWPORT_HEIGHT",
    "DEFAULT_VIEWPORT_WIDTH",
    "HEAL_BROWSER",
    "Browser",
    "normalize_browsers",
    "validate_viewport",
]
