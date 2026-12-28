#!/usr/bin/env python3
"""Check packaged Hermes routes and native ACP retry limits without live credentials."""

import base64
import copy
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import plistlib
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


def check_provider_dependencies():
    from importlib import metadata
    from packaging.requirements import Requirement

    distribution = metadata.distribution("hermes-omp-acp")
    unsatisfied = []
    for declared in distribution.requires or []:
        requirement = Requirement(declared)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        if requirement.url is not None:
            raise RuntimeError(
                f"Cannot verify direct-URL provider dependency from installed versions: {declared}"
            )
        try:
            installed = metadata.version(requirement.name)
        except metadata.PackageNotFoundError:
            installed = None
        if installed is None or not requirement.specifier.contains(installed, prereleases=True):
            unsatisfied.append(
                f"{requirement.name}: installed={installed or 'missing'}; required={declared}"
            )

    if unsatisfied:
        details = "\n  ".join(unsatisfied)
        raise RuntimeError(
            f"Packaged Python environment does not satisfy provider dependencies "
            f"from {distribution.metadata['Name']}:\n  {details}"
        )


def check_acp_retries(profile, command, configured_args, root):
    from acp.connection import StreamDirection
    from hermes_omp_acp._session import _SessionCallbacks
    from hermes_omp_acp.errors import ACPError

    attempts = []
    error_chunks = []
    observe = _SessionCallbacks.observe

    def observe_acp(callbacks, event):
        observe(callbacks, event)
        if event.direction == StreamDirection.INCOMING and event.message.get("method") == "session/update":
            update = event.message["params"]["update"]
            if update.get("sessionUpdate") == "agent_message_chunk":
                text = update.get("content", {}).get("text")
                if isinstance(text, str):
                    error_chunks.append(text)

    class CapacityEndpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            attempts.append(time.monotonic())
            payload = (
                "data: "
                + json.dumps({
                    "type": "error",
                    "code": "turn_rate_limit_exceeded",
                    "message": "Codex is at capacity, please try again later",
                })
                + "\n\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    agent = root / ".omp/agent"
    agent.mkdir(parents=True)
    os.environ["PI_CODING_AGENT_DIR"] = str(agent)
    os.environ["PI_CONFIG_FILES"] = ""
    os.environ["PI_CODEX_WEBSOCKET"] = "0"
    # Synthetic JWT shape for the loopback Codex fixture, never a live credential.
    claims = {"https://api.openai.com/auth": {"chatgpt_account_id": "synthetic-account"}}
    encoded_claims = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    with ThreadingHTTPServer(("127.0.0.1", 0), CapacityEndpoint) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            (agent / "models.yml").write_text(json.dumps({"providers": {"fixture": {
                "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
                "api": "openai-codex-responses",
                "apiKey": f"synthetic.{encoded_claims}.fixture",
                "models": [{"id": "retry-probe", "name": "retry-probe", "reasoning": False,
                            "contextWindow": 128000, "maxTokens": 1024}],
            }}}))
            (agent / "config.yml").write_text(json.dumps({
                "modelRoles": {"default": "fixture/retry-probe"},
                "retry": {"maxRetries": 0, "baseDelayMs": 1, "modelFallback": False},
            }))
            quiet_args = ["--no-title", "--no-lsp", "--no-extensions", "--no-skills", "--no-rules", "--no-tools"]
            for label, args, expected_requests in (
                ("ordinary ACP control", ["acp"], 1),
                ("Hermes ACP overlay", configured_args, 4),
            ):
                attempts.clear()
                error_chunks.clear()
                try:
                    # Observe the real ACP stream without changing the provider's handling.
                    with patch.object(_SessionCallbacks, "observe", observe_acp), closing(profile.create_client(
                        command=command, args=[*args, *quiet_args], acp_cwd=str(root), mcp_enabled=False,
                    )) as client:
                        client.chat.completions.create(
                            model="fixture/retry-probe", timeout=60,
                            messages=[{"role": "user", "content": "Reply OK."}],
                        )
                except ACPError as error:
                    # OMP reports terminal provider failures as ACP errors, not successful text.
                    if (error.phase, error.method, error.rpc_code, error.prompt_dispatched) != (
                        "prompt", "session/prompt", -32603, True,
                    ):
                        raise RuntimeError(f"{label} returned an unexpected ACP failure: {error}") from error
                else:
                    raise RuntimeError(f"{label} did not report the synthetic Codex capacity failure.")
                if len(attempts) != expected_requests:
                    raise RuntimeError(
                        f"{label} sent {len(attempts)} provider requests, expected {expected_requests}."
                    )
                if "turn_rate_limit_exceeded" not in "".join(error_chunks):
                    raise RuntimeError(f"{label} did not receive the synthetic Codex capacity error.")
            delays = [later - earlier for earlier, later in zip(attempts, attempts[1:])]
            for delay, minimum in zip(delays, (1.5, 3.0, 6.0), strict=True):
                if delay < minimum:
                    raise RuntimeError(f"ACP retry arrived after {delay:.3f}s, below {minimum}s.")
            print(
                "Native ACP capacity failure: control sent 1 request; Hermes overlay sent 4; "
                f"retry intervals: {', '.join(f'{delay:.2f}s' for delay in delays)}."
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _launchd_command_from_definition(definition):
    """Return the complete executable vector that launchd will start."""
    arguments = list(definition["ProgramArguments"])
    if arguments[:2] == ["/bin/sh", "-c"]:
        shell_arguments = shlex.split(arguments[2])
        try:
            exec_index = shell_arguments.index("exec")
        except ValueError as error:
            raise AssertionError("Home Manager launchd wrapper has no exec command") from error
        return shell_arguments[exec_index + 1:]
    return arguments


def _hermes_cli_args_from_definition(definition):
    command = _launchd_command_from_definition(definition)
    if len(command) < 2:
        raise AssertionError("launchd command must contain a gateway host and Hermes executable")
    return command[2:]


class PackagedHermesIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (
            defaults_path,
            provider_source,
            delegation_source,
            cls.expected_version,
            cls.expected_command,
            launchd_plist,
            agent_desktop_command,
            ego_share_root,
            omp_skill_source,
        ) = INPUTS
        cls.launchd_plist = Path(launchd_plist)
        cls.expected_agent_desktop_command = Path(agent_desktop_command)
        cls.ego_share_root = Path(ego_share_root)
        cls.expected_ego_skill = cls.ego_share_root / "ego-browser"
        cls.expected_ego_command = cls.ego_share_root.parent / "bin/ego-browser"
        cls.omp_skill_source = Path(omp_skill_source)
        temporary = tempfile.TemporaryDirectory(prefix="hermes-runtime-check-")
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        # Exercise the real packaged launcher, never an installed GUI or browser.
        cls.ego_fixture_app = cls.root / "offline Ego fixture.app"
        fixture_helper = cls.ego_fixture_app / (
            "Contents/Frameworks/ego Framework.framework/Versions/Current/Helpers/ego-browser"
        )
        fixture_helper.parent.mkdir(parents=True)
        fixture_helper.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            "print(json.dumps({'fixture_argv': sys.argv[1:], 'tmpdir': os.environ.get('TMPDIR')}))\n"
        )
        fixture_helper.chmod(0o700)
        cls.missing_ego_app = cls.root / "missing Ego fixture.app"
        home = cls.root / ".hermes/profiles/omp-worker"
        cls.home = home
        home.mkdir(parents=True, mode=0o700)
        os.environ.update(HOME=str(cls.root), HERMES_HOME=str(home), HERMES_REAL_HOME=str(cls.root))
        for name in ("HERMES_OMP_ACP_COMMAND", "HERMES_OMP_ACP_ARGS", "HERMES_OMP_ACP_MCP_ENABLED"):
            os.environ.pop(name, None)
        # Complete the profile before ANY Hermes import can snapshot provider or plugin discovery.
        (home / "plugins").mkdir()
        (home / "plugins" / "advanced-delegation").symlink_to(delegation_source, target_is_directory=True)
        # An App ID is sufficient for tool discovery; no usable credentials or network calls.
        (home / ".env").write_text("GITHUB_APP_ID=123\n", encoding="utf-8")
        from ruamel.yaml import YAML

        cls.config = YAML(typ="safe").load(Path(defaults_path).read_text())
        cls.provider_source = Path(provider_source)
        cls.apm_skill_dir = cls.root / ".agents" / "skills" / "hermes-apm-fixture"
        cls.apm_skill_dir.mkdir(parents=True)
        cls.apm_skill_content = (
            "---\n"
            "name: hermes-apm-fixture\n"
            "description: Isolated APM skill used by the packaged Hermes regression.\n"
            "---\n"
            "\n"
            "# APM fixture\n"
            "\n"
            "This skill is exposed only through the generated common skills root.\n"
        )
        (cls.apm_skill_dir / "SKILL.md").write_text(cls.apm_skill_content)
        cls.stale_ego_skill = cls.root / ".agents" / "skills" / "ego-browser"
        cls.stale_ego_skill.mkdir(parents=True)
        cls.stale_ego_content = (
            "---\nname: ego-browser\ndescription: Stale user-owned fixture.\n---\n"
            "STALE EGO SKILL MUST NOT WIN.\n"
        )
        (cls.stale_ego_skill / "SKILL.md").write_text(cls.stale_ego_content)
        global_duplicate = cls.root / ".agents/skills/hermes-shared-fixture"
        global_duplicate.mkdir()
        cls.global_duplicate = global_duplicate / "SKILL.md"
        cls.global_duplicate_content = (
            "---\nname: hermes-shared-fixture\ndescription: Existing global copy.\n---\n"
            "Keep these global bytes, but prefer the locked copy.\n"
        )
        cls.global_duplicate.write_text(cls.global_duplicate_content)
        managed_root = cls.root / ".local/share/nix-config/skills"
        cls.shared_skill = managed_root / "hermes-shared-fixture" / "SKILL.md"
        cls.shared_skill.parent.mkdir(parents=True)
        cls.shared_skill.write_text(
            "---\nname: hermes-shared-fixture\ndescription: Locked shared copy.\n---\n"
            "This is the preferred nix-config copy.\n"
        )
        declared_apm_root = cls.config["nix_apm_skill_dir"]
        if Path(declared_apm_root).parts[-4:] != (".local", "share", "nix-config", "skills"):
            raise RuntimeError("generated Hermes config does not use the shared locked skill directory")
        cls.config["nix_apm_skill_dir"] = str(managed_root)
        cls.config["nix_managed_skill_dirs"] = [
            str(managed_root) if path == declared_apm_root else path
            for path in cls.config["nix_managed_skill_dirs"]
        ]
        global_roots = [
            path
            for path in cls.config["skills"]["external_dirs"]
            if Path(path).parts[-2:] == (".agents", "skills")
        ]
        if len(global_roots) != 1:
            raise RuntimeError("generated Hermes config must declare the common .agents/skills root once")
        isolated_global_root = str(cls.root / ".agents" / "skills")
        cls.config["skills"]["external_dirs"] = [
            {global_roots[0]: isolated_global_root, declared_apm_root: str(managed_root)}.get(path, path)
            for path in cls.config["skills"]["external_dirs"]
        ]
        cls.defaults_path = cls.root / "hermes-nix-defaults.yaml"
        cls.defaults_path.write_text(json.dumps(cls.config))
        cls.prepare_config_script = Path(os.environ["HERMES_PREPARE_CONFIG"])
        cls.old_store_root = "/nix/store/old-hermes-ego-browser/share"
        previous = copy.deepcopy(cls.config)
        previous["skills"]["external_dirs"] = [isolated_global_root, cls.old_store_root]
        previous["nix_managed_skill_dirs"] = [
            "/nix/store/old-hermes-ego-browser/share",
            "/nix/store/old-hermes-provider/skills",
        ]
        previous["nix_managed_skill_names"] = ["ego-browser"]
        for name in ("ego-browser", "agent-desktop"):
            previous["plugins"]["enabled"].append(name)
            previous["plugins"]["entries"][name] = {"settings": {"command": f"/obsolete/{name}"}}
        previous.setdefault("approvals", {})["cron_mode"] = "deny"
        previous["approvals"]["discord_prompt_timeout"] = 45
        previous["command_allowlist"] = ["git status --short"]
        previous["synthetic_local_api_key"] = "synthetic-runtime-merge-credential"
        runtime_config = home / "config.yaml"
        runtime_config.write_text(json.dumps(previous))
        runtime_config.chmod(0o600)

        def prepare_runtime_config():
            result = subprocess.run(
                [os.environ["HERMES_CONFIG_PYTHON"], str(cls.prepare_config_script), str(home), str(cls.defaults_path)],
                capture_output=True,
                text=True,
            )
            if result.returncode:
                raise RuntimeError(f"prepare-config.py failed: {result.stdout}{result.stderr}")

        prepare_runtime_config()
        cls.config = YAML(typ="safe").load(runtime_config.read_text())
        cls.prepared_config_bytes = runtime_config.read_bytes()
        prepare_runtime_config()
        if runtime_config.read_bytes() != cls.prepared_config_bytes:
            raise RuntimeError("prepare-config.py did not preserve the runtime config idempotently")
        if cls.old_store_root in cls.config["skills"]["external_dirs"]:
            raise RuntimeError("prepare-config.py retained the obsolete Nix-store Ego root")
        if (runtime_config.stat().st_mode & 0o777) != 0o600:
            raise RuntimeError("prepare-config.py did not preserve private runtime config permissions")
        check_provider_dependencies()
        import providers

        # Never let a slow machine/expired TTL repair a bad fixture initialization order.
        frozen_cache = patch.object(providers, "_PLUGIN_DIR_STAMP_TTL_SECONDS", float("inf"))
        frozen_cache.start()
        cls.addClassCleanup(frozen_cache.stop)
        from hermes_cli.version_info import get_version_info
        from hermes_cli.auth import PROVIDER_REGISTRY

        cls.version = get_version_info().base_version
        if "omp-acp" not in PROVIDER_REGISTRY:
            raise RuntimeError("omp-acp missing from the first auth registry snapshot; install fixtures before Hermes imports")
        from hermes_cli.plugins import get_plugin_manager

        cls.manager = get_plugin_manager()
        cls.addClassCleanup(cls.manager.unload)
        cls.manager.discover_and_load()

    def test_packaged_version(self):
        self.assertEqual(self.version, self.expected_version)

    def test_installed_provider_discovery(self):
        from importlib import metadata
        from hermes_omp_acp.skill_resources import skill_directory

        self.assertEqual(metadata.version("hermes-omp-acp"), "0.3.0")
        self.assertEqual(metadata.version("agent-client-protocol"), "0.9.0")
        entries = [
            entry for entry in metadata.entry_points(group="hermes_agent.plugins")
            if entry.dist.metadata["Name"] == "hermes-omp-acp"
        ]
        self.assertCountEqual(
            [entry.name for entry in entries], ["omp-acp-provider", "omp-acp-skills"]
        )
        self.assertFalse((self.home / "plugins" / "omp-acp-provider").exists())
        self.assertEqual(skill_directory().resolve(), (self.provider_source / "skills").resolve())

    def test_generated_config_discovers_apm_provider_and_ego_skills_without_hiding_bundled_skills(self):
        from tools.skills_sync import sync_skills
        from tools.skills_tool import skill_view, skills_list

        sync_skills()
        listing = json.loads(skills_list())
        self.assertTrue(listing.get("success"), listing)
        names = {skill["name"] for skill in listing["skills"]}
        self.assertIn("hermes-apm-fixture", names)
        self.assertIn("hermes-shared-fixture", names)
        self.assertIn("omp-web-search", names)
        self.assertIn("github", names)
        self.assertIn("hermes-agent", names)
        self.assertIn("ego-browser", names)
        self.assertIn(str(self.ego_share_root), self.config["skills"]["external_dirs"])

        apm_view = json.loads(skill_view("hermes-apm-fixture", preprocess=False))
        self.assertTrue(apm_view.get("success"), apm_view)
        expected_apm = self.apm_skill_dir / "SKILL.md"
        self.assertEqual(apm_view["content"], self.apm_skill_content)
        shared_view = json.loads(skill_view("hermes-shared-fixture", preprocess=False))
        self.assertTrue(shared_view.get("success"), shared_view)
        self.assertEqual(Path(shared_view["skill_dir"]).resolve(), self.shared_skill.parent.resolve())
        self.assertEqual(shared_view["content"], self.shared_skill.read_text())
        self.assertEqual(self.global_duplicate.read_text(), self.global_duplicate_content)

        provider_view = json.loads(skill_view("omp-web-search", preprocess=False))
        self.assertTrue(provider_view.get("success"), provider_view)
        expected_provider = self.provider_source / "skills/omp-web-search/SKILL.md"
        self.assertEqual(Path(provider_view["skill_dir"]).resolve(), expected_provider.parent.resolve())
        self.assertEqual(provider_view["content"], expected_provider.read_text())
        ego_view = json.loads(skill_view("ego-browser", preprocess=False))
        self.assertTrue(ego_view.get("success"), ego_view)
        ego_skill_file = self.expected_ego_skill / "SKILL.md"
        self.assertEqual(Path(ego_view["skill_dir"]).resolve(), self.expected_ego_skill.resolve())
        self.assertEqual(ego_view["content"], ego_skill_file.read_text())
        self.assertEqual(self.omp_skill_source.resolve(), self.expected_ego_skill.resolve())
        self.assertEqual(self.resolve_omp(self.config)["provider"], "omp-acp")
        print(
            "Generated-config skills: hermes-apm-fixture, omp-web-search, ego-browser, "
            "github, hermes-agent; "
            f"APM fixture: {expected_apm}; Ego source: {ego_skill_file}; "
            f"provider source: {expected_provider}"
        )

    def test_projected_nested_skill_main_and_reference_are_read_by_hermes(self):
        from tools.skills_tool import clear_skills_cache, skill_view

        source_root = self.root / "projection-source"
        skill_dir = source_root / "guidebook" / "projected-reader"
        (skill_dir / "references").mkdir(parents=True)
        main_content = "---\nname: projected-reader-alias\n---\n\nDisposable projected skill.\n"
        reference_content = "Disposable projected reference.\n"
        (skill_dir / "SKILL.md").write_text(main_content)
        (skill_dir / "references" / "usage.md").write_text(reference_content)

        ordinary = source_root / "ordinary-reader"
        (ordinary / "references/nested").mkdir(parents=True)
        (ordinary / "SKILL.md").write_text("---\nname: ordinary-reader\n---\n\nOrdinary skill.\n")
        (ordinary / "references/nested/usage.md").write_text("Nested ordinary reference.\n")
        partial = source_root / "parent-reader"
        (partial / "references/nested").mkdir(parents=True)
        (partial / "SKILL.md").write_text("---\nname: parent-reader-alias\n---\n\nRetained parent.\n")
        (partial / "references/nested/usage.md").write_text("Parent reference version one.\n")
        hidden = partial / "managed-guide"
        hidden.mkdir()
        (hidden / "SKILL.md").write_text("---\nname: managed-guide\n---\n\nHidden child.\n")

        shadowed_root = source_root / "managed-guide"
        shadowed_root.mkdir()
        (shadowed_root / "SKILL.md").write_text("---\nname: managed-guide\n---\n\nStale copy.\n")
        managed_root = self.root / "managed-skills"
        managed_skill = managed_root / "managed-guide"
        managed_skill.mkdir(parents=True)
        (managed_skill / "SKILL.md").write_text("---\nname: managed-guide\n---\n\nManaged copy.\n")

        profile_home = self.root / "projected-profile"
        profile_home.mkdir(mode=0o700)
        defaults_path = self.root / "projected-defaults.yaml"
        defaults_path.write_text(json.dumps({
            "skills": {"external_dirs": [str(source_root)]},
            "nix_managed_skill_dirs": [str(managed_root)],
            "nix_managed_skill_names": ["managed-guide"],
        }))
        def prepare():
            prepared = subprocess.run(
                [
                    os.environ["HERMES_CONFIG_PYTHON"], str(self.prepare_config_script),
                    str(profile_home), str(defaults_path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)

        prepare()

        with patch.dict(os.environ, {"HERMES_HOME": str(profile_home)}):
            clear_skills_cache()
            try:
                main = json.loads(skill_view("projected-reader-alias", preprocess=False))
                self.assertTrue(main.get("success"), main)
                self.assertEqual(main["content"], main_content)
                reference = json.loads(skill_view(
                    "projected-reader-alias", file_path="references/usage.md", preprocess=False,
                ))
                self.assertTrue(reference.get("success"), reference)
                self.assertEqual(reference["content"], reference_content)
                for name, content in (
                    ("ordinary-reader", "Nested ordinary reference.\n"),
                    ("parent-reader-alias", "Parent reference version one.\n"),
                ):
                    with self.subTest(skill=name):
                        loaded = json.loads(skill_view(name, preprocess=False))
                        self.assertTrue(loaded.get("success"), loaded)
                        loaded_reference = json.loads(skill_view(
                            name, file_path="references/nested/usage.md", preprocess=False,
                        ))
                        self.assertTrue(loaded_reference.get("success"), loaded_reference)
                        self.assertEqual(loaded_reference["content"], content)
                managed = json.loads(skill_view("managed-guide", preprocess=False))
                self.assertTrue(managed.get("success"), managed)
                self.assertIn("Managed copy.", managed["content"])

                # A whole-skill link must retain Hermes's own escape protection.
                outside = self.root / "outside-reference.md"
                outside.write_text("Must remain inaccessible from this skill.\n")
                escape = skill_dir / "references/escape.md"
                escape.symlink_to(outside)
                escaped = json.loads(skill_view(
                    "projected-reader-alias", file_path="references/escape.md", preprocess=False,
                ))
                self.assertFalse(escaped.get("success"), escaped)
                escape.unlink()

                (partial / "references/nested/usage.md").write_text("Parent reference version two.\n")
                prepare()
                clear_skills_cache()
                refreshed = json.loads(skill_view(
                    "parent-reader-alias", file_path="references/nested/usage.md", preprocess=False,
                ))
                self.assertTrue(refreshed.get("success"), refreshed)
                self.assertEqual(refreshed["content"], "Parent reference version two.\n")
                prepare()
                traversal = json.loads(skill_view(
                    "projected-reader-alias",
                    file_path="../managed-skills/managed-guide/SKILL.md",
                    preprocess=False,
                ))
                self.assertFalse(traversal.get("success"), traversal)
            finally:
                clear_skills_cache()

    def test_hermes_terminal_runs_ego_from_launchd_path_without_opening_browser(self):
        import model_tools
        from hermes_cli.tools_config import _get_platform_tools
        definition = plistlib.loads(self.launchd_plist.read_bytes())
        launchd_path = definition["EnvironmentVariables"]["PATH"]
        path_entries = launchd_path.split(os.pathsep)
        expected_omp = Path(self.expected_command)
        self.assertIn(str(expected_omp.parent), path_entries)
        resolved_omp = shutil.which("omp", path=launchd_path)
        self.assertIsNotNone(resolved_omp)
        self.assertEqual(Path(resolved_omp).resolve(), expected_omp.resolve())
        self.assertIn(str(self.expected_ego_command.parent), path_entries)
        resolved_ego = shutil.which("ego-browser", path=launchd_path)
        self.assertIsNotNone(resolved_ego)
        self.assertEqual(Path(resolved_ego).resolve(), self.expected_ego_command.resolve())

        with patch.dict(os.environ, {
            "PATH": launchd_path,
            "TMPDIR": str(self.root),
            "EGO_LITE_APP": str(self.ego_fixture_app),
            "HERMES_GATEWAY_SESSION": "1",
        }):
            response = json.loads(model_tools.handle_function_call(
                "terminal",
                {"command": "ego-browser skill", "workdir": str(self.root), "timeout": 30},
                task_id="isolated-ego-terminal",
                enabled_toolsets=sorted(_get_platform_tools(self.config, "slack")),
            ))
        self.assertEqual(response["exit_code"], 0, response)
        self.assertEqual(
            json.loads(response["output"]), {"fixture_argv": ["skill"], "tmpdir": str(self.root)},
        )

        # Explicit missing app keeps this deterministic even on a host with Ego installed.
        missing = subprocess.run(
            ["ego-browser", "skill"],
            env={
                "HOME": str(self.root),
                "PATH": launchd_path,
                "TMPDIR": str(self.root),
                "EGO_LITE_APP": str(self.missing_ego_app),
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(missing.returncode, 127)
        self.assertEqual(missing.stdout, "")
        self.assertIn("Install the official Ego Lite app", missing.stderr)
        self.assertIn("EGO_LITE_APP", missing.stderr)
        self.assertFalse(self.missing_ego_app.exists())

    def test_launchd_cli_uses_composed_runtime_and_default_profile(self):
        from importlib import import_module, metadata

        definition = plistlib.loads(self.launchd_plist.read_bytes())
        launchd_command = _launchd_command_from_definition(definition)
        host_executable, hermes_executable = launchd_command[:2]

        cli_home = self.root / "cli-default-home"
        cli_home.mkdir()
        worker_home = cli_home / ".hermes/profiles/omp-worker"
        worker_home.mkdir(parents=True)
        worker_sentinel = worker_home / "profile-sentinel"
        worker_sentinel.write_text("worker profile\n")

        parent_modules = {
            name: str(Path(import_module(name).__file__).resolve())
            for name in ("hermes_cli", "providers", "hermes_omp_acp")
        }
        parent_executable = str(Path(sys.executable).resolve())
        parent_provider_version = metadata.version("hermes-omp-acp")
        parent_acp_version = metadata.version("agent-client-protocol")

        probe_dir = self.root / "cli-probe"
        probe_dir.mkdir()
        probe_result = self.root / "cli-runtime.json"
        (probe_dir / "sitecustomize.py").write_text(
            """\
import atexit
import json
import os
import sys
from importlib import metadata
from pathlib import Path
from runpy import run_path

_initial_hermes_home = os.environ.get("HERMES_HOME")
_probe_path = os.environ.get("HERMES_CLI_RUNTIME_PROBE")
_result = {"initial_hermes_home": _initial_hermes_home}
_home_resolver = None

try:
    import acp
    import hermes_cli
    import hermes_omp_acp
    import providers
    from hermes_constants import get_hermes_home
    from plugins.platforms.discord import adapter as discord_adapter
    from plugins.platforms.slack import adapter as slack_adapter
    from plugins.platforms.telegram import adapter as telegram_adapter

    runtime_check = run_path(os.environ["HERMES_RUNTIME_CHECK_SCRIPT"])
    runtime_check["check_provider_dependencies"]()
    _home_resolver = get_hermes_home
    _result.update({
        "executable": str(Path(sys.executable).resolve()),
        "modules": {
            "hermes_cli": str(Path(hermes_cli.__file__).resolve()),
            "providers": str(Path(providers.__file__).resolve()),
            "hermes_omp_acp": str(Path(hermes_omp_acp.__file__).resolve()),
        },
        "provider_version": metadata.version("hermes-omp-acp"),
        "acp_version": metadata.version("agent-client-protocol"),
        "messaging": {
            "discord": discord_adapter.DISCORD_AVAILABLE,
            "slack": slack_adapter.SLACK_AVAILABLE,
            "telegram": telegram_adapter.TELEGRAM_AVAILABLE,
        },
    })
except BaseException as error:
    _result["error"] = f"{type(error).__name__}: {error}"

def _record_runtime():
    if _home_resolver is not None:
        try:
            _result["hermes_home"] = str(_home_resolver())
        except BaseException as error:
            _result["home_error"] = f"{type(error).__name__}: {error}"
    if _probe_path:
        with open(_probe_path, "w", encoding="utf-8") as output:
            json.dump(_result, output)

atexit.register(_record_runtime)
"""
        )

        cli_env = {
            "HOME": str(cli_home),
            "HERMES_REAL_HOME": str(cli_home),
            # This offline probe must not spawn the default-plugin installer,
            # which can outlive --help and write into the fixture during cleanup.
            "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "PATH": definition["EnvironmentVariables"]["PATH"],
            "PYTHONPATH": str(probe_dir),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": str(self.root),
            "HERMES_CLI_RUNTIME_PROBE": str(probe_result),
            "HERMES_RUNTIME_CHECK_SCRIPT": str(Path(__file__).resolve()),
        }
        result = subprocess.run(
            [host_executable, hermes_executable, "--help"],
            cwd=cli_home,
            env=cli_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(probe_result.is_file(), result.stdout + result.stderr)
        runtime = json.loads(probe_result.read_text())
        self.assertNotIn("error", runtime, runtime)
        self.assertNotIn("home_error", runtime, runtime)

        default_home = cli_home / ".hermes"
        self.assertIsNone(runtime["initial_hermes_home"])
        self.assertEqual(Path(runtime["hermes_home"]), default_home)
        self.assertNotEqual(Path(runtime["hermes_home"]), worker_home)
        self.assertEqual(worker_sentinel.read_text(), "worker profile\n")

        self.assertEqual(Path(runtime["executable"]).resolve(), Path(parent_executable))
        self.assertEqual(runtime["modules"], parent_modules)
        self.assertEqual(runtime["provider_version"], parent_provider_version)
        self.assertEqual(runtime["acp_version"], parent_acp_version)
        self.assertEqual(
            runtime["messaging"],
            {"discord": True, "slack": True, "telegram": True},
        )

    def test_omp_read_discovers_official_ego_skill_from_launchd_path(self):
        definition = plistlib.loads(self.launchd_plist.read_bytes())
        launchd_path = definition["EnvironmentVariables"]["PATH"]
        home = self.root / "omp-skill-discovery-home"
        agent_dir = home / ".omp" / "agent"
        skill_link = agent_dir / "skills" / "ego-browser"
        skill_link.parent.mkdir(parents=True)
        skill_link.symlink_to(self.expected_ego_skill, target_is_directory=True)

        result = subprocess.run(
            ["omp", "read", "skill://ego-browser"],
            cwd=home,
            env={
                "HOME": str(home),
                "PATH": launchd_path,
                "TMPDIR": str(home),
                "PI_CODING_AGENT_DIR": str(agent_dir),
                "PI_CONFIG_FILES": "",
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn((self.expected_ego_skill / "SKILL.md").read_text(), result.stdout)

    def test_home_manager_agent_is_outside_upstream_service_ownership(self):
        from hermes_cli import gateway

        self.assertTrue(self.launchd_plist.is_file())
        self.assertEqual(self.launchd_plist.parent.name, "LaunchAgents")
        self.assertEqual(self.launchd_plist.name, "org.nixos.hermes.gateway-omp-worker.plist")
        activation_package = self.launchd_plist.parent.parent
        self.assertTrue((activation_package / "activate").is_file())

        definition = plistlib.loads(self.launchd_plist.read_bytes())
        label = "org.nixos.hermes.gateway-omp-worker"
        self.assertEqual(definition.get("Label"), label)
        launchd_command = _launchd_command_from_definition(definition)
        self.assertEqual(
            launchd_command[2:],
            ["--profile", "omp-worker", "gateway", "run", "--external-supervisor"],
        )

        host_executable, hermes_executable = launchd_command[:2]
        gateway_app = Path(host_executable).parents[2]
        self.assertEqual(gateway_app.name, "Hermes Gateway (omp-worker).app")
        bundle = plistlib.loads((gateway_app / "Contents/Info.plist").read_bytes())
        self.assertEqual(bundle.get("CFBundleIdentifier"), "org.nixos.hermes.gateway.omp-worker")
        self.assertEqual(bundle.get("CFBundleExecutable"), "hermes-gateway-host")
        self.assertEqual(
            Path(host_executable).resolve(),
            (gateway_app / "Contents/MacOS" / bundle["CFBundleExecutable"]).resolve(),
        )

        official_hermes = shutil.which("hermes", path=definition["EnvironmentVariables"]["PATH"])
        self.assertIsNotNone(official_hermes)
        self.assertEqual(Path(hermes_executable).resolve(), Path(official_hermes).resolve())

        profile_home = Path(definition["EnvironmentVariables"]["HERMES_HOME"])
        self.assertEqual(profile_home.parts[-3:], (".hermes", "profiles", "omp-worker"))
        self.assertEqual(definition.get("KeepAlive"), {"SuccessfulExit": False})
        self.assertEqual(definition.get("ThrottleInterval"), 30)

        canonical_plist = self.root / "Library/LaunchAgents/ai.hermes.gateway-omp-worker.plist"
        self.assertEqual(gateway.get_launchd_label(), "ai.hermes.gateway-omp-worker")

        launchctl_calls = []

        def launchctl(command, **_kwargs):
            command = list(command)
            launchctl_calls.append(command)
            if command[:2] == ["launchctl", "print"]:
                self.assertEqual(command[2].rsplit("/", 1)[-1], "ai.hermes.gateway-omp-worker")
                return subprocess.CompletedProcess(command, 113, stdout="", stderr="service not found")
            if command == ["launchctl", "list"]:
                return subprocess.CompletedProcess(
                    command, 0, stdout=f"58321\t0\t{label}\n", stderr=""
                )
            self.fail(f"unexpected launchctl query: {command}")

        with (
            patch.object(gateway, "supports_systemd_services", return_value=False),
            patch.object(gateway, "is_macos", return_value=True),
            patch.object(gateway, "get_launchd_plist_path", return_value=canonical_plist),
            patch.object(gateway, "launchd_gateway_labels_for_install", return_value=[]),
            patch.object(gateway.subprocess, "run", side_effect=launchctl),
        ):
            self.assertIsNone(gateway._installed_service_kind_for(lambda: False))
            self.assertEqual(gateway._get_service_pids(all_profiles=True), set())

        self.assertFalse(any(command[1] in {"bootstrap", "bootout", "kickstart"} for command in launchctl_calls))

    def test_nix_owned_profile_passes_real_gateway_startup_guard(self):
        definition = plistlib.loads(self.launchd_plist.read_bytes())
        hermes_cli_args = _hermes_cli_args_from_definition(definition)
        probe = (
            f"import sys; sys.argv = {['hermes', *hermes_cli_args]!r}; "
            "import hermes_cli.main; "
            "from hermes_cli.gateway import _attach_to_host_gateway_or_guard; "
            "_attach_to_host_gateway_or_guard()"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            env={
                **os.environ,
                "HOME": str(self.root),
                "HERMES_HOME": str(self.home),
                "HERMES_REAL_HOME": str(self.root),
                "XPC_SERVICE_NAME": definition["Label"],
            },
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_profile_override_and_external_supervisor_restart(self):
        from types import SimpleNamespace

        from gateway import control_socket
        from hermes_cli import gateway

        definition = plistlib.loads(self.launchd_plist.read_bytes())
        hermes_cli_args = _hermes_cli_args_from_definition(definition)
        argv = ["hermes", *hermes_cli_args]
        probe_env = os.environ.copy()
        probe_env.update(
            HOME=str(self.root),
            HERMES_HOME=str(self.home),
            HERMES_REAL_HOME=str(self.root),
        )
        probe = (
            f"import os, sys; sys.argv = {argv!r}; "
            "import hermes_cli.main; "
            "print('RESOLVED_HERMES_HOME=' + os.environ['HERMES_HOME'])"
        )
        profile_probe = subprocess.run(
            [sys.executable, "-c", probe],
            env=probe_env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        self.assertEqual(profile_probe.returncode, 0, profile_probe.stderr)
        resolved = next(
            line.partition("=")[2]
            for line in profile_probe.stdout.splitlines()
            if line.startswith("RESOLVED_HERMES_HOME=")
        )
        self.assertEqual(Path(resolved), self.home)

        supervised_pid = 58321
        previous_argv = sys.argv
        marker_names = (
            "INVOCATION_ID",
            "XPC_SERVICE_NAME",
            "LAUNCHD_SOCKET",
            "HERMES_LAUNCHD_LABEL",
            "HERMES_DESKTOP_MANAGED",
            "HERMES_S6_SUPERVISED_CHILD",
            "HERMES_GATEWAY_EXTERNAL_SUPERVISOR",
        )
        cleared_markers = {name: "" for name in marker_names}

        try:
            with patch.dict(os.environ, cleared_markers):
                sys.argv = argv
                run_args = SimpleNamespace(
                    external_supervisor="--external-supervisor" in argv,
                    verbose=0,
                    quiet=False,
                    replace=False,
                    force=False,
                    idle_exit=False,
                )
                with (
                    patch.object(gateway, "_maybe_redirect_run_to_s6_supervision", return_value=False),
                    patch.object(gateway, "run_gateway"),
                ):
                    gateway._cmd_run(run_args)
                self.assertEqual(os.environ["HERMES_GATEWAY_EXTERNAL_SUPERVISOR"], "1")
                self.assertEqual(control_socket._detect_supervisor(), "external")

                from gateway import status

                with (
                    patch.object(
                        status,
                        "_build_pid_record",
                        return_value={
                            "kind": "gateway",
                            "pid": supervised_pid,
                            "start_time": 1.0,
                            "hermes_home": str(self.home),
                        },
                    ),
                    patch.object(status, "_get_code_identity_fields", return_value={}),
                    patch.object(status, "_profile_label_for_home", return_value="omp-worker"),
                    patch.object(status, "read_runtime_status", return_value=None),
                ):
                    identity = control_socket.build_identify_payload()
                self.assertEqual(identity["launch_supervisor"], "external")
                with (
                    patch.object(gateway, "_capture_gateway_argv", return_value=argv),
                    patch.object(
                        gateway,
                        "launch_detached_profile_gateway_restart",
                        side_effect=AssertionError("external supervisor owns update restart"),
                    ),
                    patch.object(
                        gateway,
                        "launch_detached_gateway_restart_by_cmdline",
                        side_effect=AssertionError("external supervisor owns update restart"),
                    ),
                ):
                    self.assertEqual(
                        gateway._prepare_profile_gateway_update_restart("omp-worker", supervised_pid),
                        "external-supervisor",
                    )
        finally:
            sys.argv = previous_argv

    def test_supervised_restart_exit_remains_retryable_under_launchd(self):
        from types import SimpleNamespace

        from gateway.restart import map_fatal_config_exit_for_launchd
        from gateway.run_shutdown import _resolve_gateway_exit_verdict

        runner = SimpleNamespace(
            should_exit_with_failure=False,
            exit_reason=None,
            exit_code=None,
            _restart_via_service=True,
        )
        with self.assertRaises(SystemExit) as failure:
            _resolve_gateway_exit_verdict(runner, signal_initiated_shutdown=False)
        self.assertEqual(failure.exception.code, 75)
        self.assertEqual(map_fatal_config_exit_for_launchd(75), 75)
        self.assertEqual(map_fatal_config_exit_for_launchd(78), 0)

    def test_provider_auth_snapshot_without_cache_expiry(self):
        from hermes_cli.auth import PROVIDER_REGISTRY
        self.assertIn("omp-acp", PROVIDER_REGISTRY)

    def test_provider_timeout_policy(self):
        from hermes_cli.timeouts import get_provider_request_timeout, get_provider_stale_timeout
        self.assertEqual(get_provider_stale_timeout("omp-acp", "openai-codex/gpt-6.1-sol"), 1800)
        self.assertIsNone(get_provider_request_timeout("omp-acp"))
        self.assertIsNone(get_provider_stale_timeout("openai-codex"))

    def test_native_mcp_policy_uses_exact_offline_allowlists(self):
        from types import SimpleNamespace

        import model_tools
        from tools.mcp import register_mcp_servers
        from tools.mcp.transport import _interpolate_env_vars
        from tools.toolsets import _get_platform_tools

        expected_native_tools = {
            "notion": (
                "notion-search",
                "notion-fetch",
                "notion-get-self",
                "notion-get-tool-access",
                "notion-query-data-sources",
                "notion-get-comments",
                "notion-create-pages",
                "notion-update-page",
                "notion-update-data-source",
                "notion-get-async-task",
            ),
            "github": (
                "get_me",
                "search_repositories",
                "list_pull_requests",
                "search_pull_requests",
                "pull_request_read",
                "actions_list",
                "actions_get",
                "get_job_logs",
            ),
            "github_sha1_bot": (
                "pull_request_read",
                "pull_request_review_write",
                "add_comment_to_pending_review",
            ),
            "context7": ("resolve-library-id", "query-docs"),
            "atlassian": (
                "atlassianUserInfo",
                "getAccessibleAtlassianResources",
                "getJiraIssue",
                "searchJiraIssuesUsingJql",
                "getConfluenceContent",
                "searchConfluence",
            ),
        }
        expected_registered_tools = {
            "notion": {
                "mcp__notion__notion_search",
                "mcp__notion__notion_fetch",
                "mcp__notion__notion_get_self",
                "mcp__notion__notion_get_tool_access",
                "mcp__notion__notion_query_data_sources",
                "mcp__notion__notion_get_comments",
                "mcp__notion__notion_create_pages",
                "mcp__notion__notion_update_page",
                "mcp__notion__notion_update_data_source",
                "mcp__notion__notion_get_async_task",
            },
            "github": {
                "mcp__github__get_me",
                "mcp__github__search_repositories",
                "mcp__github__list_pull_requests",
                "mcp__github__search_pull_requests",
                "mcp__github__pull_request_read",
                "mcp__github__actions_list",
                "mcp__github__actions_get",
                "mcp__github__get_job_logs",
            },
            "github_sha1_bot": {
                "mcp__github_sha1_bot__pull_request_read",
                "mcp__github_sha1_bot__pull_request_review_write",
                "mcp__github_sha1_bot__add_comment_to_pending_review",
            },
            "context7": {
                "mcp__context7__resolve_library_id",
                "mcp__context7__query_docs",
            },
            "atlassian": {
                "mcp__atlassian__atlassianUserInfo",
                "mcp__atlassian__getAccessibleAtlassianResources",
                "mcp__atlassian__getJiraIssue",
                "mcp__atlassian__searchJiraIssuesUsingJql",
                "mcp__atlassian__getConfluenceContent",
                "mcp__atlassian__searchConfluence",
            },
        }
        # Fixed vendor-discovery fixtures, deliberately separate from both
        # configured includes and expected registry names.
        discovered_tools = {
            "notion": (
                "notion-search",
                "notion-fetch",
                "notion-get-self",
                "notion-get-tool-access",
                "notion-query-data-sources",
                "notion-get-comments",
                "notion-create-pages",
                "notion-update-page",
                "notion-update-data-source",
                "notion-get-async-task",
                "notion-delete-pages",
                "notion-delete-databases",
                "notion-move-pages",
                "notion-create-comment",
                "search_people",
            ),
            "github": (
                "get_me",
                "search_repositories",
                "list_pull_requests",
                "search_pull_requests",
                "pull_request_read",
                "actions_list",
                "actions_get",
                "get_job_logs",
                "create_issue",
                "search_commits",
            ),
            "github_sha1_bot": (
                "pull_request_read",
                "pull_request_review_write",
                "add_comment_to_pending_review",
                "merge_pull_request",
                "create_pull_request",
                "push_files",
            ),
            "context7": ("resolve-library-id", "query-docs"),
            "atlassian": (
                "atlassianUserInfo",
                "getAccessibleAtlassianResources",
                "getJiraIssue",
                "searchJiraIssuesUsingJql",
                "getConfluenceContent",
                "searchConfluence",
                "executeWrite",
                "executeDestructive",
            ),
        }
        excluded_mutation_tools = {
            "notion": {
                "notion-delete-pages",
                "notion-delete-databases",
                "notion-move-pages",
                "notion-create-comment",
            },
            "github": {"create_issue"},
            "github_sha1_bot": {"merge_pull_request", "create_pull_request", "push_files"},
            "atlassian": {"executeWrite", "executeDestructive"},
        }
        excluded_registered_tools = {
            "notion": {
                "mcp__notion__notion_delete_pages",
                "mcp__notion__notion_delete_databases",
                "mcp__notion__notion_move_pages",
                "mcp__notion__notion_create_comment",
            },
            "github": {"mcp__github__create_issue"},
            "github_sha1_bot": {
                "mcp__github_sha1_bot__merge_pull_request",
                "mcp__github_sha1_bot__create_pull_request",
                "mcp__github_sha1_bot__push_files",
            },
            "atlassian": {
                "mcp__atlassian__executeWrite",
                "mcp__atlassian__executeDestructive",
            },
        }
        for name, excluded in excluded_mutation_tools.items():
            self.assertTrue(excluded <= set(discovered_tools[name]))
        write_tools = {
            "notion-create-pages",
            "notion-update-page",
            "notion-update-data-source",
            "create_issue",
            "pull_request_review_write",
            "add_comment_to_pending_review",
            "merge_pull_request",
            "create_pull_request",
            "push_files",
            "executeWrite",
            "executeDestructive",
        }
        for name, excluded in excluded_registered_tools.items():
            self.assertTrue(excluded.isdisjoint(set(expected_registered_tools[name])))

        servers = self.config["mcp_servers"]
        self.assertEqual(set(servers), set(expected_native_tools))
        notion = servers["notion"]
        github = servers["github"]
        context7 = servers["context7"]
        atlassian = servers["atlassian"]
        self.assertEqual(notion["url"], "https://mcp.notion.com/mcp")
        self.assertEqual(notion["auth"], "oauth")
        self.assertEqual(github["url"], "https://api.githubcopilot.com/mcp/")
        self.assertEqual(github.get("protocol"), "stateless")
        self.assertEqual(context7["url"], "https://mcp.context7.com/mcp")
        self.assertEqual(atlassian["auth"], "oauth")
        for name, server_config in servers.items():
            self.assertCountEqual(
                server_config["tools"]["include"], expected_native_tools[name]
            )
            self.assertEqual(server_config["tools"]["resources"], name == "notion")
            self.assertFalse(server_config["tools"]["prompts"])

        github_headers = github["headers"]
        authorization = github_headers["Authorization"]
        self.assertEqual(authorization, "Bearer ${HERMES_GITHUB_TOKEN}")
        self.assertEqual(github_headers["X-MCP-Readonly"], "true")
        self.assertEqual(
            github_headers["X-MCP-Toolsets"], "context,repos,pull_requests,actions"
        )
        with patch("agent.secret_scope.get_secret", return_value="synthetic-mcp-token"):
            self.assertEqual(
                _interpolate_env_vars(authorization), "Bearer synthetic-mcp-token"
            )

        github_bot = servers["github_sha1_bot"]
        self.assertEqual(github_bot["trust"], "untrusted")
        credentials = {
            "GITHUB_APP_ID": "123",
            "GITHUB_APP_INSTALLATION_ID": "456",
            "GITHUB_APP_PRIVATE_KEY_PATH": "/private/fixture.pem",
        }
        with patch("agent.secret_scope.get_secret", side_effect=credentials.get):
            args = iter(_interpolate_env_vars(github_bot["args"]))
            self.assertEqual(next(args), "stdio")
            options = dict(zip(args, args, strict=True))
        self.assertEqual(
            options,
            {
                "--app-id": "123",
                "--app-installation-id": "456",
                "--app-private-key-path": "/private/fixture.pem",
                "--tools": ",".join(expected_native_tools["github_sha1_bot"]),
            },
        )

        fake_servers = {}
        for name, tool_names in discovered_tools.items():
            fake_servers[name] = SimpleNamespace(
                name=name,
                tool_timeout=30,
                session=SimpleNamespace(),
                initialize_result=SimpleNamespace(
                    capabilities=SimpleNamespace(resources=object(), prompts=object())
                ),
                _tools=[
                    SimpleNamespace(
                        name=tool,
                        description="Synthetic offline discovery fixture",
                        input_schema={"type": "object", "properties": {}},
                        annotations={"readOnlyHint": tool not in write_tools},
                    )
                    for tool in tool_names
                ],
            )

        allowed_resource_tools = {
            "mcp__notion__list_resources",
            "mcp__notion__read_resource",
        }
        expected_mcp_tools = set().union(*expected_registered_tools.values())
        expected_mcp_tools |= allowed_resource_tools
        # Replace only the network connection; Hermes still adopts each server
        # and applies its own registration policy to the discovered tools.
        with patch(
            "tools.mcp.manager._connect_server",
            side_effect=lambda name, config: fake_servers[name],
        ) as connect:
            registered = set(register_mcp_servers(servers))
        self.assertCountEqual(
            [call.args[0] for call in connect.await_args_list], servers
        )
        for name, excluded in excluded_registered_tools.items():
            self.assertTrue(
                excluded.isdisjoint(registered), f"{name} exposed a mutation tool"
            )
        self.assertEqual(registered, expected_mcp_tools)

        selection_config = {
            **self.config,
            "mcp_servers": {**servers, "user-local": {"command": "not-invoked"}},
        }
        for platform in ("cli", "slack"):
            with self.subTest(platform=platform):
                selected = _get_platform_tools(selection_config, platform)
                self.assertTrue({"delegation", *servers} <= selected)
                self.assertNotIn("user-local", selected)
                session_env = {
                    "HERMES_GATEWAY_SESSION": "1" if platform == "slack" else "0",
                    "HERMES_INTERACTIVE": "1" if platform == "cli" else "0",
                }
                with patch.dict(os.environ, session_env):
                    definitions = model_tools.get_tool_definitions(
                        enabled_toolsets=sorted(selected),
                        quiet_mode=True,
                        skip_tool_search_assembly=True,
                    )
                exposed = {tool["function"]["name"] for tool in definitions}
                exposed_mcp_tools = {
                    tool for tool in exposed if tool.startswith("mcp__")
                }
                self.assertEqual(exposed_mcp_tools, expected_mcp_tools)
                self.assertIn("delegate_task", exposed)


    def check_platform_tools(self, config, platform):
        import model_tools
        from hermes_cli.tools_config import _get_platform_tools
        # Match the platform's live session; cron is unavailable in batch mode.
        session_env = {
            "HERMES_GATEWAY_SESSION": "1" if platform == "slack" else "0",
            "HERMES_INTERACTIVE": "1" if platform == "cli" else "0",
        }
        # Inspect the raw catalog: tool-search assembly may defer schemas from
        # the initially visible list without removing their availability.
        with patch.dict(os.environ, session_env):
            definitions = model_tools.get_tool_definitions(
                enabled_toolsets=sorted(_get_platform_tools(config, platform)),
                quiet_mode=False, skip_tool_search_assembly=True,
            )
        functions = {tool["function"]["name"]: tool["function"] for tool in definitions}
        required = {
            "delegate_task", "cronjob_manage", "session_search", "memory",
            "skills_list", "skill_view", "skill_manage", "terminal", "process_manage",
            "github_identity", "github_review_pr",
        }
        self.assertFalse(
            required - functions.keys(),
            f"{platform} raw tools missing: {sorted(required - functions.keys())}",
        )
        retired = {"omp_task", "omp_status", "omp_cancel", "agent_desktop", "ego_browser", "computer_use"}
        self.assertFalse(retired & functions.keys())
        properties = functions["delegate_task"]["parameters"]["properties"]["tasks"]["items"]["properties"]
        self.assertEqual(properties.get("option", {}).get("enum"), ["fast", "deep", "omp"])
        selected = _get_platform_tools(config, platform)
        self.assertTrue({"agent_desktop", "ego_browser", "computer_use"}.isdisjoint(selected))

    def test_platform_coordinator_raw_tools(self):
        for platform in ("slack", "cli"):
            with self.subTest(platform=platform):
                self.check_platform_tools(self.config, platform)

    def test_generated_config_migrates_worker_approval_policy_and_preserves_local_values(self):
        self.assertEqual(self.config["approvals"]["mode"], "manual")
        self.assertEqual(self.config["approvals"]["cron_mode"], "approve")
        self.assertEqual(self.config["approvals"]["single_query_mode"], "deny")
        self.assertEqual(self.config["approvals"]["unattended_mode"], "deny")
        self.assertEqual(self.config["approvals"]["discord_prompt_timeout"], 45)
        self.assertEqual(self.config["command_allowlist"], ["git status --short"])
        self.assertEqual(
            self.config["synthetic_local_api_key"],
            "synthetic-runtime-merge-credential",
        )

    def test_execute_code_guard_uses_worker_cron_approval_policy(self):
        from tools import approval, approval_context

        self.assertEqual(self.config["approvals"]["cron_mode"], "approve")
        with (
            patch.dict(os.environ, {"HERMES_CRON_SESSION": "1", "HERMES_SINGLE_QUERY_SESSION": ""}),
            patch.object(approval, "_yolo_active", return_value=False),
        ):
            worker_result = approval.check_execute_code_guard(
                "raise RuntimeError('the guard must not execute this code')",
                "local",
            )
            self.assertTrue(worker_result["approved"], worker_result)
            with patch.object(approval_context, "_get_cron_approval_mode", return_value="deny"):
                isolated_deny_result = approval.check_execute_code_guard(
                    "raise RuntimeError('the guard must not execute this code')",
                    "local",
                )
        self.assertFalse(isolated_deny_result["approved"], isolated_deny_result)
        self.assertEqual(isolated_deny_result["pattern_key"], "execute_code")

    def test_retired_cli_adapters_are_not_configured_or_registered(self):
        from tools.registry import registry

        for plugin, tool in (("ego-browser", "ego_browser"), ("agent-desktop", "agent_desktop")):
            with self.subTest(plugin=plugin):
                self.assertNotIn(plugin, self.config["plugins"]["enabled"])
                self.assertNotIn(plugin, self.config["plugins"]["entries"])
                self.assertIsNone(registry.get_entry(tool))

    def test_hermes_terminal_runs_pinned_agent_desktop_without_operating_apps(self):
        import model_tools
        from hermes_cli.tools_config import _get_platform_tools

        definition = plistlib.loads(self.launchd_plist.read_bytes())
        launchd_path = definition["EnvironmentVariables"]["PATH"]
        resolved = shutil.which("agent-desktop", path=launchd_path)
        self.assertIsNotNone(resolved)
        self.assertEqual(Path(resolved).resolve(), self.expected_agent_desktop_command.resolve())

        # The JSON `version` subcommand starts a command host whose UNIX socket
        # can exceed macOS's path limit under the build sandbox's fixture home.
        # `--version` checks the same pinned CLI without starting that host.

        with patch.dict(os.environ, {
            "PATH": launchd_path,
            "TMPDIR": str(self.root),
            "HERMES_GATEWAY_SESSION": "1",
        }):
            response = json.loads(model_tools.handle_function_call(
                "terminal",
                {"command": "agent-desktop --version", "workdir": str(self.root), "timeout": 30},
                task_id="isolated-agent-desktop-terminal",
                enabled_toolsets=sorted(_get_platform_tools(self.config, "slack")),
            ))
        self.assertEqual(response["exit_code"], 0, response)
        self.assertRegex(response["output"].strip(), r"^agent-desktop \d+\.\d+\.\d+")

    def test_direct_openai_routes(self):
        from agent.delegation_registry import backend_status
        backend, error = backend_status("model_map")
        self.assertFalse(error)
        self.assertIsNotNone(backend)
        delegation = self.config["delegation"]
        self.assertEqual(delegation["backend"], "model_map")
        for name in ("fast", "deep"):
            with self.subTest(route=name):
                route = backend.route_task({"option": name}, delegation)
                self.assertEqual(route.get("provider"), "openai-codex")
                self.assertFalse(route.get("base_url"))

    def resolve_omp(self, config):
        from agent.subagents.routes import resolve_task_routes
        from agent.delegation_registry import backend_status
        backend, error = backend_status("model_map")
        self.assertFalse(error)
        self.assertIsNotNone(backend)
        route = backend.route_task({"option": "omp"}, config["delegation"])
        self.assertEqual(route.get("provider"), "omp-acp", "omp must use omp-acp")
        routes, error = resolve_task_routes(
            [{"goal": "Search current primary sources", "option": "omp"},
             {"goal": "Refuse the removed coder route", "option": "coder"}],
            config["delegation"], None,
        )
        self.assertFalse(error)
        self.assertEqual(len(routes), 2)
        self.assertFalse(routes[0].error, str(routes[0].error))
        self.assertTrue(routes[1].error, "The removed coder option must be refused")
        omp = routes[0]
        credentials = omp.creds
        self.assertEqual(omp.backend, "model_map")
        self.assertEqual(credentials.get("provider"), "omp-acp", "omp must use omp-acp")
        self.assertEqual(credentials.get("model"), omp.routing_cfg["model"])
        command = credentials.get("command")
        self.assertTrue(command, "omp lost its packaged OMP executable")
        self.assertEqual(Path(command).resolve(), Path(self.expected_command).resolve())
        self.assertTrue(os.access(command, os.X_OK))
        settings = config["plugins"]["entries"]["omp-acp-provider"]["settings"]
        self.assertEqual(credentials.get("args"), settings["args"])
        return credentials

    def test_omp_dispatch_and_removed_coder_refusal(self):
        self.resolve_omp(self.config)

    def test_wrong_omp_provider_is_rejected(self):
        config = copy.deepcopy(self.config)
        options = config["delegation"]["backends"]["model_map"]["options"]
        next(option for option in options if option["name"] == "omp")["provider"] = "openai-codex"
        with self.assertRaisesRegex(AssertionError, "omp must use omp-acp"):
            self.resolve_omp(config)

    def test_native_acp_capacity_retries(self):
        from providers import get_provider_profile
        credentials = self.resolve_omp(self.config)
        check_acp_retries(get_provider_profile("omp-acp"), credentials["command"], credentials["args"], self.root)


if __name__ == "__main__":
    INPUTS = sys.argv[1:]
    if len(INPUTS) != 9:
        raise SystemExit(
            "usage: test_packaged_runtime.py CONFIG PROVIDER DELEGATION VERSION OMP LAUNCHD_PLIST "
            "AGENT_DESKTOP_EXECUTABLE EGO_SHARE_ROOT OMP_SKILL_SOURCE"
        )
    unittest.main(argv=[sys.argv[0]], verbosity=2)
