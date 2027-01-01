import copy
import json
import unittest

from dependency_report import collect_rows, render_body, render_title
from version_table import render_table


class DependencyReportTests(unittest.TestCase):
    def test_unslop_reports_unpacked_hash_and_revision_together(self):
        old = ('  unslopUiSource = pkgs.fetchFromGitHub {\n'
               '    owner = "heydamir";\n    repo = "unslop";\n'
               '    rev = "old-revision";\n    hash = "old-hash";\n  };\n')
        new = old.replace("old-revision", "new-revision").replace("old-hash", "new-hash")
        rows = self.report("modules/omp.nix", old, new)
        self.assertEqual(render_title(rows), "chore(deps): update unslop-ui")
        self.assertIn("hash: new-hash", rows[0]["next"])
        self.assertEqual(rows[0]["compare"], "https://github.com/heydamir/unslop/compare/old-revision...new-revision")

    def test_repository_moves_never_compare_revisions_in_the_wrong_repository(self):
        before = {"example": {"repository": "org/old", "revision": "old", "hash": "a"}}
        after = {"example": {"repository": "org/new", "revision": "new", "hash": "b"}}
        self.assertIsNone(self.report("modules/tern-plugins.json", before, after)[0]["compare"])
        old = {"root": "root", "nodes": {
            "root": {"inputs": {"tool": "tool"}},
            "tool": {"locked": {"type": "github", "owner": "org", "repo": "old", "rev": "a"}},
        }}
        new = copy.deepcopy(old)
        new["nodes"]["tool"]["locked"].update(repo="new", rev="b")
        self.assertIsNone(self.report("flake.lock", old, new)[0]["compare"])

    def test_flake_source_is_primary_even_when_lock_metadata_disagrees(self):
        before = '{ inputs.tool-agent.url = "github:example/tool-agent/v0.22.5"; }'
        after = before.replace("v0.22.5", "v0.22.6")
        lock = {"root": "root", "nodes": {
            "root": {"inputs": {"tool-agent": "tool", "nixpkgs": "root-nixpkgs"}},
            "tool": {"original": {"ref": "stale-ref"}, "locked": {"rev": "old"}},
            "root-nixpkgs": {"locked": {"rev": "unchanged"}},
            "nixpkgs": {"locked": {"rev": "old-transitive"}},
        }}
        updated = copy.deepcopy(lock)
        updated["nodes"]["tool"]["locked"]["rev"] = "new"
        updated["nodes"]["nixpkgs"]["locked"]["rev"] = "new-transitive"
        rows = collect_rows(
            {"flake.nix": before, "flake.lock": json.dumps(lock)},
            {"flake.nix": after, "flake.lock": json.dumps(updated)},
        )
        self.assertEqual(render_title(rows), "chore(deps): update flake input tool-agent to v0.22.6")
        body = render_body(rows)
        primary, locks = body.split("### Flake lock details")
        self.assertIn("flake.nix", primary)
        self.assertIn("github:example/tool-agent/v0.22.5", primary)
        self.assertIn("github:example/tool-agent/v0.22.6", primary)
        self.assertIn("https://github.com/example/tool-agent/compare/v0.22.5...v0.22.6", primary)
        self.assertNotIn("stale-ref", primary)
        self.assertIn("rev: new", locks)
        self.assertNotIn("root-nixpkgs", body)

    def test_source_only_nested_overrides_and_repository_switches(self):
        before = '''{ inputs = {
          tool = { url = "github:org/old/v1"; };
          nested.inputs.child.url = "github:org/child/v1";
        }; }'''
        after = before.replace("org/old/v1", "org/new/v2").replace("child/v1", "child/v2")
        rows = self.report("flake.nix", before, after)
        self.assertEqual({item["dependency"] for item in rows},
                         {"flake input tool (flake.nix)", "flake input nested.inputs.child (flake.nix)"})
        tool = next(item for item in rows if item["input"] == "tool")
        self.assertIsNone(tool["compare"])
        child = next(item for item in rows if item["input"] == "nested.inputs.child")
        self.assertTrue(child["compare"].endswith("/v1...v2"))
        self.assertIn("flake input tool to v2", render_title(rows))

    def test_titles_include_only_changed_gno_components(self):
        before = '  gnoRev = "old-gno";\n  gnoplsRev = "old-gnopls";\n'
        for after, expected in (
            (before.replace('"old-gno"', '"new-gno"'), "chore(deps): update gno"),
            (before.replace("old-gnopls", "new-gnopls"), "chore(deps): update gnopls"),
            (before.replace("old-", "new-"), "chore(deps): update gno, gnopls"),
        ):
            with self.subTest(expected=expected):
                rows = self.report("modules/languages/gno.nix", before, after)
                self.assertEqual(render_title(rows), expected)
                table = render_table(rows)
                for name in ("gno", "gnopls"):
                    if name in expected.removeprefix("chore(deps): update ").split(", "):
                        self.assertIn(f"| {name} |", table)
                    else:
                        self.assertNotIn(f"| {name} |", table)

    def test_title_rejects_noop_and_group_context_without_pin_changes(self):
        with self.assertRaises(ValueError):
            render_title([])
        before = '  gnoRev = "same";\n  gnoplsRev = "same";\n'
        rows = self.report("modules/languages/gno.nix", before, before + "# formatting only\n")
        with self.assertRaises(ValueError):
            render_title(rows)

    def report(self, path, before, after):
        if not isinstance(before, str):
            before = json.dumps(before)
        if not isinstance(after, str):
            after = json.dumps(after)
        return collect_rows({path: before}, {path: after})

    def test_all_fixed_release_packages_include_old_new_version_and_hash(self):
        for name, tag in (("apm", "v"), ("bun", "bun-v"), ("gnomcp", "v"),
                          ("omp", "v"), ("officecli", "v")):
            with self.subTest(package=name):
                rows = self.report("release-pins.json", {name: {"version": "1.0.0", "hash": "old"}},
                                   {name: {"version": "2.0.0", "hash": "new"}})
                self.assertEqual(rows[0]["previous"], "hash: old; version: 1.0.0")
                self.assertEqual(rows[0]["next"], "hash: new; version: 2.0.0")
                self.assertTrue(rows[0]["compare"].endswith(f"/{tag}1.0.0...{tag}2.0.0"))
                self.assertEqual(render_title(rows), f"chore(deps): update {name}")

    def test_gno_group_reports_full_revision_and_unchanged_gnopls(self):
        before = '  gnoRev = "' + "a" * 40 + '";\n  gnoplsRev = "' + "c" * 40 + '";\n'
        rows = self.report("modules/languages/gno.nix", before, before.replace("a" * 40, "b" * 40))
        self.assertEqual(rows[0]["previous"], "Rev: " + "a" * 40)
        self.assertEqual(rows[0]["next"], "Rev: " + "b" * 40)
        self.assertEqual(rows[1]["dependency"], "gnopls")
        self.assertEqual(rows[1]["change"], "Unchanged")
        self.assertEqual(rows[1]["previous"], rows[1]["next"])

    def test_gno_hash_only_change_is_not_hidden_by_unchanged_revision(self):
        before = '  gnoRev = "same";\n  gnoVendorHash = "old";\n'
        rows = self.report("modules/languages/gno.nix", before, before.replace('"old"', '"new"'))
        self.assertEqual(rows[0]["change"], "Updated")
        self.assertIn("VendorHash: old", rows[0]["previous"])
        self.assertIn("VendorHash: new", rows[0]["next"])
        self.assertEqual(render_title(rows), "chore(deps): update gno")

    def test_flake_inputs_include_transitive_lock_nodes(self):
        for owner in ("homebrew-core", "tool-agent", "nixpkgs"):
            with self.subTest(owner=owner):
                old = {"root": "root", "nodes": {
                    "root": {"inputs": {owner: owner}},
                    owner: {"locked": {"type": "github", "owner": "org", "repo": owner,
                                       "rev": "a" * 40, "narHash": "old"}},
                    "transitive_2": {"locked": {"type": "tarball", "url": "https://example.test/old", "narHash": "x"}}}}
                new = copy.deepcopy(old)
                new["nodes"][owner]["locked"]["rev"] = "b" * 40
                new["nodes"]["transitive_2"]["locked"].update(url="https://example.test/new", narHash="y")
                rows = self.report("flake.lock", old, new)
                self.assertEqual([r["dependency"] for r in rows], [f"flake input {owner}", "transitive flake node transitive_2"])
                self.assertIn("a" * 40, rows[0]["previous"])
                self.assertIn("b" * 40, rows[0]["next"])
                self.assertIn("https://example.test/old", rows[1]["previous"])
                self.assertIn("https://example.test/new", rows[1]["next"])
                self.assertIsNone(rows[1]["compare"])
                self.assertEqual(render_title(rows), f"chore(deps): update flake input {owner}")
    def test_tag_and_missing_lock_version_metadata_stay_distinct(self):
        old = {"nodes": {"tool-agent": {"original": {"ref": "v0.20.0"},
                                         "locked": {"type": "github", "owner": "example", "repo": "tool-agent", "rev": "old"}}}}
        new = copy.deepcopy(old)
        new["nodes"]["tool-agent"]["original"]["ref"] = "v0.21.0"
        new["nodes"]["tool-agent"]["locked"]["rev"] = "new"
        rows = self.report("flake.lock", old, new)
        self.assertIn("declared ref: v0.20.0", rows[0]["previous"])
        self.assertIn("declared ref: v0.21.0", rows[0]["next"])
        self.assertIn("rev: old", rows[0]["previous"])
        self.assertIn("rev: new", rows[0]["next"])

    def test_root_aliases_not_node_suffixes_determine_direct_targets(self):
        old = {"root": "entry", "nodes": {
            "entry": {"inputs": {"tool-agent": "tool", "nixpkgs": "nixpkgs_2",
                                  "home-manager": "home-manager_2"}},
            "tool": {"locked": {"rev": "old-tool"}, "inputs": {"nixpkgs": "nixpkgs"}},
            "nixpkgs": {"locked": {"rev": "old-transitive"}},
            "nixpkgs_2": {"locked": {"rev": "root-pin"}},
            "home-manager_2": {"locked": {"rev": "home-pin"}},
        }}
        new = copy.deepcopy(old)
        new["nodes"]["tool"]["locked"]["rev"] = "new-tool"
        new["nodes"]["nixpkgs"]["locked"]["rev"] = "new-transitive"
        rows = self.report("flake.lock", old, new)
        self.assertEqual(render_title(rows), "chore(deps): update flake input tool-agent")
        self.assertEqual([r["dependency"] for r in rows],
                         ["flake input tool-agent", "transitive flake node nixpkgs"])
        body = render_body(rows)
        direct, transitive = body.split("### Transitive flake lock changes")
        self.assertIn("### Direct dependency updates", direct)
        self.assertIn("flake input tool-agent", direct)
        self.assertNotIn("nixpkgs", direct)
        self.assertIn("transitive flake node nixpkgs", transitive)
        self.assertIn("not updates to same-named root inputs", transitive)
        new["nodes"]["nixpkgs_2"]["locked"]["rev"] = "new-root-pin"
        new["nodes"]["home-manager_2"]["locked"]["rev"] = "new-home-pin"
        self.assertEqual(render_title(self.report("flake.lock", old, new)),
                         "chore(deps): update flake input home-manager, flake input nixpkgs, flake input tool-agent")

    def test_follows_alias_and_node_renaming_preserve_input_identity(self):
        old = {"root": "root", "nodes": {
            "root": {"inputs": {"tool": "tool_2", "shared": ["tool", "shared"]}},
            "tool_2": {"locked": {"rev": "tool-pin"}, "inputs": {"shared": "shared"}},
            "shared": {"locked": {"rev": "old"}},
        }}
        new = copy.deepcopy(old)
        new["nodes"]["root"]["inputs"]["tool"] = "tool_3"
        new["nodes"]["tool_3"] = new["nodes"].pop("tool_2")
        new["nodes"]["shared"]["locked"]["rev"] = "new"
        rows = self.report("flake.lock", old, new)
        self.assertEqual(render_title(rows), "chore(deps): update flake input shared")
        self.assertEqual([r["dependency"] for r in rows], ["flake input shared"])

    def test_transitive_only_change_does_not_claim_direct_input_updated(self):
        old = {"root": "root", "nodes": {
            "root": {"inputs": {"tool": "tool"}},
            "tool": {"locked": {"rev": "same"}, "inputs": {"dep": "dep"}},
            "dep": {"locked": {"rev": "old"}},
        }}
        new = copy.deepcopy(old)
        new["nodes"]["dep"]["locked"]["rev"] = "new"
        self.assertEqual(render_title(self.report("flake.lock", old, new)),
                         "chore(deps): update transitive flake locks")


    def test_npm_group_reports_each_changed_server_and_exact_package_specs(self):
        old = {"mcpServers": {"first": {"command": "npx", "args": ["-y", "--package=@org/tool@1.0.0", "tool"]},
                              "second": {"command": "npx", "args": ["another@2.0.0"]},
                              "remote": {"url": "https://example.test"}}}
        new = copy.deepcopy(old)
        new["mcpServers"]["first"]["args"][1] = "--package=@org/tool@1.1.0"
        new["mcpServers"]["second"]["args"][0] = "another@3.0.0"
        rows = self.report("home/.omp/agent/mcp.json", old, new)
        self.assertEqual([r["dependency"] for r in rows], ["npm MCP first", "npm MCP second"])
        self.assertIn("@org/tool@1.0.0", rows[0]["previous"])
        self.assertIn("@org/tool@1.1.0", rows[0]["next"])
        self.assertIn("another@2.0.0", rows[1]["previous"])
        self.assertIn("another@3.0.0", rows[1]["next"])
        self.assertEqual(render_title(rows), "chore(deps): update npm MCP first, npm MCP second")

    def test_tagged_skills_show_manifest_refs_and_lock_only_dependency_changes(self):
        before = 'dependencies:\n  apm:\n  - git: https://github.com/org/skills.git\n    path: skills/a\n    ref: v1.0.0\n'
        manifest_rows = self.report("apm.yml", before, before.replace("v1.0.0", "v2.0.0"))
        self.assertEqual(manifest_rows[0]["previous"], "v1.0.0")
        self.assertEqual(manifest_rows[0]["next"], "v2.0.0")
        self.assertEqual(render_title(manifest_rows), "chore(deps): update APM org/skills / skills/a")
        before = 'dependencies:\n- repo_url: org/skills\n  virtual_path: skills/a\n  resolved_commit: old\n  version: unknown\n- repo_url: org/skills\n  virtual_path: skills/transitive\n  resolved_commit: old-transitive\n'
        after = before.replace("resolved_commit: old\n", "resolved_commit: new\n").replace("old-transitive", "new-transitive")
        rows = self.report("apm.lock.yaml", before, after)
        self.assertEqual([r["dependency"] for r in rows], ["APM lock org/skills / skills/a", "APM lock org/skills / skills/transitive"])
        self.assertIn("resolved_commit: old", rows[0]["previous"])
        self.assertIn("resolved_commit: new", rows[0]["next"])
        self.assertIn("new-transitive", rows[1]["next"])
        self.assertEqual(render_title(manifest_rows + rows),
                         "chore(deps): update APM org/skills / skills/a, APM org/skills / skills/transitive")

    def test_apm_title_omits_timestamp_only_changes_but_body_keeps_them(self):
        before = {"dependencies": [
            {"repo_url": "org/skills", "virtual_path": "skills/unchanged",
             "resolved_commit": "same", "resolved_at": "old"},
            {"repo_url": "org/skills", "virtual_path": "skills/updated",
             "resolved_commit": "old"},
        ]}
        after = copy.deepcopy(before)
        after["dependencies"][0]["resolved_at"] = "new"

        with self.assertRaisesRegex(ValueError, "No dependency changes"):
            render_title(self.report("apm.lock.yaml", before, after))

        after["dependencies"][1]["resolved_commit"] = "new"
        rows = self.report("apm.lock.yaml", before, after)
        self.assertEqual(render_title(rows), "chore(deps): update APM org/skills / skills/updated")
        self.assertRegex(render_body(rows), r"APM lock org/skills / skills/unchanged[^\n]+Lock metadata changed")

    def test_added_removed_missing_metadata_and_noop(self):
        rows = self.report("release-pins.json", {"gone": {"hash": "old"}}, {"new": {"hash": "new"}})
        self.assertEqual(rows[0]["change"], "Removed")
        self.assertIsNone(rows[0]["next"])
        self.assertEqual(rows[1]["change"], "Added")
        self.assertIsNone(rows[1]["previous"])
        self.assertIn("Not present / metadata unavailable", render_table(rows))
        self.assertEqual(collect_rows({"flake.lock": "{}"}, {"flake.lock": "{}"}), [])
        self.assertIn("No dependency pin changes", render_table([]))
        rows = self.report("flake.lock", {"nodes": {}},
                           {"nodes": {"unknown": {"locked": {"type": "github", "rev": "exact-pin"}}}})
        self.assertEqual(rows[0]["change"], "Added")
        self.assertIn("rev: exact-pin", rows[0]["next"])
        self.assertIsNone(rows[0]["compare"])
        self.assertEqual(render_title(rows), "chore(deps): update transitive flake locks")

    def test_long_titles_keep_only_complete_changed_names_with_overflow_count(self):
        rows = [{"dependency": f"skill-{index}-" + "x" * 70, "change": "Updated"} for index in range(6)]
        title = render_title(rows + [{"dependency": "unchanged-plugin", "change": "Unchanged"}])
        self.assertLessEqual(len(title), 256)
        self.assertIn("skill-0-", title)
        self.assertIn("skill-1-", title)
        self.assertNotIn("skill-2-", title)
        self.assertTrue(title.endswith("(+4 more changed dependencies)"))
        self.assertNotIn("unchanged-plugin", title)

    def test_mixed_and_unchanged_custom_reports_only_render_changed_dependencies(self):
        fixtures = [
            ("fixed release", "release-pins.json",
             {"bun": {"version": "1.0.0", "hash": "old"}, "omp": {"version": "1.0.0", "hash": "same"}},
             {"bun": {"version": "1.0.0", "hash": "new"}, "omp": {"version": "1.0.0", "hash": "same"}},
             "bun", "omp", "hash: old", "hash: new"),
            ("Gno", "modules/languages/gno.nix",
             '  gnoRev = "same";\n  gnoHash = "old";\n  gnoplsRev = "retained";\n',
             '  gnoRev = "same";\n  gnoHash = "new";\n  gnoplsRev = "retained";\n',
             "gno", "gnopls", "Hash: old", "Hash: new"),
            ("Tern", "modules/tern-plugins.json",
             {"first": {"revision": "old", "hash": "old"}, "second": {"revision": "same", "hash": "same"}},
             {"first": {"revision": "new", "hash": "new"}, "second": {"revision": "same", "hash": "same"}},
             "first", "second", "revision: old", "revision: new"),
            ("npm MCP", "home/.omp/agent/mcp.json",
             {"mcpServers": {"first": {"command": "npx", "args": ["tool@1.0.0"]},
                             "second": {"command": "npx", "args": ["other@1.0.0"]}}},
             {"mcpServers": {"first": {"command": "npx", "args": ["tool@2.0.0"]},
                             "second": {"command": "npx", "args": ["other@1.0.0"]}}},
             "npm MCP first", "npm MCP second", "tool@1.0.0", "tool@2.0.0"),
            ("skills manifest", "apm.yml",
             'dependencies:\n  apm:\n  - git: org/first\n    ref: v1\n  - git: org/second\n    ref: v1\n',
             'dependencies:\n  apm:\n  - git: org/first\n    ref: v2\n  - git: org/second\n    ref: v1\n',
             "APM ref org/first", "APM ref org/second", "v1", "v2"),
            ("skills lock", "apm.lock.yaml",
             'dependencies:\n- repo_url: org/first\n  version: v1\n  resolved_commit: old\n- repo_url: org/second\n  resolved_commit: same\n',
             'dependencies:\n- repo_url: org/first\n  version: v1\n  resolved_commit: new\n- repo_url: org/second\n  resolved_commit: same\n',
             "APM lock org/first", "APM lock org/second", "resolved_commit: old", "resolved_commit: new"),
        ]
        for owner in ("homebrew-core", "tool-agent"):
            before = {"root": "root", "nodes": {
                "root": {"inputs": {owner: owner}},
                owner: {"original": {"ref": "v1"}, "locked": {"rev": "old", "narHash": "old"}},
                "retained": {"locked": {"rev": "same", "narHash": "same"}},
            }}
            after = copy.deepcopy(before)
            after["nodes"][owner]["locked"].update(rev="new", narHash="new")
            fixtures.append((owner, "flake.lock", before, after,
                             f"flake input {owner}", "flake input retained", "rev: old", "rev: new"))
        for label, path, before, after, changed, retained, previous, current in fixtures:
            with self.subTest(path=label, case="mixed"):
                rows = self.report(path, before, after)
                table = render_table(rows)
                self.assertIn(f"| {changed} |", table)
                self.assertNotIn(f"| {retained} |", table)
                self.assertIn(previous.replace("_", "&#95;"), table)
                self.assertIn(current.replace("_", "&#95;"), table)
                self.assertNotIn("| Unchanged |", table)
                self.assertNotIn("| Metadata unavailable |", table)
                self.assertIn(changed.removeprefix("APM lock ").removeprefix("APM ref "), render_title(rows))
            with self.subTest(path=label, case="unchanged"):
                # A textual-only edit still exercises grouped-report collection.
                text = before if isinstance(before, str) else json.dumps(before)
                table = render_table(self.report(path, text, text + "\n"))
                self.assertEqual(table, "No dependency pin changes.")

    def test_table_filters_group_context_without_hiding_same_version_definition_changes(self):
        rows = [
            {"dependency": "retained", "previous": "v1", "next": "v1", "change": "Unchanged"},
            {"dependency": "missing", "previous": None, "next": None, "change": "Metadata unavailable"},
            {"dependency": "recipe", "previous": "v1", "next": "v1",
             "change": "Definition only (version unchanged)"},
        ]
        table = render_table(rows)
        self.assertNotIn("| retained |", table)
        self.assertNotIn("| missing |", table)
        self.assertIn("| recipe | v1 | v1 | Definition only (version unchanged) |", table)

    def test_table_escapes_untrusted_markdown_and_rejects_unsafe_links(self):
        table = render_table([{"dependency": "a|b`[x]", "previous": "old\x00\r\n<script>", "next": "v2\\x",
                               "change": "same|different", "compare": "javascript:alert(1)"}])
        row = table.splitlines()[2]
        self.assertEqual(row.count("|"), 6)
        self.assertIn("a&#124;b&#96;&#91;x&#93;", row)
        self.assertIn("old&#92;u0000<br>&lt;script&gt;", row)
        self.assertNotIn("\x00", table)
        self.assertNotIn("javascript:", table)


if __name__ == "__main__":
    unittest.main()
