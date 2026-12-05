import json
import os
import subprocess
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI

from fetch_hack import repo_demo, repo_publish
from fetch_hack.budget import BudgetLedger
from fetch_hack.chat import ChatHandler, build_agent
from fetch_hack.history import History
from fetch_hack.metered import MeteredService, WorkTicket


def _git_run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )


def _init_sample_repo(root: Path) -> str:
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "mod.py").write_text("def greet():\n    return 'old'\n", encoding="utf-8")
    (root / "tests" / "test_mod.py").write_text(
        "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    _git_run(root, "init")
    _git_run(root, "add", ".")
    _git_run(
        root,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "--no-verify", "-m", "initial",
    )
    return _git_run(root, "rev-parse", "HEAD").stdout.strip()


class CustomTicketServiceTests(TestCase):
    def test_custom_ticket_catalog_isolates_from_default_tickets(self) -> None:
        with TemporaryDirectory() as tmp:
            ledger = BudgetLedger(Path(tmp) / "db.sqlite3")
            custom = WorkTicket(ticket_id="GH_ABCD1234-1336", title="Sample", prompt="Prompt")
            service = MeteredService(ledger, tickets={custom.ticket_id: custom})
            self.assertEqual([t.ticket_id for t in service.list_tickets()], ["GH_ABCD1234-1336"])
            self.assertEqual(service.get_ticket("gh_abcd1234-1336"), custom)
            with self.assertRaises(ValueError):
                service.get_ticket("OPS-42")


class RepoIssueSnapshotAndPatchTests(TestCase):
    def test_load_and_sync_issues_is_case_insensitive_and_idempotent(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "demo.sqlite3"
            issues_path = tmp_path / "issues.json"
            issues_path.write_text(
                json.dumps([
                    {
                        "number": 1336,
                        "title": "replace() yields None",
                        "body": "Details",
                        "html_url": "https://github.com/more-itertools/more-itertools/issues/1336",
                    }
                ]),
                encoding="utf-8",
            )
            first = repo_demo.load_and_sync_issues(db_path, "More-Itertools/more-itertools", issues_path)
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["repo"], "more-itertools/more-itertools")
            self.assertEqual(
                first[0]["ticket_id"],
                repo_demo.ticket_id_for("more-itertools/more-itertools", 1336),
            )

            issues_path.write_text(
                json.dumps([
                    {
                        "number": 1336,
                        "title": "Updated title",
                        "body": "Updated body",
                        "html_url": "https://github.com/more-itertools/more-itertools/issues/1336",
                    }
                ]),
                encoding="utf-8",
            )
            second = repo_demo.load_and_sync_issues(db_path, "more-itertools/more-itertools", issues_path)
            self.assertEqual(second[0]["ticket_id"], first[0]["ticket_id"])
            self.assertEqual(second[0]["title"], "Updated title")

    def test_load_and_sync_issues_rejects_bad_issue_url(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            issues_path = tmp_path / "issues.json"
            issues_path.write_text(
                json.dumps([
                    {
                        "number": 1336,
                        "title": "Bad URL",
                        "body": "",
                        "html_url": "https://github.com/more-itertools/more-itertools/issues/1336?foo=1",
                    }
                ]),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                repo_demo.load_and_sync_issues(tmp_path / "db.sqlite3", "more-itertools/more-itertools", issues_path)

    def test_apply_validated_patch_enforces_allowlist_and_regular_files(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            checkout = tmp_path / "checkout"
            _init_sample_repo(checkout)

            good_diff = (
                "diff --git a/pkg/mod.py b/pkg/mod.py\n"
                "--- a/pkg/mod.py\n"
                "+++ b/pkg/mod.py\n"
                "@@ -1,2 +1,2 @@\n"
                " def greet():\n"
                "-    return 'old'\n"
                "+    return 'new'\n"
            )
            with self.assertRaises(ValueError):
                repo_demo.apply_validated_patch(checkout, good_diff, {"tests/test_mod.py"})

            changed = repo_demo.apply_validated_patch(checkout, good_diff, {"pkg/mod.py"})
            self.assertEqual(changed, ("pkg/mod.py",))
            self.assertIn("return 'new'", (checkout / "pkg" / "mod.py").read_text(encoding="utf-8"))

            miscounted_diff = (
                "diff --git a/tests/test_mod.py b/tests/test_mod.py\n"
                "--- a/tests/test_mod.py\n"
                "+++ b/tests/test_mod.py\n"
                "@@ -2,4 +2,4 @@ class T(unittest.TestCase):\n"
                " \n"
                " class T(unittest.TestCase):\n"
                "     def test_ok(self):\n"
                "         self.assertTrue(True)\n"
                "+    def test_extra(self):\n"
                "+        self.assertTrue(True)\n"
            )
            changed_test = repo_demo.apply_validated_patch(checkout, miscounted_diff, {"tests/test_mod.py"})
            self.assertEqual(changed_test, ("tests/test_mod.py",))
            self.assertIn("test_extra", (checkout / "tests" / "test_mod.py").read_text(encoding="utf-8"))

            for bad_diff in (
                "diff --git a/pkg/new.py b/pkg/new.py\nnew file mode 100644\n",
                "diff --git a/pkg/mod.py b/pkg/mod2.py\nrename from pkg/mod.py\nrename to pkg/mod2.py\n",
                "no diff header",
            ):
                with self.assertRaises(ValueError):
                    repo_demo.apply_validated_patch(checkout, bad_diff, {"pkg/mod.py", "pkg/new.py", "pkg/mod2.py"})


class RepoDemoWorkflowTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checkout = self.root / "checkout"
        self.head_sha = _init_sample_repo(self.checkout)
        self.db_path = self.root / "demo.sqlite3"
        self.issues_path = self.root / "issues.json"
        self.issues_path.write_text(
            json.dumps([
                {
                    "number": 1336,
                    "title": "replace() yields None on empty iterable",
                    "body": "Repro details",
                    "html_url": "https://github.com/more-itertools/more-itertools/issues/1336",
                },
                {
                    "number": 1337,
                    "title": "Second issue",
                    "body": "More details",
                    "html_url": "https://github.com/more-itertools/more-itertools/issues/1337",
                },
            ]),
            encoding="utf-8",
        )
        self.repro_path = self.root / "repro_1336.py"
        self.repro_path.write_text("print('placeholder')\n", encoding="utf-8")
        self.context_path = self.root / "context_1336.txt"
        self.context_path.write_text("def greet(): return 'old'\n", encoding="utf-8")
        self.patch_out = self.root / "solution.diff"

        self.asi_replies = ["APPROVE\nWithin cap.", "Root cause: returns 'old'. Fix to 'new'."]
        self.asi_usage_present = True
        self.asi_requests: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            self.asi_requests.append(payload)
            idx = len(self.asi_requests) - 1
            text = self.asi_replies[idx] if idx < len(self.asi_replies) else "OK"
            body = {
                "id": f"resp-{idx}",
                "created": 1,
                "object": "chat.completion",
                "model": "asi1-mini",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }],
            }
            if self.asi_usage_present:
                body["usage"] = {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                    "prompt_tokens_details": {"cached_tokens": 0},
                }
            return httpx.Response(200, json=body)

        self.client = AsyncOpenAI(
            api_key="test-asi-key",
            base_url="https://metering.example/v1",
            max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        self.addAsyncCleanup(self.client.close)

    def _args(self, number: int = 1336, budget: str = "0.20", publish_to: str | None = None) -> Namespace:
        return Namespace(
            repo="more-itertools/more-itertools",
            issues=str(self.issues_path),
            db=str(self.db_path),
            number=number,
            checkout=str(self.checkout),
            budget=budget,
            repro=str(self.repro_path),
            context=str(self.context_path),
            file=["pkg/mod.py"],
            patch_out=str(self.patch_out),
            agy="/usr/bin/agy",
            publish_to=publish_to,
        )

    async def test_work_issue_succeeds_records_spend_history_and_publishes(self) -> None:
        valid_diff = (
            "```diff\n"
            "diff --git a/pkg/mod.py b/pkg/mod.py\n"
            "--- a/pkg/mod.py\n"
            "+++ b/pkg/mod.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def greet():\n"
            "-    return 'old'\n"
            "+    return 'new'\n"
            "```\n"
        )
        hydrogen_replies = iter([valid_diff, "PASS\nLooks good.", "PASS\nReady for draft PR."])
        hydrogen_prompts: list[str] = []

        def fake_hydrogen(agy_bin: Path, prompt: str, timeout: int = 180) -> str:
            hydrogen_prompts.append(prompt)
            return next(hydrogen_replies)

        def fake_sandbox(clone: Path, repro: Path, *, baseline: bool) -> tuple[bool, str, str]:
            if baseline:
                return True, "rc=1\nREPRODUCED: returns old\n", ""
            content = (clone / "pkg" / "mod.py").read_text(encoding="utf-8")
            self.assertIn("return 'new'", content)
            return True, "rc=0\nACCEPTED: 1 cases passed\n", "rc=0\nRan 42 tests in 0.01s\n\nOK\n"

        published_calls: list[dict] = []

        def fake_publish(clone: Path, **kwargs) -> str:
            published_calls.append(kwargs)
            return "https://github.com/yash-kalathiya/more-itertools/pull/1"

        with (
            patch.object(repo_demo, "run_sandbox_checks", side_effect=fake_sandbox),
            patch.object(repo_demo, "run_hydrogen", side_effect=fake_hydrogen),
            patch.object(repo_demo, "publish_solution", side_effect=fake_publish),
            patch(
                "fetch_hack.repo_demo.MeteredService",
                side_effect=lambda ledger, api_key=None, tickets=None: MeteredService(
                    ledger, client=self.client, api_key="test-asi-key", tickets=tickets
                ),
            ),
        ):
            rc = await repo_demo.work_issue(self._args(publish_to="yash-kalathiya/more-itertools"))

        self.assertEqual(rc, 0)
        self.assertEqual(len(self.asi_requests), 2)
        self.assertEqual(len(hydrogen_prompts), 3)
        self.assertTrue(self.patch_out.exists())
        self.assertEqual(len(published_calls), 1)
        self.assertEqual(published_calls[0]["title"], "Fix issue #1336: replace() yields None on empty iterable")
        self.assertIn("42 tests", published_calls[0]["evidence"])

        tid = repo_demo.ticket_id_for("more-itertools/more-itertools", 1336)
        history = History(self.db_path)
        run = history.latest("more-itertools/more-itertools", tid)
        self.assertIsNotNone(run)
        assert run is not None
        self.assertEqual(run.state, "succeeded")
        self.assertEqual(run.data["source_commit"], self.head_sha)
        self.assertEqual(run.data["pr_url"], "https://github.com/yash-kalathiya/more-itertools/pull/1")
        # 2 calls * (100*180 + 20*450) = 2 * 27000 = 54000 nanos
        self.assertEqual(run.data["spent_nanos"], 54_000)
        self.assertEqual(run.data["reserved_nanos"], 0)
        events = history.events(run)
        kinds = [e["kind"] for e in events]
        self.assertEqual(kinds.count("intent"), 2)
        self.assertEqual(kinds.count("action"), 2)
        self.assertIn("lesson", kinds)
        self.assertEqual(history._measured_run_cost(
            [{"detail": json.dumps(e["detail"])} for e in events if e["kind"] == "action"]
        ), 54_000)

        # Second issue on the same repo must not collide on History.begin message key.
        self.asi_replies = ["REJECT\nOut of scope."]
        self.asi_requests.clear()
        with (
            patch.object(repo_demo, "run_sandbox_checks", return_value=(True, "rc=1\nREPRODUCED: bad\n", "")),
            patch(
                "fetch_hack.repo_demo.MeteredService",
                side_effect=lambda ledger, api_key=None, tickets=None: MeteredService(
                    ledger, client=self.client, api_key="test-asi-key", tickets=tickets
                ),
            ),
        ):
            rc2 = await repo_demo.work_issue(self._args(number=1337))
        self.assertEqual(rc2, 1)
        tid2 = repo_demo.ticket_id_for("more-itertools/more-itertools", 1337)
        run2 = history.latest("more-itertools/more-itertools", tid2)
        self.assertIsNotNone(run2)
        assert run2 is not None
        self.assertNotEqual(run2.id, run.id)
        self.assertEqual(run2.state, "failed")

    async def test_pending_asi_charge_pauses_and_keeps_reservation(self) -> None:
        self.asi_usage_present = False
        with (
            patch.object(repo_demo, "run_sandbox_checks", return_value=(True, "rc=1\nREPRODUCED: bad\n", "")),
            patch(
                "fetch_hack.repo_demo.MeteredService",
                side_effect=lambda ledger, api_key=None, tickets=None: MeteredService(
                    ledger, client=self.client, api_key="test-asi-key", tickets=tickets
                ),
            ),
        ):
            rc = await repo_demo.work_issue(self._args())
        self.assertEqual(rc, 1)
        tid = repo_demo.ticket_id_for("more-itertools/more-itertools", 1336)
        run = History(self.db_path).latest("more-itertools/more-itertools", tid)
        self.assertIsNotNone(run)
        assert run is not None
        self.assertEqual(run.state, "paused")
        self.assertGreater(run.data["reserved_nanos"], 0)
        self.assertEqual(run.data["spent_nanos"], 0)

    async def test_insufficient_budget_refuses_before_asi_dispatch(self) -> None:
        with (
            patch.object(repo_demo, "run_sandbox_checks", return_value=(True, "rc=1\nREPRODUCED: bad\n", "")),
            patch(
                "fetch_hack.repo_demo.MeteredService",
                side_effect=lambda ledger, api_key=None, tickets=None: MeteredService(
                    ledger, client=self.client, api_key="test-asi-key", tickets=tickets
                ),
            ),
        ):
            rc = await repo_demo.work_issue(self._args(budget="0.05"))
        self.assertEqual(rc, 1)
        self.assertEqual(self.asi_requests, [])
        tid = repo_demo.ticket_id_for("more-itertools/more-itertools", 1336)
        history = History(self.db_path)
        run = history.latest("more-itertools/more-itertools", tid)
        self.assertIsNotNone(run)
        assert run is not None
        self.assertEqual(run.state, "failed")
        self.assertIn("action_refused", [e["kind"] for e in history.events(run)])


class RepoPublishTests(TestCase):
    def test_publish_solution_validates_parent_shape_and_opens_draft_pr(self) -> None:
        with TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "checkout"
            head_sha = _init_sample_repo(checkout)
            (checkout / "pkg" / "mod.py").write_text("def greet():\n    return 'new'\n", encoding="utf-8")

            calls: list[list[str]] = []

            def fake_run(cmd: list[str], *, env: dict[str, str], timeout: int = 30) -> str:
                calls.append(cmd)
                if cmd[:3] == ["gh", "api", "user"]:
                    return json.dumps({"login": "yash-kalathiya", "id": 12345})
                if cmd[:3] == ["gh", "repo", "view"]:
                    return json.dumps({
                        "nameWithOwner": "yash-kalathiya/more-itertools",
                        "isFork": True,
                        "parent": {"name": "more-itertools", "owner": {"login": "more-itertools"}},
                        "defaultBranchRef": {"name": "master"},
                    })
                if cmd[:2] == ["gh", "api"] and "git/ref/heads/master" in cmd[2]:
                    return json.dumps({"object": {"sha": head_sha}})
                if "rev-parse" in cmd:
                    return head_sha
                if "diff" in cmd and "--cached" in cmd:
                    return "pkg/mod.py"
                if cmd[:3] == ["gh", "pr", "create"]:
                    return "https://github.com/yash-kalathiya/more-itertools/pull/7"
                if cmd[:3] == ["gh", "pr", "view"]:
                    return json.dumps({"url": "https://github.com/yash-kalathiya/more-itertools/pull/7"})
                return ""

            with patch.object(repo_publish, "_run", side_effect=fake_run):
                url = repo_publish.publish_solution(
                    checkout,
                    source_repo="more-itertools/more-itertools",
                    destination="yash-kalathiya/more-itertools",
                    run_id="abc123",
                    source_url="https://github.com/more-itertools/more-itertools/issues/1336",
                    title="Fix issue #1336: replace() yields None",
                    changed_files=("pkg/mod.py",),
                    evidence="Sandbox regression ACCEPTED; unittest suite passed (42 tests).",
                )
            self.assertEqual(url, "https://github.com/yash-kalathiya/more-itertools/pull/7")
            self.assertTrue(any(c[:3] == ["gh", "pr", "create"] and "--draft" in c for c in calls))

    def test_publish_solution_rejects_bad_inputs(self) -> None:
        with TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            with self.assertRaises(ValueError):
                repo_publish.publish_solution(
                    checkout,
                    source_repo="more-itertools/more-itertools",
                    destination="more-itertools/more-itertools",
                    run_id="abc123",
                    source_url="https://github.com/more-itertools/more-itertools/issues/1336",
                    title="Title",
                    changed_files=("pkg/mod.py",),
                    evidence="ok",
                )
            with self.assertRaises(ValueError):
                repo_publish.publish_solution(
                    checkout,
                    source_repo="more-itertools/more-itertools",
                    destination="yash-kalathiya/more-itertools",
                    run_id="abc123",
                    source_url="https://github.com/more-itertools/more-itertools/issues/1336?x=1",
                    title="Title",
                    changed_files=("pkg/mod.py",),
                    evidence="ok",
                )


class RepoChatIntegrationTests(IsolatedAsyncioTestCase):
    async def test_acp_chat_can_list_select_budget_work_history_and_recommend_github_issues(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root / "checkout"
            _init_sample_repo(checkout)
            db_path = root / "chat.sqlite3"
            issues_path = root / "issues.json"
            issues_data = [
                {
                    "number": num,
                    "title": f"Fix sample function case {num}",
                    "body": "Use `greet()` cleanly.",
                    "html_url": f"https://github.com/more-itertools/more-itertools/issues/{num}",
                }
                for num in (1315, 1316, 1336, 1352, 1357)
            ]
            issues_path.write_text(json.dumps(issues_data), encoding="utf-8")

            async def handler(request: httpx.Request) -> httpx.Response:
                body_req = json.loads(request.content)
                prompt_text = body_req["messages"][0]["content"]
                reply = "APPROVE" if "Budget Reviewer" in prompt_text else "Root cause: returns old."
                return httpx.Response(200, json={
                    "id": "resp-1",
                    "created": 1,
                    "object": "chat.completion",
                    "model": "asi1-mini",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
                    "usage": {
                        "prompt_tokens": 100,
                        "completion_tokens": 20,
                        "total_tokens": 120,
                        "prompt_tokens_details": {"cached_tokens": 0},
                    },
                })

            client = AsyncOpenAI(
                api_key="test-key",
                base_url="https://metering.example/v1",
                max_retries=0,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            )
            self.addAsyncCleanup(client.close)

            tickets, issues_by_id = repo_demo.load_repo_tickets(db_path, "more-itertools/more-itertools", issues_path)
            cfg = repo_demo.RepoConfig(
                repo="more-itertools/more-itertools",
                issues_path=issues_path,
                checkout=checkout,
                artifacts_dir=root,
                agy_bin=Path("/usr/bin/agy"),
                publish_to="yash-kalathiya/more-itertools",
                allowlist=("pkg/mod.py",),
            )
            service = MeteredService(BudgetLedger(db_path), client=client, tickets=tickets)
            chat = ChatHandler(service, repo_config=cfg, repo_issues=issues_by_id)

            listed = await chat.handle_command("agent-user", "sess-1", "m1", "list")
            self.assertIn("GH_EBE291DB-1336", listed)

            selected = await chat.handle_command("agent-user", "sess-1", "m2", "select #1336")
            self.assertIn("Selected GH_EBE291DB-1336", selected)

            refused = await chat.handle_command("agent-user", "sess-1", "m3", "work")
            self.assertIn("Set a budget", refused)

            await chat.handle_command("agent-user", "sess-1", "m3b", "budget 0.05")
            low_budget_reply = await chat.handle_command("agent-user", "sess-1", "m3c", "work")
            self.assertIn("budget 0.20", low_budget_reply)

            await chat.handle_command("agent-user", "sess-1", "m4", "budget 0.20")

            valid_diff = (
                "```diff\n"
                "diff --git a/pkg/mod.py b/pkg/mod.py\n"
                "--- a/pkg/mod.py\n"
                "+++ b/pkg/mod.py\n"
                "@@ -1,2 +1,2 @@\n"
                " def greet():\n"
                "-    return 'old'\n"
                "+    return 'new'\n"
                "```\n"
            )
            with (
                patch.object(
                    repo_demo,
                    "run_sandbox_checks",
                    side_effect=lambda *a, baseline=False, **kw: (
                        (True, "No repro\n", "") if baseline else (True, "", "Ran 10 tests in 0.01s\n\nOK\n")
                    ),
                ),
                patch.object(
                    repo_demo,
                    "run_hydrogen",
                    side_effect=[valid_diff, "PASS", "PASS"] * 5,
                ),
                patch.object(
                    repo_demo,
                    "publish_solution",
                    side_effect=[f"https://github.com/yash-kalathiya/more-itertools/pull/{i}" for i in range(1, 6)],
                ),
            ):
                work_reply = await chat.handle_command("agent-user", "sess-1", "m5", "work")
                self.assertIn("succeeded", work_reply)
                self.assertIn("Draft PR: https://github.com/yash-kalathiya/more-itertools/pull/1", work_reply)

                repeat_reply = await chat.handle_command("agent-user", "sess-1", "m5-repeat", "work")
                self.assertIn("already done; no need to implement it again", repeat_reply)
                self.assertIn("https://github.com/yash-kalathiya/more-itertools/pull/1", repeat_reply)

                listed_done = await chat.handle_command("agent-user", "sess-1", "m5-list", "list")
                self.assertIn("GH_EBE291DB-1336: Fix sample function case 1336 (selected, done)", listed_done)
                selected_done = await chat.handle_command("agent-user", "sess-1", "m5-select", "select 1336")
                self.assertIn("Already done", selected_done)

                hist_reply = await chat.handle_command("agent-user", "sess-1", "m6", "history")
                self.assertIn("GH_EBE291DB-1336 (#1336)", hist_reply)

                for idx, num in enumerate((1315, 1316, 1352, 1357), start=10):
                    await chat.handle_command("agent-user", "sess-1", f"s-{idx}", f"select {num}")
                    await chat.handle_command("agent-user", "sess-1", f"b-{idx}", "budget 0.20")
                    await chat.handle_command("agent-user", "sess-1", f"w-{idx}", "work")

                rec_reply = await chat.handle_command("agent-user", "sess-1", "m-rec", "recommend")
                self.assertIn("median of 5 succeeded out of 5 comparable measured runs", rec_reply)
                self.assertIn("$0.09444384", rec_reply)

            agent = build_agent(
                db_path=db_path,
                seed="test-seed",
                mailbox=False,
                repo_config=cfg,
            )
            self.assertIsNotNone(agent)

            with patch.dict(
                os.environ,
                {
                    "FETCH_HACK_REPO_SLUG": "more-itertools/more-itertools",
                    "FETCH_HACK_REPO_ISSUES": str(issues_path),
                    "FETCH_HACK_REPO_CHECKOUT": str(checkout),
                    "FETCH_HACK_AGY_BIN": "/usr/bin/agy",
                    "FETCH_HACK_REPO_PUBLISH_TO": "yash-kalathiya/more-itertools",
                },
                clear=False,
            ):
                loaded_cfg = repo_demo.load_repo_config_from_env()
                self.assertIsNotNone(loaded_cfg)
                assert loaded_cfg is not None
                self.assertEqual(loaded_cfg.publish_to, "yash-kalathiya/more-itertools")
                self.assertTrue(loaded_cfg.allow_tools)

            # Verify PyYAML-style layout auto-detection and tracked_python_files
            pyyaml_like = root / "pyyaml_like"
            (pyyaml_like / "lib" / "yaml").mkdir(parents=True)
            (pyyaml_like / "tests" / "legacy_tests").mkdir(parents=True)
            (pyyaml_like / "lib" / "yaml" / "__init__.py").write_text("", encoding="utf-8")
            (pyyaml_like / "tests" / "legacy_tests" / "test_all.py").write_text("", encoding="utf-8")
            _git_run(pyyaml_like, "init")
            _git_run(pyyaml_like, "add", ".")
            _git_run(
                pyyaml_like,
                "-c", "user.name=Test",
                "-c", "user.email=test@example.com",
                "-c", "commit.gpgsign=false",
                "commit", "--no-verify", "-m", "init",
            )
            pypath, targs = repo_demo.detect_test_runner(pyyaml_like)
            self.assertEqual(pypath, ("/repo/lib", "/repo/tests/legacy_tests"))
            self.assertEqual(targs, ("/repo/tests/legacy_tests/test_all.py",))
            self.assertIn("lib/yaml/__init__.py", repo_demo.tracked_python_files(pyyaml_like))

    async def test_execute_repo_run_allow_tools_captures_git_diff_from_clone(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root / "checkout"
            _init_sample_repo(checkout)
            db_path = root / "tools.sqlite3"
            issues_path = root / "issues.json"
            issues_path.write_text(
                json.dumps([
                    {
                        "number": 1032,
                        "title": "Pure SafeLoader resolves !-tagged empty scalar to None",
                        "body": "Empty tagged scalar should return '' instead of None.",
                        "html_url": "https://github.com/yaml/pyyaml/issues/1032",
                    }
                ]),
                encoding="utf-8",
            )

            async def handler(request: httpx.Request) -> httpx.Response:
                body_req = json.loads(request.content)
                prompt_text = body_req["messages"][0]["content"]
                reply = "APPROVE" if "Budget Reviewer" in prompt_text else "Check scalar tag resolution."
                return httpx.Response(200, json={
                    "id": "resp-tools",
                    "created": 1,
                    "object": "chat.completion",
                    "model": "asi1-mini",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
                    "usage": {
                        "prompt_tokens": 100,
                        "completion_tokens": 20,
                        "total_tokens": 120,
                        "prompt_tokens_details": {"cached_tokens": 0},
                    },
                })

            client = AsyncOpenAI(
                api_key="test-key",
                base_url="https://metering.example/v1",
                max_retries=0,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            )
            self.addAsyncCleanup(client.close)

            tickets, issues_by_id = repo_demo.load_repo_tickets(db_path, "yaml/pyyaml", issues_path)
            tid = repo_demo.ticket_id_for("yaml/pyyaml", 1032)
            service = MeteredService(BudgetLedger(db_path), client=client, tickets=tickets)
            service.set_budget("sender-1", tid, "0.20")

            def fake_hydrogen(agy_bin, prompt, timeout=180, *, cwd=None, allow_tools=False):
                if allow_tools and cwd is not None:
                    (cwd / "pkg" / "mod.py").write_text("def greet():\n    return 'fixed'\n", encoding="utf-8")
                    return "Fixed pkg/mod.py and verified."
                return "PASS\nClean fix."

            with (
                patch.object(repo_demo, "run_hydrogen", side_effect=fake_hydrogen),
                patch.object(
                    repo_demo,
                    "run_sandbox_checks",
                    side_effect=lambda *a, baseline=False, **kw: (
                        (True, "No repro\n", "") if baseline else (True, "", "TESTS: 1280\n")
                    ),
                ),
            ):
                run, rc = await repo_demo.execute_repo_run(
                    service=service,
                    history=History(db_path),
                    owner="owner-1",
                    sender="sender-1",
                    repo="yaml/pyyaml",
                    issue=issues_by_id[tid],
                    msg_id="msg-tools-1",
                    checkout=checkout,
                    repro_path=None,
                    context_text="",
                    allowlist=None,
                    patch_out=root / "solution_1032.diff",
                    agy_bin=Path("/usr/bin/agy"),
                    allow_tools=True,
                )
            self.assertEqual(rc, 0)
            assert run is not None
            self.assertEqual(run.state, "succeeded")
            self.assertEqual(run.data["changed_files"], ["pkg/mod.py"])
            self.assertEqual(run.data["test_counts"], "1280 passed")

            with patch.object(
                repo_demo, "run_hydrogen", side_effect=AssertionError("should not re-implement done ticket")
            ):
                repeat_run, repeat_rc = await repo_demo.execute_repo_run(
                    service=service,
                    history=History(db_path),
                    owner="owner-1",
                    sender="sender-1",
                    repo="yaml/pyyaml",
                    issue=issues_by_id[tid],
                    msg_id="msg-tools-2",
                    checkout=checkout,
                    repro_path=None,
                    context_text="",
                    allowlist=None,
                    patch_out=root / "solution_1032.diff",
                    agy_bin=Path("/usr/bin/agy"),
                    allow_tools=True,
                )
            self.assertEqual(repeat_rc, 0)
            assert repeat_run is not None
            self.assertEqual(repeat_run.id, run.id)
