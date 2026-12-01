"""Exercise the OMP wiki extension against a loopback model and disposable vaults."""

import json
import os
from pathlib import Path
import pty
from queue import Queue
import subprocess
import tempfile
from threading import Thread
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


EXTENSION = Path(__file__).resolve().parents[2] / "home/.omp/agent/extensions/agent-wiki.ts"
MATCH = "Project-only quartz finding"
OTHER = "Another project's quartz finding"


class AgentWikiTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.requests = Queue()
        requests = self.requests

        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.put(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                frame = {"id": "test", "object": "chat.completion.chunk", "created": 1,
                         "model": "fixture", "choices": [{"index": 0, "delta": {"content": "OK"},
                                                          "finish_reason": "stop"}]}
                data = f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Endpoint))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.agent_dir = self.root / ".omp/agent"
        self.agent_dir.mkdir(parents=True)
        (self.agent_dir / "models.yml").write_text(json.dumps({"providers": {"fixture": {
            "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
            "api": "openai-completions", "apiKey": "WIKI_TEST_KEY",
            "models": [{"id": "fixture", "name": "Fixture", "reasoning": False,
                        "contextWindow": 32768, "maxTokens": 1024}],
        }}}))
        (self.agent_dir / "config.yml").write_text(json.dumps({
            "mcp": {"enableProjectConfig": False}, "retry": {"maxRetries": 0, "modelFallback": False},
        }))
        self.vault = self.root / "agent vault"
        for project, title in (("chosen", MATCH), ("other", OTHER)):
            folder = self.vault / "projects" / project
            folder.mkdir(parents=True)
            (folder / f"{project}.md").write_text(
                f'---\ntitle: "{title}"\nsummary: "quartz configuration rotates on reload"\n---\n'
            )
        (self.vault / ".manifest.json").write_text(json.dumps({"projects": {
            "chosen": {"source_repo": "github.com/example/checkout"},
            "other": {"source_repo": "github.com/another/checkout"},
        }}))
        config = self.root / ".config/obsidian-wiki"
        config.mkdir(parents=True)
        self.named = config / "config.agent-wiki"
        self.named.write_text(f'OBSIDIAN_VAULT_PATH="{self.vault}"\n')
        (config / "config").write_bytes(self.named.read_bytes())
        self.repo = self.root / "checkout"
        self.repo.mkdir()
        env = {"HOME": str(self.root), "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["/usr/bin/git", "init", "-q", str(self.repo)], check=True, env=env)
        self.git("remote", "add", "origin", "git@github.com:Example/Checkout.git")

    def git(self, *args):
        subprocess.run(["/usr/bin/git", "-C", str(self.repo), *args], check=True,
                       env={"HOME": str(self.root), "PATH": os.environ["PATH"]})

    def launch(self, *, enabled=True, mode="rpc-ui"):
        env = {"HOME": str(self.root), "PATH": os.environ["PATH"], "TERM": "xterm-256color",
               "PI_CODING_AGENT_DIR": str(self.agent_dir), "WIKI_TEST_KEY": "fixture",
               "AGENT_WIKI_AUTO": "1" if enabled else "0"}
        cmd = ["/run/current-system/sw/bin/omp", "--no-session", "--no-title", "--no-lsp",
               "--no-extensions", "-e", str(EXTENSION), "--model", "fixture/fixture"]
        if mode == "interactive":
            master, slave = pty.openpty()
            self.addCleanup(os.close, master)
            try:
                proc = subprocess.Popen(cmd + ["Review quartz configuration"], cwd=self.repo,
                                        env=env, stdin=slave, stdout=slave, stderr=slave)
            finally:
                os.close(slave)

            def drain():
                try:
                    while os.read(master, 8192):
                        pass
                except OSError:
                    pass

            Thread(target=drain, daemon=True).start()
        else:
            proc = subprocess.Popen(cmd + ["--mode", mode], cwd=self.repo, env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, bufsize=1)
            self.ends = Queue()

            def drain_rpc():
                for line in proc.stdout:
                    if line.startswith("{") and json.loads(line).get("type") == "agent_end":
                        self.ends.put(True)

            reader = Thread(target=drain_rpc, daemon=True)
            reader.start()
            self.addCleanup(proc.stdout.close)
            self.addCleanup(reader.join, 2)
        self.addCleanup(self.stop, proc)
        return proc

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=2)
        if proc.stdin:
            proc.stdin.close()

    def submit(self, proc, prompt="Review quartz configuration"):
        proc.stdin.write(json.dumps({"type": "prompt", "message": prompt}) + "\n")
        proc.stdin.flush()

    def payload(self):
        return json.dumps(self.requests.get(timeout=8), ensure_ascii=False)

    def test_rpc_binds_project_and_does_not_duplicate_on_follow_up(self):
        baseline = {p.relative_to(self.vault): p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}
        proc = self.launch()
        self.submit(proc)
        payload = self.payload()
        self.assertEqual(payload.count(MATCH), 1)
        self.assertNotIn(OTHER, payload)
        self.ends.get(timeout=8)
        self.submit(proc, "And on a second turn?")
        self.assertEqual(self.payload().count(MATCH), 1)
        self.assertEqual({p.relative_to(self.vault): p.read_bytes() for p in self.vault.rglob("*")
                          if p.is_file()}, baseline)

    def test_terminal_first_request_has_project_context(self):
        self.launch(mode="interactive")
        self.assertIn(MATCH, self.payload())

    def test_disabled_does_not_query(self):
        proc = self.launch(enabled=False)
        self.submit(proc)
        self.assertNotIn(MATCH, self.payload())

    def test_named_vault_missing_does_not_fall_back(self):
        self.named.unlink()
        (self.repo / ".env").write_text(f'OBSIDIAN_VAULT_PATH="{self.vault}"\n')
        proc = self.launch()
        self.submit(proc)
        self.assertNotIn(MATCH, self.payload())

    def test_malformed_manifest_does_not_block_the_request(self):
        (self.vault / ".manifest.json").write_text("not json")
        proc = self.launch()
        self.submit(proc)
        self.assertNotIn(MATCH, self.payload())

    def test_no_project_match_does_not_search_entire_vault(self):
        self.git("remote", "set-url", "origin", "https://github.com/unrelated/checkout.git")
        proc = self.launch()
        self.submit(proc)
        payload = self.payload()
        self.assertNotIn(MATCH, payload)
        self.assertNotIn(OTHER, payload)


if __name__ == "__main__":
    unittest.main()
