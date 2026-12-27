"""
Central configuration for Agent Middleware API.
All settings are loaded from environment variables for zero-GUI deployment.
"""

import math
from decimal import Decimal
from enum import Enum
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache


class DuplicateGuardMode(str, Enum):
    """Cross-key duplicate detection enforcement mode."""

    OFF = "off"
    LOG = "log"
    ENFORCE = "enforce"


class ReplanGuardMode(str, Enum):
    """Wallet-scoped re-plan guard mode. ``log_only`` never blocks a call."""

    OFF = "off"
    LOG_ONLY = "log_only"
    ENFORCE = "enforce"


# Velocity counters are integer minor units of a credit (credits are stored as
# Numeric(20, 8)). Redis INCRBY is exact on int64, but the Lua comparison runs
# on doubles, so every counter value must stay below 2**53 to compare exactly.
WALLET_VELOCITY_MINOR_UNITS_PER_CREDIT = 10**8
WALLET_VELOCITY_MAX_CREDITS_CEILING = Decimal(2**52) / Decimal(
    WALLET_VELOCITY_MINOR_UNITS_PER_CREDIT
)


class Settings(BaseSettings):
    """
    Application settings. All values sourced from environment variables.
    Agents authenticate via API keys passed in the X-API-Key header.
    """

    # --- Application ---
    APP_NAME: str = "Agent Middleware API"
    APP_VERSION: str = "1.3.0"
    # Public build provenance. Railway's RAILWAY_GIT_COMMIT_SHA is also
    # recognized by app.core.build_metadata when this explicit value is empty.
    BUILD_COMMIT_SHA: str = ""
    ENVIRONMENT: str = "local"
    DEBUG: bool = False
    OPERATION_INSIGHTS_EVENTS_ENABLED: bool = False
    OPERATION_INSIGHTS_REPORTING_ENABLED: bool = False
    OPERATION_INSIGHTS_ALLOWED_CLIENT_VERSIONS: str = ""

    # --- Server ---
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    CORS_ORIGINS: str = "*"

    # --- Public URL ---
    # Used for agent manifests and documentation links
    # Set to the deployment's absolute public origin. Keep empty for local
    # instances so receipts and manifests never claim the hosted issuer.
    PUBLIC_URL: str = ""

    # --- Public operator identity ---
    # OpenAPI contact metadata is omitted until real, monitored values are set.
    # Never ship placeholder names or addresses on a public deployment.
    PUBLIC_CONTACT_NAME: str = ""
    PUBLIC_CONTACT_EMAIL: str = ""
    PUBLIC_CONTACT_URL: str = ""

    # --- Durable Runtime State ---
    # Backends: auto, postgres, redis, sqlite, memory
    STATE_BACKEND: str = "auto"
    STATE_NAMESPACE: str = "agent_middleware"
    DATABASE_URL: str = ""
    REDIS_URL: str = ""
    SQLITE_URL: str = ""
    # Bound every Redis round trip for the durable-state backend. Without
    # these, a hung Redis can freeze requests that touch durable state and
    # stall readiness. The connect timeout covers TCP/TLS handshake; the
    # socket timeout covers each subsequent command. Same shape as the
    # rate limiter's own REDIS_SOCKET_* constants
    # (app/core/rate_limiter.py), which stay as the limiter's local knob.
    REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS: float = 2.0
    REDIS_SOCKET_TIMEOUT_SECONDS: float = 5.0

    # --- Database Pool Settings ---
    # Used for SQLModel/SQLAlchemy async sessions
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    # SQL statement echo (SQLAlchemy ``echo=True`` logs statements WITH bound
    # values, which can carry wallet ids, permit payloads, and other caller
    # content). Off by default and never enabled by DEBUG alone: an operator
    # turns it on explicitly for local query debugging.
    SQL_ECHO: bool = False
    # PostgreSQL row-level security for wallet-scoped tables (migration
    # 048_tenant_rls). "off" (default): the migration leaves RLS disabled and
    # nothing changes for any client. "enforce": migrating in this mode
    # enables and forces RLS, and each transaction sets
    # app.current_wallet_id from the authenticated wallet with SET LOCAL
    # semantics, and only explicit admin scopes bypass. Enforce requires a
    # NOSUPERUSER NOBYPASSRLS runtime role or boot is refused. See
    # docs/tenant-rls.md. No effect on SQLite.
    TENANT_RLS_MODE: str = "off"

    # --- Authentication ---
    API_KEY_HEADER: str = "X-API-Key"
    # Comma-separated list of valid API keys (use a secrets manager in production)
    VALID_API_KEYS: str = ""
    # Comma-separated static development/training keys for local testing.
    # Deliberately exempt from the rotation runbook (docs/api-key-rotation.md)
    # so recorded trainings, notebooks, and local fixtures keep working.
    # Honored only in local-compatible environments; production-like
    # environments refuse to boot when this is set (see
    # app.core.trust_mode.validate_trust_mode_guardrails). Entries must carry
    # the amw_dev_ prefix — a rotated amw_live_ key pasted here never
    # authenticates. See docs/static-dev-api-keys.md.
    STATIC_DEV_API_KEYS: str = ""
    # Self-serve dev key provisioning (POST /v1/dev-keys/self-provision):
    # lets an agent against a local instance mint its own wallet-scoped key
    # with no pre-shared secret. Default off (route answers 404). Local-only:
    # production-like environments refuse to boot when this is true, and the
    # handler independently fails closed there. See docs/static-dev-api-keys.md.
    ENABLE_DEV_KEY_SELF_PROVISION: bool = False
    # Unauthenticated local admin (opt-in DEBUG open mode): when true, and
    # only when no keys of any class are configured, DEBUG is on, and the
    # environment is local-compatible, any caller authenticates as a
    # bootstrap admin. Default off, so DEBUG alone never mints admins.
    # Production-like environments refuse to boot with this true, and the
    # auth path independently fails closed there. See app/core/auth.py.
    ALLOW_UNAUTHENTICATED_DEV_ADMIN: bool = False

    # --- Self-serve demo tenant (POST /v1/demo/keys) ---
    # Lets an anonymous visitor mint a demo key (tenant="demo" wallets +
    # wallet-scoped key) with no pre-shared secret. Default off: the issuance
    # route answers 404 and every existing demo-tenant credential is refused
    # at authentication. Unlike dev keys this IS allowed in production-like
    # environments, but then REDIS_URL is required at boot so issuance
    # limits are shared across replicas. See docs/demo-tenant.md.
    #
    # Demo keys hold FULL permissions inside the demo tenant: by default they
    # are minted with no tool allowlist, no permit caps, no key expiry, no
    # use cap, and no wallet daily limit. Each limit below is Optional — None
    # (the default) means that limit is off; setting it turns that one limit
    # back on with no code change. Tenant containment (same-tenant permits,
    # same-tenant money movement, the demo route denylist) always applies.
    ENABLE_DEMO_TENANT: bool = False
    # Comma-separated tools a demo key may use. Default empty = all tools
    # (unrestricted, like a normal wallet-scoped key). When set, it is
    # applied both as the minted keys' allowlist and as the demo permit tool
    # cap.
    DEMO_ALLOWED_TOOLS: str = ""
    DEMO_KEY_TTL_DAYS: int | None = None
    DEMO_KEY_MAX_USES: int | None = None
    # Synthetic, out-of-thin-air demo-tenant credit granted to each fresh
    # demo sponsor/agent wallet pair. This funds demo calls; it is NOT a cap
    # on real money (demo wallets never touch real funds). Bounded by the
    # dev-keys ceiling.
    DEMO_WALLET_CREDITS: Decimal = Decimal("1000")
    DEMO_WALLET_DAILY_LIMIT: Decimal | None = None
    DEMO_MAX_PERMIT_CREDITS: Decimal | None = None
    DEMO_MAX_PERMIT_TTL_MINUTES: int | None = None
    DEMO_ISSUE_PER_IP_PER_DAY: int = 3
    DEMO_ISSUE_GLOBAL_PER_HOUR: int = 30
    DEMO_ISSUE_GLOBAL_PER_DAY: int = 200
    DEMO_MAX_LIVE_KEYS: int = 500
    DEMO_ALERT_ISSUES_PER_HOUR: int = 20
    # Comma-separated origins allowed to mint demo keys from a browser.
    # The default keeps the thisisatest.tech marketing hosts and adds the
    # agentmiddleware.dev hosts. Callers with no Origin (CLI/SDK/curl) and
    # same-host pages may also mint. Any other browser origin is refused.
    DEMO_ALLOWED_ORIGINS: str = (
        "https://www.thisisatest.tech,"
        "https://thisisatest.tech,"
        "https://www.agentmiddleware.dev,"
        "https://agentmiddleware.dev"
    )

    @field_validator(
        "DEMO_KEY_TTL_DAYS",
        "DEMO_KEY_MAX_USES",
        "DEMO_MAX_PERMIT_TTL_MINUTES",
        "DEMO_ISSUE_PER_IP_PER_DAY",
        "DEMO_ISSUE_GLOBAL_PER_HOUR",
        "DEMO_ISSUE_GLOBAL_PER_DAY",
        "DEMO_MAX_LIVE_KEYS",
        "DEMO_ALERT_ISSUES_PER_HOUR",
    )
    @classmethod
    def _validate_demo_ints(cls, value: int | None, info) -> int | None:
        """Keep demo budgets positive and bounded.

        The issuance guards (per-IP, global, live-key cap, alert threshold)
        always apply, so a zero would disable the control and an absurd
        value would neuter it. The authority limits are Optional: None
        means that limit is off.
        """
        if value is None:
            if info.field_name in (
                "DEMO_KEY_TTL_DAYS",
                "DEMO_KEY_MAX_USES",
                "DEMO_MAX_PERMIT_TTL_MINUTES",
            ):
                return None
            raise ValueError(f"{info.field_name} is required")
        bounds = {
            "DEMO_KEY_TTL_DAYS": (1, 30),
            "DEMO_KEY_MAX_USES": (1, 10_000),
            "DEMO_MAX_PERMIT_TTL_MINUTES": (1, 1_440),
            "DEMO_ISSUE_PER_IP_PER_DAY": (1, 1_000),
            "DEMO_ISSUE_GLOBAL_PER_HOUR": (1, 100_000),
            "DEMO_ISSUE_GLOBAL_PER_DAY": (1, 1_000_000),
            "DEMO_MAX_LIVE_KEYS": (1, 100_000),
            "DEMO_ALERT_ISSUES_PER_HOUR": (1, 100_000),
        }
        low, high = bounds[info.field_name]
        if not low <= value <= high:
            raise ValueError(f"{info.field_name} must be between {low} and {high}")
        return value

    @field_validator(
        "DEMO_WALLET_CREDITS", "DEMO_MAX_PERMIT_CREDITS", "DEMO_WALLET_DAILY_LIMIT"
    )
    @classmethod
    def _validate_demo_credits(cls, value: Decimal | None, info) -> Decimal | None:
        """Demo credits must be positive, finite, and bounded."""
        if value is None:
            if info.field_name in (
                "DEMO_MAX_PERMIT_CREDITS",
                "DEMO_WALLET_DAILY_LIMIT",
            ):
                return None
            raise ValueError(f"{info.field_name} is required")
        if not value.is_finite() or value <= 0 or value > Decimal("100000"):
            raise ValueError(
                f"{info.field_name} must be a positive amount up to 100000"
            )
        return value

    @property
    def demo_allowed_tools_list(self) -> list[str]:
        """Parsed DEMO_ALLOWED_TOOLS (comma-separated env string).

        Empty = no tool cap: demo keys are minted unrestricted, like a
        normal wallet-scoped key.
        """
        return [t.strip() for t in self.DEMO_ALLOWED_TOOLS.split(",") if t.strip()]

    # --- API key hash pepper ---
    # Optional server-side secret mixed into stored API key digests with
    # HMAC-SHA256. Empty (the default) keeps the legacy plain SHA-256
    # behavior. When set, newly issued keys are stored peppered while keys
    # stored before the pepper was set keep verifying, so no rotation of
    # existing keys is needed. Changing or removing the pepper invalidates
    # keys stored under it, so treat it like any other credential.
    API_KEY_PEPPER: SecretStr = SecretStr("")

    # --- Enterprise IGA bridge (OIDC -> PolicyBundle) ---
    # JSON object mapping a trusted enterprise OIDC issuer URL to its pinned
    # verification material, e.g.
    #   {"https://example.okta.com/oauth2/default": {
    #      "audience": "api://agent-middleware",
    #      "algorithms": ["RS256"],
    #      "provider": "okta",            # optional; inferred from the host
    #      "jwks": {"keys": [...]}}}      # or "public_key_pem": "-----BEGIN..."
    # Keys are pinned here on purpose: there is NO network JWKS fetch, so a
    # compromised IdP hostname cannot rotate keys under us — rotation is an
    # explicit config change. Parsed lazily and fail-closed by
    # app.core.oidc_iga (malformed JSON raises at use time, never at import).
    # Empty string (the default) disables the IGA layer entirely: no bearer
    # token is ever treated as an enterprise token and every existing auth
    # path is untouched.
    IGA_TRUSTED_ISSUERS: str = ""
    # JSON object mapping an enterprise group/role name to a PolicyBundle
    # grant with optional runtime caps, e.g.
    #   {"payments-ops": {"policy_id": "polb-...", "max_uses": 100,
    #     "velocity_window_seconds": 60, "velocity_max_calls": 10}}
    # Caps are nullable (null = uncapped) and enforced by in-process,
    # per-instance counters in app.core.oidc_iga — PolicyBundle rows carry no
    # such columns by design. Empty string (the default) grants nothing:
    # every enterprise principal is blocked with iga_no_matching_role.
    IGA_GROUP_POLICY_MAP: str = ""

    # --- Proof surfaces ---
    # When false, only CORE_TRUST_ROUTERS (+ MCP) are mounted. Production-like
    # environments must set this false — see validate_trust_mode_guardrails.
    ENABLE_PROOF_SURFACES: bool = False

    # --- Dogfood tool (opt-in executable partner.notes.write) ---
    # When true, registers a safe local notes-write MCP tool so live
    # /mcp/tools.json is non-empty for permit→invoke→receipt dogfood.
    # Default false: no stub pollution. Independent of ENABLE_PROOF_SURFACES.
    ENABLE_DOGFOOD_TOOL: bool = False

    # --- Second dogfood tool (opt-in read-only partner.notes.count) ---
    # When true, registers a second harmless read-only tool for CI to test
    # out-of-scope denial (permit allows first tool, denies second).
    # Default false: only enable in test/CI environments.
    ENABLE_DOGFOOD_SECOND_TOOL: bool = False

    # --- Governed upstream MCP partner tool ---
    # One explicitly configured Streamable HTTP server/tool for the
    # design-partner pilot. The adapter fails closed at startup when enabled
    # with incomplete or unsafe configuration.
    MCP_UPSTREAM_ENABLED: bool = False
    MCP_UPSTREAM_URL: str = ""
    MCP_UPSTREAM_TOOL_NAME: str = ""
    MCP_UPSTREAM_PUBLIC_TOOL_ID: str = ""
    # Additional tools exposed by the SAME upstream MCP server, as a JSON
    # array of {"tool_name": ..., "public_tool_id": ...} objects. Empty (the
    # default) keeps the historical single-tool behavior exactly: only
    # MCP_UPSTREAM_TOOL_NAME / MCP_UPSTREAM_PUBLIC_TOOL_ID are registered.
    # Every listed tool is governed independently (own public tool id, own
    # permit scope, own dispatch attempts) but shares the upstream URL,
    # bearer token, timeouts, and MCP_UPSTREAM_CREDITS_PER_CALL.
    MCP_UPSTREAM_TOOLS: str = ""
    MCP_UPSTREAM_BEARER_TOKEN: SecretStr = SecretStr("")
    MCP_UPSTREAM_CREDITS_PER_CALL: Decimal = Decimal("0")
    MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS: float = 5.0
    MCP_UPSTREAM_CALL_TIMEOUT_SECONDS: float = 30.0
    MCP_UPSTREAM_MAX_RESPONSE_BYTES: int = 1_048_576
    # CallToolResult `_meta` key the upstream may use to report its own
    # request/operation id. When present and well-formed it is signed onto
    # the receipt (constraints_evaluated.upstream_dispatch); never hashed
    # into the response, so response_hash semantics are unchanged.
    MCP_UPSTREAM_PROVIDER_REQUEST_ID_META_KEY: str = (
        "io.agentmiddleware/provider_request_id"
    )
    # Optional upstream status endpoint for delivery_uncertain reconciliation.
    # Empty (the default) means the tool has no status endpoint, so its
    # parked calls stay in manual review. Must share MCP_UPSTREAM_URL's
    # origin: the probe sends MCP_UPSTREAM_BEARER_TOKEN, and that credential
    # never leaves the origin it was configured for. The one endpoint serves
    # every tool configured on this server: the reconcile worker builds one
    # probe per tool binding (the primary tool plus any MCP_UPSTREAM_TOOLS
    # entries) against it.
    MCP_UPSTREAM_STATUS_URL: str = ""
    MCP_UPSTREAM_STATUS_TIMEOUT_SECONDS: float = 10.0
    # --- Qualified action binding for the configured upstream ---
    # Operator-supplied qualifiers for payload-bound (action) permits on the
    # configured upstream tools: the separately reviewed binding that
    # docs/schema-042-rollout.md requires before action issuance unfreezes.
    # All three must be set to qualify a binding. Registration then derives
    # an ``ActionToolBinding`` per configured tool from the discovered tool
    # (origin, upstream name, input schema) plus these qualifiers, computing
    # the binding hash server-side, and the action-permits issuance router
    # is mounted. Any of them empty (the default) leaves action issuance
    # frozen exactly as before: no binding is registered, the route is not
    # mounted, and plain permits behave byte-for-byte as they do today.
    MCP_UPSTREAM_ACTION_DEPLOYMENT_AUTHORITY: str = ""
    MCP_UPSTREAM_ACTION_SCHEMA_ID: str = ""
    MCP_UPSTREAM_ACTION_SCHEMA_VERSION: str = ""

    @property
    def upstream_action_qualifiers(self) -> tuple[str, str, str] | None:
        """The qualified action binding's operator-supplied identity, or None.

        Returns (deployment_authority, schema_id, schema_version) only when
        ``MCP_UPSTREAM_ACTION_DEPLOYMENT_AUTHORITY``,
        ``MCP_UPSTREAM_ACTION_SCHEMA_ID``, and
        ``MCP_UPSTREAM_ACTION_SCHEMA_VERSION`` are all non-empty; a partially
        configured binding is no binding (fail closed, issuance stays frozen).
        """
        qualifiers = (
            self.MCP_UPSTREAM_ACTION_DEPLOYMENT_AUTHORITY,
            self.MCP_UPSTREAM_ACTION_SCHEMA_ID,
            self.MCP_UPSTREAM_ACTION_SCHEMA_VERSION,
        )
        if any(not value for value in qualifiers):
            return None
        return qualifiers

    # Optional delivery_uncertain reconcile worker (off by default). It leases
    # parked calls, probes the upstream status endpoint outside any database
    # transaction, and records a resolution. It never redispatches. Ageing
    # past the alert threshold only emits an operator alert.
    # See docs/delivery-uncertain-reconcile-worker.md.
    UPSTREAM_RECONCILE_WORKER_ENABLED: bool = False
    UPSTREAM_RECONCILE_BACKOFF_SECONDS: str = "30,120,600,3600"
    UPSTREAM_RECONCILE_ALERT_AGE_SECONDS: int = 3600
    UPSTREAM_RECONCILE_BATCH_LIMIT: int = 50
    UPSTREAM_RECONCILE_LEASE_SECONDS: int = 300
    # Quiescence: a not-executed answer is acted on only once
    # now > dispatch time + upstream timeout allowance + clock skew allowance.
    # 0 uses the fixed rolling-deployment dispatch lifetime (11,430 s); any
    # explicit value is floored at this deployment's own connect + 3 x call
    # timeout so a misconfiguration cannot undercut a live call.
    UPSTREAM_RECONCILE_UPSTREAM_TIMEOUT_SECONDS: int = 0
    UPSTREAM_RECONCILE_CLOCK_SKEW_SECONDS: int = 300
    # Separate, explicit operator policy (off by default): refund the debit
    # and release the permit reservation when the provider explicitly
    # attests not-executed after quiescence. Off, such calls are recorded as
    # refund candidates and the debit stands. A 404 or any non-attesting
    # answer never refunds.
    UPSTREAM_RECONCILE_REFUND_ON_ATTESTED_NOT_EXECUTED: bool = False

    # Per-process cap on in-flight calls to one upstream MCP server.
    # 0 (the default) is unlimited: the dispatch path is unchanged.
    # The semaphore is local to this process, keyed by upstream origin.
    # See docs/upstream-concurrency-and-breaker.md.
    UPSTREAM_MAX_CONCURRENCY_PER_UPSTREAM: int = 0
    # Per-process circuit breaker for that same upstream key. Off by
    # default. Transport failures and timeouts before the dispatch
    # checkpoint, and delivery_uncertain outcomes after it, count as
    # failures. Counting a delivery_uncertain outcome never changes that
    # call's result, debit, or receipt.
    UPSTREAM_CIRCUIT_BREAKER_ENABLED: bool = False
    UPSTREAM_CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = 5
    UPSTREAM_CIRCUIT_BREAKER_RECOVERY_SECONDS: float = 30.0

    # Stuck-work sweep inside periodic_cleanup. Independent of
    # UPSTREAM_RECONCILE_WORKER_ENABLED. Logs aged delivery_uncertain rows,
    # aged idempotency records that still need review, and reconcile leases
    # past the grace window. It does not null lease columns: claim already
    # treats an expired lease as free. It never changes delivery_uncertain
    # state, money, or budget. See docs/stuck-work-sweep.md.
    STUCK_WORK_SWEEP_ENABLED: bool = True
    STUCK_WORK_UNCERTAIN_ALERT_AGE_SECONDS: int = 3600
    STUCK_WORK_LEASE_GRACE_SECONDS: int = 300
    # Gates the expired-lease alert only. Does not clear lease columns.
    STUCK_WORK_LEASE_REAPER_ENABLED: bool = True

    @field_validator("STUCK_WORK_UNCERTAIN_ALERT_AGE_SECONDS")
    @classmethod
    def _validate_stuck_work_age(cls, value: int) -> int:
        if not 1 <= value <= 30 * 86400:
            raise ValueError(
                "STUCK_WORK_UNCERTAIN_ALERT_AGE_SECONDS must be between 1 and 2592000"
            )
        return value

    @field_validator("STUCK_WORK_LEASE_GRACE_SECONDS")
    @classmethod
    def _validate_stuck_work_grace(cls, value: int) -> int:
        if not 0 <= value <= 86400:
            raise ValueError(
                "STUCK_WORK_LEASE_GRACE_SECONDS must be between 0 and 86400"
            )
        return value

    # Cross-key duplicate detection for upstream tools. Modes:
    # - "off": disabled (new-key retries with identical request hashes are allowed)
    # - "log": detect and log duplicates but allow them (observe mode, default)
    # - "enforce": refuse duplicate requests with duplicate_request_new_key
    MCP_UPSTREAM_DUPLICATE_GUARD: DuplicateGuardMode = DuplicateGuardMode.LOG
    # Probabilistic advisory check; enabling it sends redacted state to TypeSafe.
    JEV_RISK_GUARD: DuplicateGuardMode = DuplicateGuardMode.OFF
    JEV_RISK_GUARD_MODEL: str = "jev-1.13.0"
    JEV_RISK_GUARD_TIMEOUT_SECONDS: float = 1.5
    JEV_RISK_GUARD_TIERS: str = "medium,high"
    TYPESAFE_API_KEY: SecretStr = SecretStr("")
    TYPESAFE_BASE_URL: str = "https://api.typesafe.ai"
    # Default repeat detection window in seconds. Duplicates outside this window
    # are not detected.
    MCP_UPSTREAM_DUPLICATE_WINDOW_SECONDS: int = 86400  # 24 hours
    # Retry-loop alerting (observe-only, off by default). Logs
    # `retry_loop_first_repeat` on the FIRST new-key repeat of the same call
    # (same wallet + endpoint + request hash) inside the window. Covers every
    # governed call, local and upstream; never blocks. Distinct from the
    # duplicate guard above, which is upstream-only and logs every repeat.
    # See docs/retry-loop-alerting-and-caps.md.
    RETRY_LOOP_ALERT_ENABLED: bool = False
    RETRY_LOOP_ALERT_WINDOW_SECONDS: int = 600
    # Enable only after all workers can verify and enforce repeat-window permits.
    # Disabling issuance never disables validation of already-issued permits.
    ENABLE_PERMIT_REPEAT_WINDOW_ISSUANCE: bool = False

    # Wallet-scoped re-plan guard (app/services/replan_guard.py). Closes the
    # new-key / new-permit bypass the per-permit duplicate guard above cannot
    # see: dedup is keyed on (wallet, tool, canonical argument hash) across
    # ALL permits, including the permit POST /mcp auto-mints per call, plus a
    # wallet velocity cap across all permits. Modes:
    # - "off": not evaluated
    # - "log_only": evaluated and logged, never blocks (default)
    # - "enforce": refuse with wallet_duplicate_request / wallet_velocity_exceeded
    # See docs/replan-guard.md.
    WALLET_REPLAN_GUARD: ReplanGuardMode = ReplanGuardMode.LOG_ONLY
    WALLET_DEDUP_WINDOW_SECONDS: int = 86400
    WALLET_VELOCITY_WINDOW_SECONDS: int = 3600
    # Credits per velocity window across all of a wallet's permits; 0 = no cap.
    WALLET_VELOCITY_MAX_CREDITS: Decimal = Decimal("10000")
    # Governed calls per velocity window across all permits; 0 = no cap.
    WALLET_VELOCITY_MAX_CALLS: int = 600
    # Comma-separated argument field names whose string values are case-folded
    # before hashing (e.g. "email,domain"). Nothing else is ever case-folded.
    REPLAN_CASEFOLD_FIELDS: str = ""

    # Optional OpenTelemetry traces for the governed MCP path. Off by default.
    # When false, or when the otel extra is not installed, tracing is a no-op
    # and no exporter is configured. See docs/opentelemetry-tracing.md.
    OTEL_TRACING_ENABLED: bool = False
    # Standard OTLP HTTP base URL (port 4318). Empty leaves the exporter's
    # own OTEL_EXPORTER_OTLP_ENDPOINT / OTEL_EXPORTER_OTLP_TRACES_ENDPOINT
    # resolution in place, which is the same variable when set in the
    # environment. Never copied onto spans.
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
    OTEL_SERVICE_NAME: str = "agent-middleware-api"

    @field_validator("UPSTREAM_MAX_CONCURRENCY_PER_UPSTREAM")
    @classmethod
    def _validate_upstream_concurrency(cls, value: int) -> int:
        if not 0 <= value <= 10_000:
            raise ValueError(
                "UPSTREAM_MAX_CONCURRENCY_PER_UPSTREAM must be between 0 and 10000"
            )
        return value

    @field_validator("UPSTREAM_CIRCUIT_BREAKER_FAILURE_THRESHOLD")
    @classmethod
    def _validate_upstream_breaker_threshold(cls, value: int) -> int:
        if not 1 <= value <= 10_000:
            raise ValueError(
                "UPSTREAM_CIRCUIT_BREAKER_FAILURE_THRESHOLD must be between 1 and 10000"
            )
        return value

    @field_validator("UPSTREAM_CIRCUIT_BREAKER_RECOVERY_SECONDS")
    @classmethod
    def _validate_upstream_breaker_recovery(cls, value: float) -> float:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0 < value <= 86_400
        ):
            raise ValueError(
                "UPSTREAM_CIRCUIT_BREAKER_RECOVERY_SECONDS must be a finite "
                "number of seconds greater than 0 and at most 86400"
            )
        return float(value)

    @field_validator("WALLET_DEDUP_WINDOW_SECONDS", "WALLET_VELOCITY_WINDOW_SECONDS")
    @classmethod
    def _validate_replan_windows(cls, value: int, info) -> int:
        if not 1 <= value <= 30 * 86400:
            raise ValueError(f"{info.field_name} must be between 1 and 2592000")
        return value

    @field_validator("WALLET_VELOCITY_MAX_CALLS")
    @classmethod
    def _validate_velocity_calls(cls, value: int) -> int:
        if not 0 <= value <= 2**52:
            raise ValueError("WALLET_VELOCITY_MAX_CALLS must be between 0 and 2**52")
        return value

    @field_validator("WALLET_VELOCITY_MAX_CREDITS")
    @classmethod
    def _validate_velocity_credits(cls, value: Decimal) -> Decimal:
        if (
            not value.is_finite()
            or value < 0
            or value > WALLET_VELOCITY_MAX_CREDITS_CEILING
        ):
            raise ValueError(
                "WALLET_VELOCITY_MAX_CREDITS must be a finite amount between 0 "
                f"and {WALLET_VELOCITY_MAX_CREDITS_CEILING}"
            )
        return value

    @field_validator("OTEL_EXPORTER_OTLP_ENDPOINT")
    @classmethod
    def _validate_otlp_endpoint(cls, value: str) -> str:
        endpoint = value.strip()
        if not endpoint:
            return ""
        if any(ord(char) < 32 or ord(char) == 127 for char in endpoint):
            raise ValueError("OTEL_EXPORTER_OTLP_ENDPOINT contains control characters")
        if len(endpoint) > 512:
            raise ValueError("OTEL_EXPORTER_OTLP_ENDPOINT is too long")
        if not endpoint.startswith(("http://", "https://")):
            raise ValueError("OTEL_EXPORTER_OTLP_ENDPOINT must be an http(s) URL")
        return endpoint

    @field_validator("OTEL_SERVICE_NAME")
    @classmethod
    def _validate_otel_service_name(cls, value: str) -> str:
        name = value.strip()
        if not name or len(name) > 128:
            raise ValueError("OTEL_SERVICE_NAME must be 1 to 128 characters")
        if any(ord(char) < 32 or ord(char) == 127 for char in name):
            raise ValueError("OTEL_SERVICE_NAME contains control characters")
        return name

    @property
    def replan_casefold_fields(self) -> frozenset[str]:
        """Parsed REPLAN_CASEFOLD_FIELDS (exact field names, comma-separated)."""
        return frozenset(
            f.strip() for f in self.REPLAN_CASEFOLD_FIELDS.split(",") if f.strip()
        )

    # --- Inbound request size ---
    # Ceiling on any request body the API will buffer, enforced for every
    # route by `app.middleware.request_body_limit`. Mirrors the 1 MiB bound
    # already placed on upstream MCP *responses* above: the gateway should not
    # accept more from a caller than it is willing to relay from a tool.
    # The opt-in MCP transports keep their own tighter caps (256 KiB public,
    # 64 KiB partner); this is the floor under everything, `/mcp/messages`
    # included. Raise it only for an operator who has a route that needs it.
    MAX_REQUEST_BODY_BYTES: int = 1_048_576

    # --- Phase 9: WebAuthn mock (tests/local only) ---
    # When true and py_webauthn is absent, verification can short-circuit.
    # Production-like environments must keep this false.
    WEBAUTHN_ALLOW_MOCK: bool = False

    # --- Trust Plane ---
    # Strict trust mode is the default and the only supported production
    # posture: every governed MCP invocation must present a signed permit,
    # legacy unpermitted calls are denied with `permit_required`, and a
    # signing private key is required.
    #
    # To run a local demo or a legacy integration without permits, set both
    # `TRUST_MODE_ENABLED=false` and `ALLOW_LEGACY_UNPERMITTED_MCP=true`
    # explicitly in the environment. The startup banner in
    # `app.core.trust_mode.warn_if_trust_mode_permissive` makes it loud when
    # this opt-out is in effect, and the
    # `app.core.trust_mode.validate_trust_mode_guardrails` check refuses to
    # boot a production-like environment under any permissive combination.
    TRUST_MODE_ENABLED: bool = True
    ALLOW_LEGACY_UNPERMITTED_MCP: bool = False
    TRUST_SIGNING_KEY_ID: str = "local-dev-ed25519"
    TRUST_SIGNING_PRIVATE_KEY_B64: str = ""
    # Signing backend. "env" (default) signs with TRUST_SIGNING_PRIVATE_KEY_B64.
    # "aws_kms" signs with an AWS KMS ECC_NIST_EDWARDS25519 key
    # (SigningAlgorithm ED25519_SHA_512, MessageType RAW): pure Ed25519 over
    # the same canonical bytes, so existing verifiers are unchanged. Requires
    # boto3 (not in requirements.txt; install it in the image that opts in)
    # and standard AWS credentials. The private key never leaves KMS.
    TRUST_SIGNING_BACKEND: str = "env"
    TRUST_SIGNING_KMS_KEY_ID: str = ""
    TRUST_SIGNING_KMS_REGION: str = ""

    # --- Standard MCP endpoint (POST /mcp) ---
    # Spec-compliant stateless Streamable HTTP surface for standard MCP
    # clients. tools/call mints a bounded single-tool permit from the
    # caller's wallet before entering the governed invoke path, so the
    # permit -> meter -> receipt -> audit loop is unchanged. Off by default:
    # do not advertise (or registry-publish) a transport that is not
    # deliberately enabled.
    ENABLE_STANDARD_MCP_ENDPOINT: bool = False
    STANDARD_MCP_PERMIT_TTL_SECONDS: int = 120

    # --- Public MCP endpoint (POST /mcp/public) ---
    # Unauthenticated, read-only Streamable HTTP surface for MCP clients
    # that cannot hold an API key (public plugin runtimes such as ChatGPT
    # apps). Serves only verification and discovery tools; nothing behind
    # it can create signing authority, mint permits, debit wallets, change
    # governed tool registration, or reach the governed invoke path. Off by
    # default. Production-like environments refuse to boot with this true
    # (and the handler 404s there even if the flag is set): a stranger must
    # not list governed tools. Receipt verification stays on
    # /.well-known/trust-keys.json.
    ENABLE_PUBLIC_MCP_ENDPOINT: bool = False

    # --- Stripe Payment Processing ---
    # Secret keys stay masked in repr/str so settings dumps and logs never
    # carry them. STRIPE_PUBLISHABLE_KEY stays a plain string: it is public
    # by design and is safe to display.
    STRIPE_SECRET_KEY: SecretStr = SecretStr("")
    STRIPE_WEBHOOK_SECRET: SecretStr = SecretStr("")
    STRIPE_PUBLISHABLE_KEY: str = ""

    # --- KYC Verification ---
    # Require KYC verification before allowing fiat top-ups (default: false for dev)
    KYC_REQUIRED_FOR_TOPUP: bool = False

    # --- Money-movement idempotency ---
    # When true, the money-moving endpoints (charge, transfer, fiat top-up
    # prepare) refuse requests without an Idempotency-Key header instead of
    # executing them unprotected. A retried request without a key cannot be
    # told apart from a new one, so it would bill twice.
    # Default false (opt-in): deployed clients that predate key support
    # (b2a_sdk <= 0.5.0 charge without a caller key, prepare_top_up with no
    # key at all, raw HTTP integrations) keep working. A request that does
    # send a key is always deduplicated. Turn this on per environment only
    # after every client sends Idempotency-Key on charge, transfer and
    # top-up prepare.
    REQUIRE_IDEMPOTENCY_KEY: bool = False

    # --- Credit Exchange Rate ---
    # Credits minted per $1.00 USD settled (1000 credits = $1.00, 1 credit =
    # $0.001). This is the single source of truth: Stripe settlement mints
    # credits at this rate and /v1/billing/pricing advertises it. Do not
    # re-declare it as a module constant — a second copy silently lets the
    # advertised rate drift from the rate real money converts at.
    EXCHANGE_RATE: Decimal = Decimal("1000.0")

    @field_validator("TENANT_RLS_MODE")
    @classmethod
    def _validate_tenant_rls_mode(cls, value: str) -> str:
        """Only the two documented modes; a typo must not silently mean off."""
        normalized = (value or "").strip().lower()
        if normalized not in {"off", "enforce"}:
            raise ValueError("TENANT_RLS_MODE must be 'off' or 'enforce'")
        return normalized

    @field_validator("TRUST_SIGNING_BACKEND")
    @classmethod
    def _validate_trust_signing_backend(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        if normalized not in {"env", "aws_kms"}:
            raise ValueError("TRUST_SIGNING_BACKEND must be 'env' or 'aws_kms'")
        return normalized

    @field_validator("EXCHANGE_RATE")
    @classmethod
    def _validate_exchange_rate(cls, value: Decimal) -> Decimal:
        """Refuse a rate that cannot convert settled fiat into credits.

        Credit issuance multiplies settled fiat by this rate, so a zero or
        negative value converts a real payment into no credits (or negative
        ones). Fail at construction rather than at the first settlement.
        NaN and infinities need no check here: pydantic's Decimal parsing
        rejects them before this runs.
        """
        if value <= 0:
            raise ValueError("EXCHANGE_RATE must be a positive decimal")
        return value

    # --- Notification Service ---
    RESEND_API_KEY: str = ""
    SLACK_WEBHOOK_URL: str = ""
    # Sender for Resend email. Empty by default so no placeholder sender ships;
    # set it, to an address the operator controls, together with RESEND_API_KEY.
    ALERT_FROM_EMAIL: str = ""

    # --- Sentinel Human Approval (pauseapi.app) ---
    # Backs the per-permit requires_human_approval gate on governed invokes.
    # Real mode needs both URL and key; used only when
    # SIMULATION_MODE_HUMAN_APPROVAL=false.
    SENTINEL_API_URL: str = ""
    SENTINEL_API_KEY: SecretStr = SecretStr("")
    # Forwarded to Sentinel as timeout_seconds (its magic-link expiry, 1..86400)
    # and enforced locally as the approval's expiry — Sentinel itself never
    # expires a pending approval.
    SENTINEL_APPROVAL_TIMEOUT_SECONDS: int = 300
    # >0: on first invoke, long-poll Sentinel this many seconds for an instant
    # decision before returning human_approval_pending (max 300).
    SENTINEL_WAIT_SECONDS: float = 0.0
    # Comma-separated approver list (email, mailto:, or sms:+E164). Empty defers
    # to the Sentinel tenant's default approvers.
    SENTINEL_APPROVERS: str = ""
    # Sentinel risk_level attached to approval requests: low|medium|high|critical.
    SENTINEL_RISK_LEVEL: str = "high"
    # --- Signed quotes ---
    # How long a signed price quote stays valid. A quote locks the price for
    # exactly one invoke inside this window; long enough for a human hop,
    # short enough to bound exposure to price drift. Clamped to 30..3600.
    QUOTE_TTL_SECONDS: int = 600

    # How long a human has to decide a permit REQUEST (agent asking for
    # authority) before it expires locally. Longer than the invoke gate's
    # window: the agent polls rather than holding an invoke open. Clamped to
    # Sentinel's 1..86400 bound.
    PERMIT_REQUEST_TIMEOUT_SECONDS: int = 3600

    # --- Velocity Monitoring ---
    VELOCITY_HOURLY_LIMIT: Decimal = Decimal("1000.0")
    VELOCITY_DAILY_LIMIT: Decimal = Decimal("10000.0")
    # Reserved: read into VelocityMonitor but used by no check today (there is
    # no standard-deviation detection). Changing it has no effect.
    VELOCITY_ALERT_THRESHOLD: int = 2
    VELOCITY_FREEZE_THRESHOLD: int = 3

    # --- IoT Protocol Bridge ---
    MQTT_BROKER_URL: str = "mqtt://localhost:1883"
    MQTT_DEFAULT_QOS: int = 1
    # Enforce topic-level ACLs to prevent the DJI Romo-style breach pattern
    MQTT_ENFORCE_TOPIC_ACL: bool = True

    # --- Telemetry / Autonomous PM ---
    TELEMETRY_RETENTION_HOURS: int = 168  # 7 days
    AUTO_PR_ENABLED: bool = False
    GIT_REMOTE_URL: str = ""
    GIT_BRANCH_PREFIX: str = "auto-pm/"

    # --- Media Engine ---
    MAX_UPLOAD_SIZE_MB: int = 500
    SUPPORTED_VIDEO_FORMATS: str = "mp4,mov,webm,mkv"
    CAPTION_LANGUAGE: str = "en"

    # --- Rate Limiting ---
    # Authenticated routes use the API key. The unauthenticated public MCP
    # route uses a canonical client IP plus a deployment-wide backstop.
    RATE_LIMIT_PER_MINUTE: int = 120

    # --- LLM / AI Agent Intelligence ---
    # Provider: openai, azure, anthropic, ollama
    LLM_PROVIDER: str = "openai"
    LLM_API_KEY: SecretStr = SecretStr("")
    LLM_MODEL: str = "gpt-4o"
    LLM_BASE_URL: str = "https://api.openai.com/v1"
    LLM_MAX_TOKENS: int = 4096
    LLM_TEMPERATURE: float = 0.7
    # Azure OpenAI specific
    AZURE_OPENAI_ENDPOINT: str = ""
    AZURE_OPENAI_DEPLOYMENT: str = ""
    # Ollama (local) specific
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3"

    # --- Phase 9: WebAuthn / Passkey ---
    # Relying Party configuration for FIDO2/WebAuthn
    WEBAUTHN_RP_ID: str = "localhost"
    WEBAUTHN_RP_NAME: str = "Agent Middleware API"
    WEBAUTHN_TIMEOUT_MS: int = 60000
    WEBAUTHN_CHALLENGE_EXPIRY: int = 300
    WEBAUTHN_VERIFICATION_VALIDITY: int = 300
    WEBAUTHN_ALLOWED_ORIGINS: str = (
        "https://localhost,http://localhost:8000"  # Comma-separated
    )

    # --- Phase 9: Playwright Bridge ---
    PLAYWRIGHT_HEADLESS: bool = True
    PLAYWRIGHT_BROWSER_TYPE: str = "chromium"
    PLAYWRIGHT_TIMEOUT_MS: int = 30000
    PLAYWRIGHT_MAX_SESSIONS: int = 8
    PLAYWRIGHT_SESSION_TTL_SECONDS: int = 900

    # --- Behavioral Sandbox ---
    # Python execution backend: disabled, docker, or unsafe_host. Docker is the
    # only built-in backend intended to provide an actual process boundary.
    BEHAVIORAL_SANDBOX_PYTHON_BACKEND: str = "disabled"
    BEHAVIORAL_SANDBOX_DOCKER_IMAGE: str = "python:3.12-slim"

    # Legacy local-development escape hatch. Host Python execution is not a
    # production sandbox; keep this false unless an external isolation layer
    # such as a container runtime, gVisor, or Firecracker owns the boundary.
    ALLOW_UNSAFE_HOST_PYTHON_SANDBOX: bool = False

    # Local-development escape hatch for the outbound-URL guard
    # (app.core.url_guard): allows agent-supplied navigation/proxy targets to
    # reach loopback/RFC1918/link-local addresses (e.g. a mock server on
    # localhost). Never enable in production — it re-opens SSRF against
    # cloud metadata endpoints and internal services. Non-http(s) schemes
    # stay blocked regardless.
    ALLOW_PRIVATE_NETWORK_TARGETS: bool = False

    # Directory that AWI upload_file actions may read from. Empty (the
    # default) disables file uploads entirely; when set, requested paths are
    # resolved and must stay inside this directory, so an agent can only
    # upload files that were deliberately staged for it — not arbitrary
    # host files like credentials or keys.
    AWI_UPLOAD_DIR: str = ""

    # --- Phase 9: RAG Engine ---
    RAG_VECTOR_STORE_PATH: str = "./data/awi_vectors"
    RAG_EMBEDDING_MODEL: str = "text-embedding-3-small"
    RAG_EMBEDDING_DIMENSION: int = 1536

    # --- Simulation Mode ---
    # Per-service flag. True = use the frozen mock/synthetic implementation.
    # False is reserved for an explicitly approved real adapter and otherwise
    # raises NotImplementedError. Production-like deployments also disable the
    # proof-surface routers. See docs/PROOF_SURFACES.md.
    SIMULATION_MODE_ORACLE: bool = True
    SIMULATION_MODE_RED_TEAM: bool = True
    SIMULATION_MODE_RTAAS: bool = True
    SIMULATION_MODE_MEDIA_ENGINE: bool = True
    SIMULATION_MODE_IOT_BRIDGE: bool = True
    SIMULATION_MODE_TELEMETRY_PM: bool = True
    SIMULATION_MODE_AGENT_COMMS: bool = True
    SIMULATION_MODE_CONTENT_FACTORY: bool = True
    # Frozen proof-surface categories whose only registered tools are preview
    # stubs (app/services/mcp_phase9_tools.py returns a contract-only response
    # and wires no side effects). They sit in pricing.PROOF_SURFACE_CATEGORIES
    # and their routers are in PROOF_SURFACE_ROUTERS, so the runtime has to
    # report them as simulated: without a flag here a require_real_effects
    # wallet policy would let one of those stubs through as a real effect.
    SIMULATION_MODE_PROTOCOL_GEN: bool = True
    SIMULATION_MODE_SANDBOX: bool = True
    # Human-approval gate. Simulated approvals auto-approve (marked simulated)
    # in local/dev only; production-like environments fail closed instead of
    # honoring a simulated approval. False requires SENTINEL_API_URL + KEY.
    SIMULATION_MODE_HUMAN_APPROVAL: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
    )


@lru_cache()
def get_settings() -> Settings:
    return Settings()


def public_api_origin() -> str:
    """Absolute public API origin from PUBLIC_URL (empty when unset).

    Returns empty rather than guessing localhost: a manifest or an exported
    receipt that names the wrong issuer is worse than one that names none.
    """
    return (get_settings().PUBLIC_URL or "").strip().rstrip("/")
