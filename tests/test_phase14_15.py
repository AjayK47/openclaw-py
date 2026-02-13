"""Tests for Phase 14 (Infrastructure) and Phase 15 (Polish & UI).

Covers:
  - TLS certificate management
  - SSRF protection
  - SSH tunnel parsing
  - Tailscale detection
  - Billing tracker
  - Heartbeat system
  - System presence
  - Auto-update version comparison
  - mDNS configuration
  - Web dashboard (route mounting)
  - Session pruning
  - Cron manager
  - Command authorization
  - Legacy config migration
  - Browser accessibility
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ────────────────────────────────────────────────
#  Phase 14 — Infrastructure Tests
# ────────────────────────────────────────────────

# ── TLS ────────────────────────────────────────

from openclaw.infra.tls import (
    TlsConfig,
    TlsRuntime,
    load_tls_runtime,
    generate_self_signed_cert,
    _compute_cert_fingerprint,
)


class TestTls:
    def test_tls_disabled_by_default(self):
        runtime = load_tls_runtime(TlsConfig(enabled=False))
        assert runtime.enabled is False
        assert runtime.cert_path == ""

    def test_tls_runtime_dataclass(self):
        rt = TlsRuntime(enabled=True, cert_path="/tmp/c.crt", key_path="/tmp/c.key")
        assert rt.enabled is True
        assert rt.fingerprint_sha256 == ""

    def test_tls_config_defaults(self):
        cfg = TlsConfig()
        assert cfg.enabled is False
        assert cfg.auto_generate is True

    def test_load_with_no_config(self):
        runtime = load_tls_runtime(None)
        assert runtime.enabled is False

    def test_load_with_existing_cert(self):
        with tempfile.NamedTemporaryFile(suffix=".crt", delete=False) as cf:
            cf.write(b"FAKE CERT DATA")
            cert_path = cf.name
        with tempfile.NamedTemporaryFile(suffix=".key", delete=False) as kf:
            kf.write(b"FAKE KEY DATA")
            key_path = kf.name
        try:
            cfg = TlsConfig(enabled=True, cert_path=cert_path, key_path=key_path)
            runtime = load_tls_runtime(cfg)
            assert runtime.enabled is True
            assert runtime.cert_path == cert_path
            assert runtime.auto_generated is False
            assert len(runtime.fingerprint_sha256) > 0
        finally:
            os.unlink(cert_path)
            os.unlink(key_path)


# ── SSRF ───────────────────────────────────────

from openclaw.infra.ssrf import (
    SsrfBlockedError,
    SsrfPolicy,
    is_private_ip,
    validate_url,
)


class TestSsrf:
    def test_block_private_ipv4(self):
        assert is_private_ip("127.0.0.1") is True
        assert is_private_ip("10.0.0.1") is True
        assert is_private_ip("192.168.1.1") is True
        assert is_private_ip("172.16.0.1") is True

    def test_allow_public_ip(self):
        assert is_private_ip("8.8.8.8") is False
        assert is_private_ip("1.1.1.1") is False

    def test_block_private_ipv6(self):
        assert is_private_ip("::1") is True
        assert is_private_ip("fe80::1") is True
        assert is_private_ip("fc00::1") is True

    def test_block_localhost_hostname(self):
        with pytest.raises(SsrfBlockedError, match="Blocked hostname"):
            validate_url("http://localhost:8080/path")

    def test_block_metadata_ip(self):
        with pytest.raises(SsrfBlockedError, match="Blocked hostname"):
            validate_url("http://169.254.169.254/latest/meta-data/")

    def test_block_bad_scheme(self):
        with pytest.raises(SsrfBlockedError, match="Blocked scheme"):
            validate_url("file:///etc/passwd")

    def test_allow_public_url(self):
        result = validate_url("https://api.example.com/data")
        assert result == "https://api.example.com/data"

    def test_allowed_hostname_bypass(self):
        policy = SsrfPolicy(allowed_hostnames=["localhost"])
        result = validate_url("http://localhost:3000", policy)
        assert "localhost" in result

    def test_policy_defaults(self):
        p = SsrfPolicy()
        assert p.allow_private_network is False
        assert p.max_redirects == 3


# ── SSH Tunnel ─────────────────────────────────

from openclaw.infra.ssh_tunnel import (
    SshTarget,
    SshTunnel,
    parse_ssh_target,
    allocate_ephemeral_port,
)


class TestSshTunnel:
    def test_parse_basic(self):
        t = parse_ssh_target("example.com")
        assert t.host == "example.com"
        assert t.port == 22
        assert t.user == ""

    def test_parse_user_host(self):
        t = parse_ssh_target("user@example.com")
        assert t.user == "user"
        assert t.host == "example.com"

    def test_parse_user_host_port(self):
        t = parse_ssh_target("deploy@server.io:2222")
        assert t.user == "deploy"
        assert t.host == "server.io"
        assert t.port == 2222

    def test_reject_dash_host(self):
        with pytest.raises(ValueError, match="starts with -"):
            parse_ssh_target("-malicious")

    def test_reject_empty(self):
        with pytest.raises(ValueError, match="Empty"):
            parse_ssh_target("")

    def test_reject_dash_user(self):
        with pytest.raises(ValueError, match="Invalid SSH user"):
            parse_ssh_target("-root@host")

    def test_ephemeral_port(self):
        port = allocate_ephemeral_port()
        assert 1024 <= port <= 65535

    def test_tunnel_dataclass(self):
        t = SshTunnel(
            target=SshTarget(host="h", port=22),
            local_port=8080,
            remote_port=443,
        )
        assert t.is_running is False


# ── Tailscale ──────────────────────────────────

from openclaw.infra.tailscale import (
    TailscaleStatus,
    is_tailscale_ip,
    get_tailnet_hostname,
)


class TestTailscale:
    def test_tailscale_ip_detection(self):
        assert is_tailscale_ip("100.64.0.1") is True
        assert is_tailscale_ip("100.127.255.254") is True
        assert is_tailscale_ip("8.8.8.8") is False
        assert is_tailscale_ip("192.168.1.1") is False

    def test_tailscale_ipv6(self):
        assert is_tailscale_ip("fd7a:115c:a1e0::1") is True
        assert is_tailscale_ip("2001:db8::1") is False

    def test_status_defaults(self):
        s = TailscaleStatus()
        assert s.installed is False
        assert s.running is False
        assert s.binary_path == ""


# ── Billing Tracker ────────────────────────────

from openclaw.infra.billing import (
    BillingTracker,
    UsageRecord,
    AggregateStats,
    estimate_cost,
    get_billing_tracker,
    reset_billing_tracker,
)


class TestBilling:
    def setup_method(self):
        reset_billing_tracker()

    def test_record_usage(self):
        tracker = BillingTracker()
        rec = tracker.record(
            session_key="s1",
            provider="openai",
            model="gpt-4o",
            input_tokens=1000,
            output_tokens=500,
        )
        assert rec.total_tokens == 1500
        assert rec.cost_usd > 0

    def test_aggregate_by_provider(self):
        tracker = BillingTracker()
        tracker.record(provider="openai", model="gpt-4o", input_tokens=1000, output_tokens=500)
        tracker.record(provider="openai", model="gpt-4o", input_tokens=2000, output_tokens=1000)
        stats = tracker.get_provider_stats("openai")
        assert stats.total_calls == 2
        assert stats.total_input_tokens == 3000

    def test_aggregate_by_model(self):
        tracker = BillingTracker()
        tracker.record(model="gpt-4o", input_tokens=100, output_tokens=50)
        tracker.record(model="claude-3-sonnet", input_tokens=200, output_tokens=100)
        assert tracker.get_model_stats("gpt-4o").total_calls == 1
        assert tracker.get_model_stats("claude-3-sonnet").total_calls == 1

    def test_summary(self):
        tracker = BillingTracker()
        tracker.record(provider="openai", model="gpt-4o-mini", input_tokens=500, output_tokens=200)
        s = tracker.summary()
        assert s["total_calls"] == 1
        assert "by_provider" in s
        assert "openai" in s["by_provider"]

    def test_estimate_cost(self):
        # gpt-4o: $2.50/M input, $10/M output
        cost = estimate_cost("gpt-4o", 1_000_000, 1_000_000)
        assert abs(cost - 12.50) < 0.01

    def test_singleton(self):
        t1 = get_billing_tracker()
        t2 = get_billing_tracker()
        assert t1 is t2

    def test_reset(self):
        tracker = BillingTracker()
        tracker.record(model="x", input_tokens=100, output_tokens=50)
        assert tracker.record_count == 1
        tracker.reset()
        assert tracker.record_count == 0

    def test_get_recent(self):
        tracker = BillingTracker()
        for i in range(5):
            tracker.record(model=f"m{i}", input_tokens=100, output_tokens=50)
        recent = tracker.get_recent(3)
        assert len(recent) == 3


# ── Heartbeat ──────────────────────────────────

from openclaw.infra.heartbeat import (
    HeartbeatConfig,
    HeartbeatRunner,
    HeartbeatStatus,
    HeartbeatManager,
    ActiveHoursConfig,
    is_within_active_hours,
    get_heartbeat_manager,
    reset_heartbeat_manager,
)


class TestHeartbeat:
    def setup_method(self):
        reset_heartbeat_manager()

    def test_config_defaults(self):
        c = HeartbeatConfig()
        assert c.enabled is True
        assert c.interval_seconds == 3600

    def test_active_hours_disabled(self):
        c = ActiveHoursConfig(enabled=False)
        assert is_within_active_hours(c) is True

    def test_active_hours_range(self):
        from datetime import datetime
        now = datetime.now().hour
        c = ActiveHoursConfig(enabled=True, start_hour=0, end_hour=24)
        assert is_within_active_hours(c) is True

    def test_runner_creation(self):
        cfg = HeartbeatConfig(workspace_dir="/tmp")
        runner = HeartbeatRunner("agent-1", cfg)
        assert runner.agent_id == "agent-1"
        assert runner.is_running is False

    def test_runner_read_prompt_missing(self):
        cfg = HeartbeatConfig(workspace_dir="/tmp/nonexistent-path-xyz")
        runner = HeartbeatRunner("agent-1", cfg)
        assert runner._read_heartbeat_prompt() == ""

    def test_runner_read_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "heartbeat.md"), "w") as f:
                f.write("How are things going?")
            cfg = HeartbeatConfig(workspace_dir=d)
            runner = HeartbeatRunner("a1", cfg)
            assert runner._read_heartbeat_prompt() == "How are things going?"

    def test_manager_register(self):
        mgr = HeartbeatManager()
        cfg = HeartbeatConfig()
        r = HeartbeatRunner("a1", cfg)
        mgr.register(r)
        assert mgr.get("a1") is r
        assert len(mgr.runners) == 1

    def test_manager_summary(self):
        mgr = HeartbeatManager()
        s = mgr.summary()
        assert s["total_agents"] == 0

    def test_singleton(self):
        m1 = get_heartbeat_manager()
        m2 = get_heartbeat_manager()
        assert m1 is m2


# ── Presence ───────────────────────────────────

from openclaw.infra.presence import (
    SystemPresence,
    PresenceStore,
    PresenceEntry,
    init_self_presence,
    get_presence_store,
    reset_presence_store,
)


class TestPresence:
    def setup_method(self):
        reset_presence_store()

    def test_init_self_presence(self):
        p = init_self_presence(version="1.0.0")
        assert p.version == "1.0.0"
        assert p.host != ""
        assert p.platform_name != ""
        assert "gateway" in p.roles

    def test_store_update_and_get(self):
        store = PresenceStore()
        p = SystemPresence(host="server1", ip="10.0.0.1", mode="active")
        changed = store.update("node-1", p)
        assert changed is True
        assert store.count == 1
        got = store.get("node-1")
        assert got is not None
        assert got.host == "server1"

    def test_store_no_change(self):
        store = PresenceStore()
        p = SystemPresence(host="s1", ip="10.0.0.1", mode="active")
        store.update("n1", p)
        changed = store.update("n1", SystemPresence(host="s1", ip="10.0.0.1", mode="active"))
        assert changed is False

    def test_store_change_detection(self):
        store = PresenceStore()
        store.update("n1", SystemPresence(host="s1", mode="active"))
        changed = store.update("n1", SystemPresence(host="s1", mode="idle"))
        assert changed is True

    def test_store_ttl_expiry(self):
        store = PresenceStore(ttl=0)  # Immediate expiry
        store.update("n1", SystemPresence(host="s1"))
        import time; time.sleep(0.01)
        assert store.get("n1") is None
        assert store.count == 0

    def test_store_max_entries(self):
        store = PresenceStore(max_entries=2)
        store.update("a", SystemPresence(host="a"))
        store.update("b", SystemPresence(host="b"))
        store.update("c", SystemPresence(host="c"))
        assert store.count <= 2

    def test_list_active(self):
        store = PresenceStore()
        store.update("a", SystemPresence(host="a"))
        store.update("b", SystemPresence(host="b"))
        active = store.list_active()
        assert len(active) == 2

    def test_remove(self):
        store = PresenceStore()
        store.update("a", SystemPresence(host="a"))
        store.remove("a")
        assert store.get("a") is None

    def test_singleton(self):
        s1 = get_presence_store()
        s2 = get_presence_store()
        assert s1 is s2


# ── Auto-Update ────────────────────────────────

from openclaw.infra.auto_update import (
    VersionInfo,
    compare_versions,
    detect_install_method,
    get_current_version,
    AutoUpdateScheduler,
)


class TestAutoUpdate:
    def test_compare_versions_newer(self):
        assert compare_versions("1.0.0", "2.0.0") is True

    def test_compare_versions_same(self):
        assert compare_versions("1.0.0", "1.0.0") is False

    def test_compare_versions_older(self):
        assert compare_versions("2.0.0", "1.0.0") is False

    def test_version_info(self):
        info = VersionInfo(current="1.0.0", latest="1.1.0", update_available=True)
        assert info.update_available is True

    def test_detect_install_method(self):
        method = detect_install_method()
        assert method in ("git", "pip", "uv", "unknown")

    def test_scheduler_creation(self):
        s = AutoUpdateScheduler(check_interval_hours=1)
        assert s.last_info is None


# ── mDNS ───────────────────────────────────────

from openclaw.infra.mdns import (
    BonjourBeacon,
    MdnsConfig,
    MdnsAdvertiser,
    SERVICE_TYPE,
)


class TestMdns:
    def test_beacon_defaults(self):
        b = BonjourBeacon()
        assert b.name == ""
        assert b.port == 0

    def test_config_defaults(self):
        c = MdnsConfig()
        assert c.enabled is True
        assert c.minimal is False

    def test_advertiser_instance_name(self):
        adv = MdnsAdvertiser(port=8080)
        assert "OpenClaw" in adv.instance_name

    def test_advertiser_txt_records(self):
        adv = MdnsAdvertiser(port=8080, tls_enabled=True, tls_fingerprint="abc123", version="1.0")
        txt = adv._build_txt_records()
        assert txt["port"] == "8080"
        assert txt["tls"] == "1"
        assert txt["version"] == "1.0"

    def test_advertiser_minimal_txt(self):
        adv = MdnsAdvertiser(port=8080, config=MdnsConfig(minimal=True))
        txt = adv._build_txt_records()
        assert "tls" not in txt
        assert "port" in txt

    def test_service_type(self):
        assert "_openclaw-gw._tcp" in SERVICE_TYPE

    @pytest.mark.asyncio
    async def test_advertiser_disabled(self):
        adv = MdnsAdvertiser(port=8080, config=MdnsConfig(enabled=False))
        result = await adv.start()
        assert result is False


# ────────────────────────────────────────────────
#  Phase 15 — Polish & UI Tests
# ────────────────────────────────────────────────

# ── Web Dashboard ──────────────────────────────

from openclaw.web.control_ui import (
    mount_control_ui,
    _render_webchat,
    _render_dashboard,
    _render_sessions,
    _render_config,
    _render_logs,
    _render_cron,
    _nav,
    _page,
)


class TestWebDashboard:
    def test_render_webchat(self):
        html = _render_webchat()
        assert "<!DOCTYPE html>" in html
        assert "WebChat" in html
        assert "sendMessage" in html

    def test_render_dashboard(self):
        html = _render_dashboard()
        assert "Dashboard" in html
        assert "Billing" in html
        assert "Presence" in html
        assert "/api/health" in html

    def test_render_sessions(self):
        html = _render_sessions()
        assert "Sessions" in html
        assert "Prune stale" in html
        assert "pruneSessions" in html

    def test_render_config(self):
        html = _render_config()
        assert "Config" in html
        assert "config-editor" in html
        assert "saveConfig" in html

    def test_render_logs(self):
        html = _render_logs()
        assert "Logs" in html
        assert "log-container" in html
        assert "log-level" in html

    def test_render_cron(self):
        html = _render_cron()
        assert "Cron" in html
        assert "cron-table" in html
        assert "triggerJob" in html

    def test_nav_active(self):
        html = _nav("dashboard")
        assert 'class="active"' in html
        assert "Dashboard" in html

    def test_page_wrapper(self):
        html = _page("Test", "test", "<p>Hello</p>")
        assert "OpenClaw — Test" in html
        assert "<p>Hello</p>" in html

    def test_mount_routes(self):
        from fastapi import FastAPI
        app = FastAPI()
        mount_control_ui(app)
        routes = [r.path for r in app.routes]
        assert "/chat" in routes
        assert "/dashboard" in routes
        assert "/sessions" in routes
        assert "/config" in routes
        assert "/logs" in routes
        assert "/cron" in routes

    def test_mount_api_routes(self):
        from fastapi import FastAPI
        app = FastAPI()
        mount_control_ui(app)
        routes = [r.path for r in app.routes]
        assert "/api/config" in routes
        assert "/api/billing" in routes
        assert "/api/presence" in routes
        assert "/api/sessions/prune" in routes
        assert "/api/cron" in routes
        assert "/api/cron/trigger" in routes


# ── Session Pruning ────────────────────────────

from openclaw.sessions.pruning import (
    prune_stale_sessions,
    SessionReaper,
)


class TestSessionPruning:
    @pytest.mark.asyncio
    async def test_prune_no_store(self):
        # With no session manager, should return 0
        pruned = await prune_stale_sessions(session_store=None)
        # May return 0 if no session manager is importable
        assert isinstance(pruned, int)

    @pytest.mark.asyncio
    async def test_prune_with_mock_store(self):
        class MockSession:
            def __init__(self, key, updated_at):
                self.session_key = key
                self.updated_at = updated_at

        class MockStore:
            def __init__(self):
                self.sessions = {
                    "s1": MockSession("s1", time.time() - 100000),  # Old
                    "s2": MockSession("s2", time.time()),  # Fresh
                }
                self.deleted = []

            def list_sessions(self):
                return list(self.sessions.values())

            def delete_session(self, key):
                self.deleted.append(key)

        store = MockStore()
        pruned = await prune_stale_sessions(max_age_hours=1, session_store=store)
        assert pruned == 1
        assert "s1" in store.deleted

    def test_reaper_creation(self):
        reaper = SessionReaper(max_age_hours=12, interval_seconds=600)
        assert reaper.max_age_hours == 12
        assert reaper.total_pruned == 0


# ── Cron Manager ───────────────────────────────

from openclaw.cron import (
    CronJob,
    CronManager,
    get_cron_manager,
    reset_cron_manager,
    _parse_interval,
)


class TestCron:
    def setup_method(self):
        reset_cron_manager()

    def test_parse_interval_hours(self):
        assert _parse_interval("every 2h") == 7200

    def test_parse_interval_minutes(self):
        assert _parse_interval("every 30m") == 1800

    def test_parse_interval_seconds(self):
        assert _parse_interval("every 60s") == 60

    def test_register_job(self):
        mgr = CronManager()
        job = CronJob(id="test-job", schedule="every 1h", description="Test")
        mgr.register(job)
        assert len(mgr.list_jobs()) == 1
        assert mgr.get_job("test-job") is job

    def test_unregister_job(self):
        mgr = CronManager()
        mgr.register(CronJob(id="j1", schedule="every 1h"))
        mgr.unregister("j1")
        assert len(mgr.list_jobs()) == 0

    def test_list_serializable(self):
        mgr = CronManager()
        mgr.register(CronJob(id="j1", schedule="every 1h", enabled=True))
        result = mgr.list_jobs_serializable()
        assert len(result) == 1
        assert result[0]["id"] == "j1"
        assert result[0]["enabled"] is True

    @pytest.mark.asyncio
    async def test_trigger_job(self):
        mgr = CronManager()
        called = []

        async def callback():
            called.append(True)

        job = CronJob(id="j1", schedule="every 1h", callback=callback)
        mgr.register(job)
        await mgr.trigger("j1")
        assert len(called) == 1
        assert job.run_count == 1

    @pytest.mark.asyncio
    async def test_trigger_nonexistent(self):
        mgr = CronManager()
        with pytest.raises(ValueError, match="not found"):
            await mgr.trigger("nope")

    def test_singleton(self):
        m1 = get_cron_manager()
        m2 = get_cron_manager()
        assert m1 is m2

    def test_job_to_dict(self):
        job = CronJob(id="j1", schedule="every 1h", enabled=True)
        d = job.to_dict()
        assert d["id"] == "j1"
        assert d["schedule"] == "every 1h"
        assert d["run_count"] == 0


# ── Authorization ──────────────────────────────

from openclaw.infra.authorization import (
    AccessLevel,
    AccessGroup,
    CommandPermission,
    AuthorizationGate,
    AuthorizationResult,
    get_authorization_gate,
    reset_authorization_gate,
)


class TestAuthorization:
    def setup_method(self):
        reset_authorization_gate()

    def test_access_levels(self):
        assert AccessLevel.ADMIN > AccessLevel.OPERATOR > AccessLevel.USER > AccessLevel.GUEST

    def test_default_groups(self):
        gate = AuthorizationGate()
        groups = gate.list_groups()
        names = [g.name for g in groups]
        assert "admin" in names
        assert "user" in names
        assert "guest" in names

    def test_user_level_direct(self):
        gate = AuthorizationGate()
        gate.set_user_level("user-1", AccessLevel.ADMIN)
        assert gate.resolve_user_level("user-1") == AccessLevel.ADMIN

    def test_user_level_group(self):
        gate = AuthorizationGate()
        gate.add_user_to_group("user-1", "operator")
        assert gate.resolve_user_level("user-1") == AccessLevel.OPERATOR

    def test_check_allowed(self):
        gate = AuthorizationGate()
        gate.set_user_level("user-1", AccessLevel.USER)
        result = gate.check("user-1", "/help")
        assert result.allowed is True

    def test_check_denied_guest(self):
        gate = AuthorizationGate()
        # No level set = GUEST
        result = gate.check("guest-1", "/secret")
        assert result.allowed is False

    def test_check_command_permission(self):
        gate = AuthorizationGate()
        gate.set_command_permission(CommandPermission(
            command="/admin",
            min_level=AccessLevel.ADMIN,
        ))
        gate.set_user_level("user-1", AccessLevel.USER)
        result = gate.check("user-1", "/admin")
        assert result.allowed is False
        assert "Insufficient level" in result.reason

    def test_check_admin_passes(self):
        gate = AuthorizationGate()
        gate.set_command_permission(CommandPermission(
            command="/admin",
            min_level=AccessLevel.ADMIN,
        ))
        gate.set_user_level("admin-1", AccessLevel.ADMIN)
        result = gate.check("admin-1", "/admin")
        assert result.allowed is True

    def test_denied_group(self):
        gate = AuthorizationGate()
        gate.set_user_level("user-1", AccessLevel.ADMIN)
        gate.register_group(AccessGroup("banned", AccessLevel.GUEST))
        gate.add_user_to_group("user-1", "banned")
        gate.set_command_permission(CommandPermission(
            command="/cmd", denied_groups=["banned"],
        ))
        result = gate.check("user-1", "/cmd")
        assert result.allowed is False
        assert "denied group" in result.reason

    def test_allowed_group(self):
        gate = AuthorizationGate()
        gate.set_command_permission(CommandPermission(
            command="/special", allowed_groups=["admin"],
        ))
        gate.add_user_to_group("user-1", "admin")
        gate.set_user_level("user-1", AccessLevel.ADMIN)
        result = gate.check("user-1", "/special")
        assert result.allowed is True

    def test_not_in_allowed_group(self):
        gate = AuthorizationGate()
        gate.set_command_permission(CommandPermission(
            command="/special", allowed_groups=["admin"],
        ))
        gate.set_user_level("user-1", AccessLevel.ADMIN)
        result = gate.check("user-1", "/special")
        assert result.allowed is False
        assert "Not in required group" in result.reason

    def test_remove_from_group(self):
        gate = AuthorizationGate()
        gate.add_user_to_group("u1", "admin")
        gate.remove_user_from_group("u1", "admin")
        assert gate.resolve_user_level("u1") == AccessLevel.GUEST

    def test_singleton(self):
        g1 = get_authorization_gate()
        g2 = get_authorization_gate()
        assert g1 is g2

    def test_summary(self):
        gate = AuthorizationGate()
        s = gate.summary()
        assert s["groups"] == 4  # Default groups


# ── Legacy Migration ───────────────────────────

from openclaw.infra.legacy_migration import (
    detect_config_version,
    migrate_config,
    MigrationResult,
    LEGACY_KEY_MAP,
    CURRENT_CONFIG_VERSION,
    _set_nested,
)


class TestLegacyMigration:
    def test_detect_v0_flat(self):
        cfg = {"openai_api_key": "sk-xxx", "model": "gpt-4o"}
        assert detect_config_version(cfg) == 0

    def test_detect_v1_nested(self):
        cfg = {"providers": {"openai": {}}, "channels": {}}
        assert detect_config_version(cfg) == 1

    def test_detect_explicit_version(self):
        cfg = {"config_version": 2}
        assert detect_config_version(cfg) == 2

    def test_migrate_v0_to_current(self):
        cfg = {
            "openai_api_key": "sk-test",
            "model": "gpt-4o",
            "telegram_token": "tok123",
            "web_port": 8080,
        }
        result = migrate_config(cfg, backup=False)
        assert result.migrated is True
        assert result.from_version == 0
        assert result.to_version == CURRENT_CONFIG_VERSION
        assert cfg.get("config_version") == CURRENT_CONFIG_VERSION
        assert cfg["providers"]["openai"]["api_key"] == "sk-test"
        assert cfg["agent"]["model"] == "gpt-4o"

    def test_migrate_already_current(self):
        cfg = {"config_version": CURRENT_CONFIG_VERSION}
        result = migrate_config(cfg, backup=False)
        assert result.migrated is False

    def test_migrate_v1_to_v2(self):
        cfg = {"providers": {}, "channels": {}}
        result = migrate_config(cfg, backup=False)
        assert result.migrated is True
        assert "hooks" in cfg
        assert "plugins" in cfg
        assert "tls" in cfg

    def test_migrate_with_backup(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump({"openai_api_key": "sk-old"}, f)
            path = f.name
        try:
            with open(path) as f:
                cfg = json.load(f)
            result = migrate_config(cfg, config_path=path, backup=True)
            assert result.migrated is True
            assert result.backup_path != ""
            assert os.path.isfile(result.backup_path)
            # Clean up backup
            os.unlink(result.backup_path)
        finally:
            os.unlink(path)

    def test_set_nested(self):
        d: dict = {}
        _set_nested(d, "a.b.c", "value")
        assert d["a"]["b"]["c"] == "value"

    def test_whatsapp_rename(self):
        cfg = {"channels": {"whatsApp": {"token": "t"}}}
        result = migrate_config(cfg, backup=False)
        assert "whatsapp" in cfg["channels"]
        assert "whatsApp" not in cfg["channels"]


# ── Browser Accessibility ──────────────────────

from openclaw.infra.browser import (
    AccessibilityNode,
    AccessibilitySnapshot,
    InteractionTarget,
    BrowserAccessibility,
    ChromeExtensionRelay,
    _parse_a11y_tree,
    _count_nodes,
    _count_interactive,
    _collect_interactive,
)


class TestBrowserAccessibility:
    def test_parse_tree(self):
        data = {
            "role": "document",
            "name": "Test Page",
            "children": [
                {"role": "button", "name": "Click me"},
                {"role": "textbox", "name": "Search"},
                {"role": "heading", "name": "Title"},
            ],
        }
        root = _parse_a11y_tree(data)
        assert root.role == "document"
        assert len(root.children) == 3
        assert root.children[0].interactive is True  # button
        assert root.children[1].interactive is True  # textbox
        assert root.children[2].interactive is False  # heading

    def test_count_nodes(self):
        root = _parse_a11y_tree({
            "role": "document",
            "children": [
                {"role": "button", "name": "A"},
                {"role": "div", "children": [{"role": "link", "name": "B"}]},
            ],
        })
        assert _count_nodes(root) == 4

    def test_count_interactive(self):
        root = _parse_a11y_tree({
            "role": "document",
            "children": [
                {"role": "button", "name": "A"},
                {"role": "heading", "name": "H"},
                {"role": "textbox", "name": "T"},
            ],
        })
        assert _count_interactive(root) == 2

    def test_collect_interactive(self):
        root = _parse_a11y_tree({
            "role": "document",
            "children": [
                {"role": "button", "name": "Submit"},
                {"role": "paragraph", "name": "Text"},
                {"role": "link", "name": "Home"},
            ],
        })
        interactive = _collect_interactive(root)
        assert len(interactive) == 2
        names = [n.name for n in interactive]
        assert "Submit" in names
        assert "Home" in names

    def test_snapshot_defaults(self):
        s = AccessibilitySnapshot()
        assert s.url == ""
        assert s.node_count == 0

    def test_snapshot_to_dict(self):
        s = AccessibilitySnapshot(url="https://example.com", title="Test", node_count=5)
        d = s.to_dict()
        assert d["url"] == "https://example.com"
        assert d["node_count"] == 5

    def test_plan_interactions(self):
        ba = BrowserAccessibility()
        root = _parse_a11y_tree({
            "role": "document",
            "children": [
                {"role": "button", "name": "Login"},
                {"role": "textbox", "name": "Username"},
                {"role": "button", "name": "Submit"},
            ],
        })
        snapshot = AccessibilitySnapshot(root=root)
        targets = ba.plan_interactions("login", snapshot)
        assert len(targets) >= 1
        assert any(t.action == "click" for t in targets)

    def test_chrome_extension_relay(self):
        relay = ChromeExtensionRelay()
        assert relay.connected_tabs == 0

    @pytest.mark.asyncio
    async def test_relay_handle_snapshot(self):
        relay = ChromeExtensionRelay()
        msg = {
            "type": "snapshot",
            "url": "https://example.com",
            "title": "Test",
            "tree": {"role": "document", "children": [{"role": "button", "name": "Go"}]},
        }
        response = await relay.handle_message("tab-1", msg)
        assert response["type"] == "ack"
        snap = relay.get_snapshot("tab-1")
        assert snap is not None
        assert snap.url == "https://example.com"
        assert snap.node_count == 2

    @pytest.mark.asyncio
    async def test_relay_handle_ping(self):
        relay = ChromeExtensionRelay()
        response = await relay.handle_message("tab-1", {"type": "ping"})
        assert response["type"] == "pong"

    @pytest.mark.asyncio
    async def test_relay_handle_unknown(self):
        relay = ChromeExtensionRelay()
        response = await relay.handle_message("tab-1", {"type": "xyz"})
        assert response["type"] == "error"


# ────────────────────────────────────────────────
#  Integration Tests
# ────────────────────────────────────────────────

class TestIntegration:
    """End-to-end integration tests combining Phase 14+15 features."""

    def test_billing_with_authorization(self):
        """Verify billing tracks authorized calls."""
        gate = AuthorizationGate()
        tracker = BillingTracker()

        gate.set_user_level("u1", AccessLevel.USER)
        result = gate.check("u1", "/ask")
        assert result.allowed is True

        # Record the authorized call
        tracker.record(
            session_key="u1-session",
            provider="openai",
            model="gpt-4o-mini",
            input_tokens=500,
            output_tokens=200,
        )
        assert tracker.total.total_calls == 1

    def test_presence_with_heartbeat(self):
        """Verify presence store works with heartbeat manager."""
        store = PresenceStore()
        mgr = HeartbeatManager()

        p = init_self_presence(version="2.0.0")
        store.update("gateway-1", p)

        cfg = HeartbeatConfig()
        runner = HeartbeatRunner("gateway-1", cfg)
        mgr.register(runner)

        assert store.count == 1
        assert len(mgr.runners) == 1

    def test_migration_then_config_editor(self):
        """Migrate legacy config then use it in the config editor."""
        old_config = {
            "openai_api_key": "sk-test",
            "model": "gpt-4o",
            "web_port": 9000,
        }
        result = migrate_config(old_config, backup=False)
        assert result.migrated is True

        # The migrated config should be JSON-serializable
        json_str = json.dumps(old_config, indent=2)
        assert "providers" in json_str
        assert "sk-test" in json_str

    def test_cron_with_session_pruning(self):
        """Register session pruning as a cron job."""
        mgr = CronManager()
        job = CronJob(
            id="session-prune",
            schedule="every 1h",
            description="Prune stale sessions",
        )
        mgr.register(job)
        assert mgr.get_job("session-prune") is not None

    @pytest.mark.asyncio
    async def test_full_dashboard_flow(self):
        """Simulate loading the full dashboard."""
        from fastapi import FastAPI
        app = FastAPI()
        mount_control_ui(app)

        # Verify all pages render
        pages = [
            _render_webchat,
            _render_dashboard,
            _render_sessions,
            _render_config,
            _render_logs,
            _render_cron,
        ]
        for render_fn in pages:
            html = render_fn()
            assert "<!DOCTYPE html>" in html
            assert "OpenClaw" in html
