"""Security and retry behavior for the native HITL adapter."""
import importlib.util
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# The delivery worker reads its queue from HITL_QUEUE, defaulting to the node's
# real /var/lib/smart-node/hitl-queue. On a machine that has native HITL installed
# (the build host does, since it adopted the legacy service) that directory exists
# and the test user cannot stat inside it, so a test that never meant to touch it
# died with PermissionError. Point every test at a private queue before the modules
# are loaded.
os.environ["HITL_QUEUE"] = tempfile.mkdtemp(prefix="hitl-queue-test-")
# The bridge checks a request's form with the caller's rules, in the file beside
# the caller program: the tree's own copy here, not an installed one.
os.environ["HITL_CALLER"] = str(ROOT.parent / "hitl-upstream" / "caller" / "hitl.py")


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = load("hitl_bridge", "bridge.py")
# The tests above StudioModeTest are about the signing page (device mode); the
# node default is the Studio, tested on its own below.
bridge.MODE = "device"
delivery = load("hitl_delivery", "deliver.py")
bindings = load("hitl_bindings", "recipient_bindings.py")


class RecipientBindingsTest(unittest.TestCase):
    def test_only_operator_file_resolves_actor(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bindings.json"
            path.write_text('{"owner": "alex"}')
            path.chmod(0o640)
            self.assertEqual(bindings.resolve("owner", path), "alex")
            self.assertIsNone(bindings.resolve("other", path))
            path.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "writable"):
                bindings.resolve("owner", path)

    def test_binding_requires_pinned_recipient_and_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "bindings.json"
            path.write_text("{}")
            path.chmod(0o640)
            state = root / "caller"
            (state / "pins").mkdir(parents=True)
            with patch.object(bindings.os, "geteuid", return_value=1000):
                with self.assertRaises(PermissionError):
                    bindings.bind("owner", "alex", path=path, state=state)
            with patch.object(bindings.os, "geteuid", return_value=0):
                with self.assertRaisesRegex(ValueError, "not pinned"):
                    bindings.bind("owner", "alex", path=path, state=state)
            (state / "pins/owner.json").write_text('{"recipient_id": "owner"}')
            with patch.object(bindings.os, "geteuid", return_value=0), patch.object(
                bindings.os, "chown"
            ), patch.object(bindings.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=123)):
                bindings.bind("owner", "alex", path=path, state=state)
            self.assertEqual(bindings.resolve("owner", path), "alex")

    def test_agent_supplied_actor_is_ignored_without_binding(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(bridge, "QUEUE", Path(temp) / "bridge"), patch.object(
                bridge, "recipient_actor", return_value=None
            ), patch.object(bridge, "_run", side_effect=AssertionError("signed request created")):
                result = bridge._ask("alice", {"recipient": "owner",
                                               "recipient_actor_id": "mallory",
                                               "title": "Go?", "text": "Deploy",
                                               "reference": "task:7"})
            self.assertEqual(result["status"], "error")
            self.assertIn("binding", result["reason"])


class PeerIdentityTest(unittest.TestCase):
    def setUp(self):
        binding = patch.object(bridge, "recipient_actor", return_value="owner")
        binding.start()
        self.addCleanup(binding.stop)

    def test_queue_record_is_group_readable_but_caller_state_is_private(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            private = root / "caller" / "manifest.json"
            shared = root / "queue" / "requests" / "request.json"
            bridge._save(private, {"secret": "test"})
            bridge._save(shared, {"request_id": "test"}, shared=True)
            self.assertEqual(os.stat(private).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(shared).st_mode & 0o777, 0o640)

    def test_consumed_reply_is_recovered_after_crash(self):
        with tempfile.TemporaryDirectory() as temp:
            rid = "d" * 36
            root = Path(temp)
            path = root / "bridge/requests" / f"{rid}.json"
            bridge._save(path, {"request_id": rid, "agent": "alice", "reference": "task:7"})

            def fake_run(command, _rid):
                if command == "check":
                    return {"status": "answered", "request_id": rid,
                            "caller_ref": "task:7", "consumed": True}
                return {"status": "rejected", "reason": "replay"}

            with patch.object(bridge, "QUEUE", root / "bridge"), patch.object(bridge, "_run", fake_run):
                bridge.settle(path)
                result = json.loads((root / "bridge/delivery" / f"{rid}.json").read_text())
            self.assertEqual(result["result"]["status"], "answered")

    def test_agent_is_kernel_uid_not_json_field(self):
        sock = SimpleNamespace(getsockopt=lambda *_: struct.pack("3i", 8, 1234, 20))
        with patch.object(bridge.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="agent-alice")):
            self.assertEqual(bridge._actor(sock), "alice")
        with patch.object(bridge.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="root")):
            self.assertIsNone(bridge._actor(sock))

    def test_request_owner_cannot_be_spoofed(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(bridge, "QUEUE", Path(temp) / "bridge"):
                path = Path(temp) / "bridge/requests/" / ("a" * 36 + ".json")
                bridge._save(path, {"agent": "alice"})
                self.assertIsNotNone(bridge._owner("a" * 36, "alice"))
                self.assertIsNone(bridge._owner("a" * 36, "bob"))

    def test_pending_link_can_be_recovered_only_by_the_asking_agent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rid = "a" * 36
            path = root / "requests" / f"{rid}.json"
            bridge._save(path, {"request_id": rid, "agent": "alice",
                                "reference": "task:7", "recipient_actor_id": "owner",
                                "link": "https://hitl.example.com/r/demo"})
            with patch.object(bridge, "QUEUE", root), patch.object(
                bridge, "_run", return_value={"status": "pending"}
            ):
                self.assertEqual(bridge._check("bob", rid)["status"], "error")
                result = bridge._check("alice", rid)
            self.assertEqual(result["link"], "https://hitl.example.com/r/demo")
            self.assertEqual(result["recipient_actor_id"], "owner")

    def test_ask_uses_proved_actor_in_signed_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            captured = {}

            def fake_run(*args):
                captured.update(json.loads(Path(args[3]).read_text()))
                captured["cli_args"] = args
                return {"status": "created", "request_id": "a" * 36,
                        "link": "https://hitl.example.com/r/demo", "expires_at": "later"}

            with patch.object(bridge, "STATE", Path(temp)), patch.object(bridge, "QUEUE", Path(temp) / "bridge"), patch.object(bridge, "_run", fake_run):
                out = bridge.dispatch("alice", {"op": "ask_human", "agent": "bob",
                                                "recipient": "owner", "recipient_actor_id": "mallory",
                                                "title": "Go?",
                                                "text": "Deploy", "reference": "task:7"})
                self.assertEqual(out["status"], "created")
                self.assertEqual(captured["asked_by"], "alice")
                # a request is normal unless the agent marks it important
                self.assertIn("session", captured["cli_args"])
                stored = bridge._owner("a" * 36, "alice")
                self.assertEqual(stored["agent"], "alice")
                self.assertEqual(stored["recipient_actor_id"], "owner")

    def test_existing_signed_request_is_returned_while_binding_is_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bridge._save(root / "requests" / ("a" * 36 + ".json"), {
                "request_id": "a" * 36, "agent": "alice", "reference": "task:7",
                "recipient": "owner", "recipient_actor_id": "original-owner",
                "link": "https://hitl.example.com/r/demo"})
            with patch.object(bridge, "STATE", root), patch.object(bridge, "QUEUE", root), \
                    patch.object(bridge, "recipient_actor", return_value="original-owner"), \
                    patch.object(bridge, "_run", side_effect=AssertionError("duplicate ask")):
                result = bridge._ask("alice", {"recipient": "owner", "title": "Go?",
                                               "text": "Deploy", "reference": "task:7"})
            self.assertEqual(result["request_id"], "a" * 36)
            self.assertEqual(result["recipient_actor_id"], "original-owner")

    def test_request_whose_binding_moved_is_replaced_by_a_fresh_ask(self):
        # The delivery worker refuses an actor that no longer passes its check, so
        # returning the old request again would hold the link for good.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bridge._save(root / "requests" / ("a" * 36 + ".json"), {
                "request_id": "a" * 36, "agent": "alice", "reference": "task:7",
                "recipient": "owner", "recipient_actor_id": "old-actor",
                "link": "https://hitl.example.com/r/old"})
            fresh = {"status": "created", "request_id": "b" * 36,
                     "link": "https://hitl.example.com/r/new", "expires_at": "later"}
            with patch.object(bridge, "STATE", root), patch.object(bridge, "QUEUE", root), \
                    patch.object(bridge, "recipient_actor", return_value="new-actor"), \
                    patch.object(bridge, "_run", return_value=fresh) as run:
                result = bridge._ask("alice", {"recipient": "owner", "title": "Go?",
                                               "text": "Deploy", "reference": "task:7"})
            run.assert_called_once()
            self.assertEqual(result["request_id"], "b" * 36)
            self.assertEqual(result["recipient_actor_id"], "new-actor")

    def test_session_policy_is_explicit_and_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            seen = []

            def fake_run(*args):
                seen.extend(args)
                return {"status": "hold", "reason": "offline"}

            with patch.object(bridge, "STATE", Path(temp)), patch.object(bridge, "QUEUE", Path(temp) / "bridge"), patch.object(bridge, "_run", fake_run):
                bridge._ask("alice", {"recipient": "owner", "recipient_actor_id": "owner",
                                      "title": "Choose", "text": "A or B", "reference": "task:7",
                                      "assurance": "session", "max_session_hours": 4})
            self.assertIn("4h", seen)

    def test_crash_after_signed_creation_recovers_queue_without_second_ask(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state, queue = root / "state", root / "queue"
            (state / "requests").mkdir(parents=True)
            rid = "f" * 36
            local = {"request_id": rid, "body": {"caller_ref": "task:7",
                                                   "recipient_id": "owner"},
                     "link": "https://hitl.example.com/r/demo"}
            (state / "requests" / f"{rid}.json").write_text(json.dumps(local))
            with patch.object(bridge, "STATE", state), patch.object(bridge, "QUEUE", queue), \
                    patch.object(bridge, "_run", side_effect=AssertionError("second ask")):
                intent = bridge._intent_path("alice", "task:7")
                bridge._save(intent, {"agent": "alice", "reference": "task:7",
                                      "recipient": "owner", "recipient_actor_id": "owner",
                                      "title": "Go?", "started_at": time.time() - 1})
                result = bridge._ask("alice", {"recipient": "owner",
                                               "recipient_actor_id": "owner",
                                               "title": "Go?", "text": "Deploy",
                                               "reference": "task:7"})
                self.assertEqual(result["request_id"], rid)
                self.assertEqual(bridge._owner(rid, "alice")["link"], local["link"])
                self.assertFalse(intent.exists())

    def test_second_ask_reuses_pending_signed_request(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bridge._save(root / "requests" / ("a" * 36 + ".json"), {
                "request_id": "a" * 36, "agent": "alice", "reference": "task:7",
                "recipient": "owner", "recipient_actor_id": "owner",
                "link": "https://hitl.example.com/r/demo"})
            with patch.object(bridge, "STATE", root), patch.object(bridge, "QUEUE", root), \
                    patch.object(bridge, "_run", side_effect=AssertionError("duplicate ask")):
                result = bridge._ask("alice", {"recipient": "owner",
                                               "recipient_actor_id": "owner",
                                               "title": "Go?", "text": "Deploy",
                                               "reference": "task:7"})
            self.assertEqual(result["status"], "created")
            self.assertEqual(result["request_id"], "a" * 36)


class DeliveryTest(unittest.TestCase):
    def test_owner_with_legacy_agent_type_receives_question(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            item = {"request_id": "a" * 36, "agent": "alice", "recipient": "owner",
                    "recipient_actor_id": "admin", "reference": "task:7",
                    "title": "Approve release", "text": "Proceed?"}
            path = root / "request.json"
            path.write_text(json.dumps(item))
            task = {"status": "in_progress", "assignee": "alice"}
            calls = []

            def fake_api(method, endpoint, body=None):
                calls.append((method, endpoint, body))
                if endpoint == "/api/hitl/recipient/admin":
                    return {"eligible": True}
                if "/actors/" in endpoint:
                    return {"id": "admin", "type": "agent", "active": True}
                if method == "GET" and endpoint.endswith("/comments"):
                    return []
                if method == "GET":
                    return dict(task)
                if endpoint.endswith("/handoff"):
                    task["assignee"] = body["to_actor"]
                return {}

            with patch.object(delivery, "MARKERS", root / "markers"), patch.object(
                delivery, "QUEUE", root / "queue"
            ), patch.object(delivery, "api", fake_api):
                delivery.process(path)
            self.assertEqual(task["assignee"], "admin")
            self.assertTrue(any(endpoint.endswith("/handoff") for _, endpoint, _ in calls))

    def _studio_run(self, root, item, task, refuse_report=False, refuse_handoff=False):
        """One delivery pass with a fake core-api; returns the calls made."""
        path = root / "request.json"
        path.write_text(json.dumps(item))
        calls = []

        def fake_api(method, endpoint, body=None):
            calls.append((method, endpoint, body))
            if endpoint == "/api/hitl/approval" and refuse_report:
                raise RuntimeError("core-api busy")
            if endpoint == "/api/hitl/recipient/admin":
                return {"eligible": True}
            if "/actors/" in endpoint:
                return {"id": "admin", "active": True}
            if method == "GET" and endpoint.endswith("/comments"):
                return []
            if method == "GET":
                return dict(task)
            if endpoint.endswith("/handoff") and not refuse_handoff:
                task["assignee"] = body["to_actor"]
            return {}

        with patch.object(delivery, "MARKERS", root / "markers"), patch.object(
            delivery, "QUEUE", root / "queue"
        ), patch.object(delivery, "api", fake_api):
            try:
                delivery.process(path)
            except Exception:   # noqa: BLE001 -- the assertions say what mattered
                pass
        return calls

    _ITEM = {"request_id": "d" * 36, "agent": "alice", "recipient": "owner",
             "recipient_actor_id": "admin", "reference": "task:7",
             "title": "Approve release", "text": "Proceed?",
             "link": "https://decide.example.com/r/abc", "expires_at": "2999-01-01T00:00:00Z"}

    def test_the_studio_hears_of_a_request_only_once_the_person_owns_the_task(self):
        # review: a Sign button before the handoff would let an answer
        # through that ask_human told the agent to hold back
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            calls = self._studio_run(root, dict(self._ITEM), {"status": "in_progress", "assignee": "alice"})
            endpoints = [e for _, e, _ in calls]
            self.assertIn("/api/hitl/approval", endpoints)
            handoff = next(i for i, e in enumerate(endpoints) if e.endswith("/handoff"))
            self.assertGreater(endpoints.index("/api/hitl/approval"), handoff)
            report = next(b for _, e, b in calls if e == "/api/hitl/approval")
            self.assertEqual((report["request_id"], report["result"]), ("d" * 36, None))

            refused = self._studio_run(Path(tempfile.mkdtemp(dir=temp)), dict(self._ITEM),
                                       {"status": "in_progress", "assignee": "alice"}, refuse_handoff=True)
            self.assertNotIn("/api/hitl/approval", [e for _, e, _ in refused])

    def test_a_refused_report_holds_no_delivery_back(self):
        with tempfile.TemporaryDirectory() as temp:
            task = {"status": "in_progress", "assignee": "alice"}
            self._studio_run(Path(temp), dict(self._ITEM), task, refuse_report=True)
            self.assertEqual(task["assignee"], "admin")

    def test_a_settled_report_is_repeated_until_core_api_took_it_also_after_delivery(self):
        # review: a report lost to a core-api restart left the Studio
        # offering to sign an answered request until it expired
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            settled = dict(self._ITEM, result={"status": "answered", "request_id": "d" * 36,
                                               "caller_ref": "task:7", "answer": {"choice": "yes"}})
            task = {"status": "in_progress", "assignee": "admin"}
            first = self._studio_run(root, settled, task, refuse_report=True)
            self.assertIn("/api/hitl/approval", [e for _, e, _ in first])
            (root / "markers").mkdir(exist_ok=True)
            (root / "markers" / ("d" * 36 + ".json")).write_text("{}")      # delivered
            again = self._studio_run(root, settled, task)
            reports = [b for _, e, b in again if e == "/api/hitl/approval"]
            self.assertEqual([r["result"]["status"] for r in reports], ["answered"])
            self.assertEqual(len(again), 1)          # nothing else is redone after delivery
            once_more = self._studio_run(root, settled, task)
            self.assertEqual(once_more, [])          # taken: not reported again

    def test_planner_human_type_does_not_admit_unconfigured_actor(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "request.json"
            path.write_text(json.dumps({"request_id": "b" * 36, "agent": "alice",
                                        "recipient": "owner", "recipient_actor_id": "unknown-peer",
                                        "reference": "task:7"}))
            calls = []

            def fake_api(method, endpoint, body=None):
                calls.append((method, endpoint))
                if endpoint == "/api/hitl/recipient/unknown-peer":
                    return {"eligible": False}
                if "/actors/" in endpoint:
                    return {"id": "unknown-peer", "type": "human", "active": True}
                return {"status": "in_progress", "assignee": "alice"}

            with patch.object(delivery, "MARKERS", root / "markers"), patch.object(
                delivery, "QUEUE", root / "queue"
            ), patch.object(delivery, "api", fake_api):
                with self.assertRaisesRegex(ValueError, "not a configured human"):
                    delivery.process(path)
            self.assertFalse(any(method == "POST" for method, _ in calls))

    def test_delivery_uses_narrow_core_api_port(self):
        requests = []

        class Response:
            status = 200

            def read(self):
                return b"{}"

        class Connection:
            def __init__(self, *_args, **_kwargs):
                pass

            def request(self, method, path, body=None, headers=None):
                requests.append((method, path, json.loads(body) if body else None))

            def getresponse(self):
                return Response()

            def close(self):
                pass

        with patch.object(delivery, "UnixConnection", Connection):
            delivery.api("GET", "/api/planner/api/v1/tasks/7")
            delivery.api("GET", "/api/hitl/recipient/admin")
        self.assertEqual(requests, [("POST", "/api/hitl/planner", {
            "method": "GET", "path": "api/v1/tasks/7", "body": None,
        }), ("GET", "/api/hitl/recipient/admin", None)])
        with self.assertRaises(ValueError):
            delivery.api("POST", "/api/agents/alice/wake", {})
        with self.assertRaises(ValueError):
            delivery.api("POST", "/api/hitl/recipient/admin", {})

    def test_answer_for_different_task_is_not_delivered(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rid = "c" * 36
            item = {"request_id": rid, "agent": "alice", "recipient": "owner",
                    "recipient_actor_id": "owner",
                    "reference": "task:7", "result": {"status": "answered",
                    "request_id": rid, "caller_ref": "task:8"}}
            path = root / "answer.json"
            path.write_text(json.dumps(item))
            task = {"status": "in_progress", "assignee": "owner"}
            calls = []

            def fake_api(method, endpoint, body=None):
                calls.append((method, endpoint))
                if endpoint == "/api/hitl/recipient/owner":
                    return {"eligible": True}
                if "/actors/" in endpoint:
                    return {"type": "human", "active": True}
                return dict(task)

            with patch.object(delivery, "MARKERS", root / "markers"), patch.object(delivery, "api", fake_api):
                with self.assertRaises(ValueError):
                    delivery.process(path)
            self.assertFalse(any(method == "POST" for method, _ in calls))

    def test_request_comment_is_not_duplicated_after_lost_response(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            item = {"request_id": "a" * 36, "agent": "alice", "recipient": "owner",
                    "recipient_actor_id": "owner", "reference": "task:7",
                    "title": "Approve release", "text": "Read the release notes"}
            path = root / "request.json"
            path.write_text(json.dumps(item))
            task = {"status": "in_progress", "assignee": "alice"}
            comments = []
            posts = []

            def fake_api(method, endpoint, body=None):
                if endpoint == "/api/hitl/recipient/owner":
                    return {"eligible": True}
                if "/actors/" in endpoint:
                    return {"type": "human", "active": True}
                if method == "GET" and endpoint.endswith("/comments"):
                    return list(comments)
                if method == "GET":
                    return dict(task)
                if endpoint.endswith("/comments"):
                    posts.append(body)
                    comments.append(body)
                    raise RuntimeError("response lost after Planner commit")
                if endpoint.endswith("/handoff"):
                    task["assignee"] = body["to_actor"]
                return {}

            with patch.object(delivery, "MARKERS", root / "markers"), patch.object(
                delivery, "api", fake_api
            ):
                with self.assertRaisesRegex(RuntimeError, "response lost"):
                    delivery.process(path)
                delivery.process(path)
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0]["comment_type"], "workflow:request")
            self.assertEqual(task["assignee"], "owner")

    def test_verified_answer_is_recorded_then_resumed_once(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rid = "b" * 36
            request = {"request_id": rid, "agent": "alice", "recipient": "owner",
                       "recipient_actor_id": "owner",
                       "reference": "task:7", "title": "Approve release",
                       "text": "Review the release notes"}
            asked = root / "requests.json"
            asked.write_text(json.dumps(request))
            answered = root / "answer.json"
            answered.write_text(json.dumps({**request, "result": {
                "status": "answered", "request_id": rid, "caller_ref": "task:7",
                "answer": {"choice": "approve"}, "proof_token": "hitl-proof-v1.test",
            }}))
            task = {"status": "in_progress", "assignee": "alice"}
            calls = []

            def fake_api(method, path, body=None):
                calls.append((method, path, body))
                if path == "/api/hitl/recipient/owner":
                    return {"eligible": True}
                if "/actors/" in path:
                    return {"type": "human", "active": True}
                if method == "GET" and path.endswith("/comments"):
                    return []
                if method == "GET":
                    return dict(task)
                if method == "POST" and path.endswith("/handoff"):
                    self.assertEqual(task["assignee"], body["from_actor"])
                    task["assignee"] = body["to_actor"]
                return {}

            with patch.object(delivery, "MARKERS", root / "markers"), patch.object(delivery, "QUEUE", root / "queue"), patch.object(delivery, "api", fake_api):
                delivery.process(asked)
                self.assertEqual(task["status"], "in_progress")
                self.assertEqual(task["assignee"], "owner")
                delivery.process(answered)
                self.assertEqual(task["status"], "in_progress")
                self.assertEqual(task["assignee"], "alice")
                count = len(calls)
                delivery.process(answered)
                self.assertEqual(len(calls), count)
                comments = [body for method, path, body in calls
                            if method == "POST" and path.endswith("/comments")]
                self.assertEqual([c["comment_type"] for c in comments],
                                 ["workflow:request", "workflow:answer"])
                self.assertIn("Review the release notes", comments[0]["content"])
                self.assertIn("hitl-proof-v1.test", comments[1]["content"])
                handoffs = [body for method, path, body in calls
                            if method == "POST" and path.endswith("/handoff")]
                self.assertEqual(len(handoffs), 2)
                self.assertTrue(all(handoff["notify"] is False for handoff in handoffs))
                wakes = [call for call in calls if call[0] == "POST" and call[1] == "/api/hitl/wake"]
                self.assertEqual(len(wakes), 1)
                request_post = next(i for i, call in enumerate(calls)
                                    if call[0] == "POST" and call[1].endswith("/comments"))
                handoff_post = next(i for i, call in enumerate(calls)
                                    if call[0] == "POST" and call[1].endswith("/handoff"))
                self.assertLess(request_post, handoff_post)

    def test_retry_after_comment_commit_does_not_duplicate_answer(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rid = "e" * 36
            item = {"request_id": rid, "agent": "alice", "recipient": "owner",
                    "recipient_actor_id": "owner", "reference": "task:7",
                    "result": {"status": "answered", "request_id": rid,
                               "caller_ref": "task:7", "answer": {"choice": "approve"}}}
            path = root / "answer.json"
            path.write_text(json.dumps(item))
            task = {"status": "in_progress", "assignee": "owner"}
            comments = []
            posts = []

            def fake_api(method, endpoint, body=None):
                if endpoint == "/api/hitl/recipient/owner":
                    return {"eligible": True}
                if "/actors/" in endpoint:
                    return {"type": "human", "active": True}
                if method == "GET" and endpoint.endswith("/comments"):
                    return list(comments)
                if method == "GET":
                    return dict(task)
                if endpoint.endswith("/comments"):
                    posts.append(body)
                    comments.append(body)
                    if body["comment_type"] == "workflow:answer":
                        raise RuntimeError("response lost after Planner commit")
                elif method == "POST" and endpoint.endswith("/handoff"):
                    self.assertEqual(task["assignee"], body["from_actor"])
                    task["assignee"] = body["to_actor"]
                return {}

            with patch.object(delivery, "MARKERS", root / "markers"), patch.object(delivery, "api", fake_api):
                with self.assertRaisesRegex(RuntimeError, "response lost"):
                    delivery.process(path)
                delivery.process(path)
            self.assertEqual([p["comment_type"] for p in posts],
                             ["workflow:request", "workflow:answer"])
            self.assertEqual(task["status"], "in_progress")


class StudioModeTest(unittest.TestCase):
    """Task 6190: the person answers in the Studio. The bridge queues the
    request without the HITL server; the delivery worker hands the task over,
    reads the answer from core-api and delivers it exactly like a signed one."""

    def _ask(self, root, payload):
        with patch.object(bridge, "MODE", "studio"), patch.object(bridge, "QUEUE", root), \
                patch.object(bridge, "recipient_actor", return_value="admin"), \
                patch.object(bridge, "_run", side_effect=AssertionError("the HITL server was asked")):
            return bridge._ask("alice", {"recipient": "owner", "title": "Reply?", "text": "Draft",
                                         "reference": "task:7", **payload})

    def test_a_studio_request_is_queued_without_the_hitl_server_and_is_normal_by_default(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = self._ask(root, {"choices": [{"value": "publish", "label": "Publish"},
                                               {"value": "skip", "label": "Skip"}]})
            self.assertEqual((out["status"], out["mode"], out["link"]), ("created", "studio", None))
            item = json.loads((root / "requests" / f"{out['request_id']}.json").read_text())
            self.assertEqual((item["mode"], item["assurance"]), ("studio", "session"))
            self.assertEqual([c["value"] for c in item["choices"]], ["publish", "skip"])
            # asking again for the same task returns the same request
            self.assertEqual(self._ask(root, {})["request_id"], out["request_id"])
            # an important one keeps its level
            other = self._ask(root, {"reference": "task:8", "assurance": "fresh"})
            item = json.loads((root / "requests" / f"{other['request_id']}.json").read_text())
            self.assertEqual(item["assurance"], "fresh")

    def test_a_request_is_a_form_kept_whole_for_the_studio(self):
        # what the person sees, in order, and what they fill in
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            quote = {"type": "quote", "text": "Managers become the bottleneck.", "cite": "@maria on X",
                     "url": "https://x.com/maria/status/1"}
            reply = {"name": "reply", "label": "Reply", "type": "select", "display": "list", "required": True,
                     "options": [{"value": "a", "label": "Variant A", "note": "Перевод. Почему: ..."},
                                 {"value": "b", "label": "Variant B"}]}
            out = self._ask(root, {"blocks": [quote], "fields": [reply],
                                   "choices": [{"value": "publish", "label": "Publish"},
                                               {"value": "cancel", "label": "Skip"}]})
            item = json.loads((root / "requests" / f"{out['request_id']}.json").read_text())
            m = item["manifest"]
            self.assertEqual(m["blocks"], [{"type": "text", "text": "Draft"}, quote])
            self.assertEqual(m["answers"]["fields"], [reply])
            self.assertEqual([c["value"] for c in m["answers"]["choices"]], ["publish", "cancel"])
            self.assertEqual((m["title"], m["asked_by"]), ("Reply?", "alice"))

    def test_a_form_the_engine_would_not_take_is_refused_with_why(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for n, (payload, why) in enumerate((
                    ({"fields": [{"name": "x", "label": "X", "type": "radio"}]}, "known type"),
                    ({"fields": [{"name": "x", "label": "X", "type": "text", "display": "list"}]}, "select only"),
                    ({"blocks": [{"type": "video", "ref": "clip"}]}, "attachment"),
                    ({"blocks": [{"type": "banner", "text": "x"}]}, "unknown block"),
                    ({"blocks": [{"type": "quote", "text": "x", "url": "http://x"}]}, "https"),
                    ({"blocks": "text"}, "list"),
                    ({"fields": [{"name": "x", "label": "X", "type": "select", "display": "list",
                                  "options": [{"value": "a", "label": "A", "note": 5}]}]}, "note"))):
                out = self._ask(root, {"reference": f"task:{100 + n}", **payload})
                self.assertEqual(out["status"], "error", payload)
                self.assertIn(why, out["reason"])
            self.assertFalse((root / "requests").exists() and any((root / "requests").iterdir()))

    _PIC = "6f1c2d3e-0a1b-4c2d-8e3f-123456789abc"

    def test_pictures_to_pick_from_are_kept_in_the_form(self):
        # "make variants, I pick one": the pictures are files on the task, named by ref;
        # a list option and an image block name them
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pics = [{"ref": f"v{i}", "id": self._PIC[:-1] + str(i), "type": "image/webp", "name": f"v{i}.webp"}
                    for i in range(3)]
            pick = {"name": "style", "label": "Style", "type": "select", "display": "list", "required": True,
                    "options": [{"value": f"v{i}", "label": f"Style {i}", "image": f"v{i}"} for i in range(3)]}
            out = self._ask(root, {"attachments": pics, "fields": [pick],
                                   "blocks": [{"type": "image", "ref": "v0"}],
                                   "choices": [{"value": "use", "label": "Use this"},
                                               {"value": "cancel", "label": "Not now"}]})
            self.assertEqual(out["status"], "created", out)
            m = json.loads((root / "requests" / f"{out['request_id']}.json").read_text())["manifest"]
            self.assertEqual(m["attachments"], pics)
            self.assertEqual(m["answers"]["fields"], [pick])

    def test_pictures_that_do_not_fit_are_refused_with_why(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pic = {"ref": "a", "id": self._PIC, "type": "image/png"}
            lst = lambda img: [{"name": "s", "label": "S", "type": "select", "display": "list",
                                "options": [{"value": "a", "label": "A", "image": img}]}]
            for n, (payload, why) in enumerate((
                    ({"attachments": [{**pic, "type": "application/pdf"}]}, "picture type"),
                    ({"attachments": [{**pic, "id": "../etc/passwd"}]}, "attachment id"),
                    ({"attachments": [pic, pic]}, "used twice"),
                    ({"attachments": [pic] * 25}, "at most 24"),
                    ({"attachments": [pic], "fields": lst("b")}, "not attached"),
                    ({"attachments": [pic], "blocks": [{"type": "video", "ref": "a"}]}, "image block"),
                    ({"blocks": [{"type": "image", "ref": "a"}]}, "missing attachment"))):
                out = self._ask(root, {"reference": f"task:{200 + n}", **payload})
                self.assertEqual(out["status"], "error", payload)
                self.assertIn(why, out["reason"])

    def test_pictures_are_refused_where_the_signing_page_asks(self):
        with patch.object(bridge, "MODE", "device"):
            got = bridge._manifest("alice", "Pick", "", [{"value": "a", "label": "A"}, {"value": "cancel", "label": "No"}],
                                   None, None, [{"ref": "a", "id": self._PIC, "type": "image/png"}])
        self.assertIn("Studio only", got)

    def test_a_question_from_a_chat_is_queued_with_its_chat(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            desk = "desk:0b1c2d3e-0a1b-4c2d-8e3f-123456789abc"
            out = self._ask(root, {"reference": desk})
            self.assertEqual(out["status"], "created", out)
            item = json.loads((root / "requests" / f"{out['request_id']}.json").read_text())
            self.assertEqual(item["reference"], desk)
        with patch.object(bridge, "MODE", "device"):
            got = bridge._ask("alice", {"recipient": "owner", "title": "Q", "text": "", "reference": desk})
        self.assertIn("Studio only", got["reason"])

    def test_a_chat_question_is_reported_and_done_when_answered_without_any_task(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            item = {**self._ITEM, "reference": "desk:0b1c2d3e-0a1b-4c2d-8e3f-123456789abc"}
            calls = []

            def fake_api(method, endpoint, body=None):
                calls.append((method, endpoint, body))
                if endpoint.startswith("/api/hitl/approval/"):
                    return {"status": state}
                return {}
            path = root / "request.json"
            path.write_text(json.dumps(item))
            with patch.object(delivery, "MARKERS", root / "markers"), patch.object(delivery, "api", fake_api):
                state = "pending"
                delivery.process(path)
                self.assertFalse((root / "markers").exists())
                state = "answered"
                delivery.process(path)
            self.assertTrue((root / "markers" / ("c" * 36 + ".json")).exists())
            self.assertFalse(any("/planner/" in e or e == "/api/hitl/wake" for _, e, _ in calls))

    def test_the_watcher_leaves_a_studio_request_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "requests" / ("e" * 36 + ".json")
            bridge._save(path, {"request_id": "e" * 36, "agent": "alice", "reference": "task:7",
                                "mode": "studio"})
            with patch.object(bridge, "QUEUE", root), \
                    patch.object(bridge, "_run", side_effect=AssertionError("asked the HITL server")):
                bridge.settle(path)
            self.assertFalse((root / "delivery").exists())

    def _pass(self, root, item, task, outcome):
        path = root / "request.json"
        path.write_text(json.dumps(item))
        calls = []

        def fake_api(method, endpoint, body=None):
            calls.append((method, endpoint, body))
            if endpoint == "/api/hitl/recipient/admin":
                return {"eligible": True}
            if "/actors/" in endpoint:
                return {"id": "admin", "active": True}
            if endpoint.startswith("/api/hitl/approval/"):
                return dict(outcome)
            if method == "GET" and endpoint.endswith("/comments"):
                return []
            if method == "GET":
                return dict(task)
            if endpoint.endswith("/handoff"):
                task["assignee"] = body["to_actor"]
            return {}

        with patch.object(delivery, "MARKERS", root / "markers"), \
                patch.object(delivery, "QUEUE", root / "queue"), patch.object(delivery, "api", fake_api):
            delivery.process(path)
        return calls

    _ITEM = {"request_id": "c" * 36, "agent": "alice", "recipient": "owner",
             "recipient_actor_id": "admin", "reference": "task:7", "title": "Reply?",
             "text": "Draft", "link": None, "expires_at": "2999-01-01T00:00:00Z",
             "mode": "studio", "assurance": "session",
             "choices": [{"value": "publish", "label": "Publish"}]}

    def test_a_waiting_studio_request_is_handed_over_and_reported_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as temp:
            task = {"id": 7, "assignee": "alice", "status": "in_progress"}
            calls = self._pass(Path(temp), self._ITEM, task, {"status": "pending"})
            self.assertEqual(task["assignee"], "admin")
            reports = [b for m, e, b in calls if e == "/api/hitl/approval"]
            self.assertEqual(reports[-1]["mode"], "studio")
            self.assertFalse(any(e == "/api/hitl/wake" for _, e, _ in calls))

    def test_an_answer_given_in_the_studio_wakes_the_agent_the_same_way(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            task = {"id": 7, "assignee": "alice", "status": "in_progress"}
            self._pass(root, self._ITEM, task, {"status": "pending"})
            answered = {"request_id": "c" * 36, "status": "answered",
                        "answer": {"choice": "publish", "comment": ""},
                        "decided_at": "2026-11-29T20:00:00+00:00", "assurance": "session",
                        "confirmed_by": "studio-signin-passkey",
                        "confirmation": "confirmed in the Studio by admin, signed in with a passkey"}
            calls = self._pass(root, self._ITEM, task, answered)
            comment = next(b for m, e, b in calls if m == "POST" and e.endswith("/comments")
                           and b["comment_type"] == "workflow:answer")
            content = json.loads(comment["content"])
            self.assertEqual(content["answer"]["choice"], "publish")
            self.assertIn("passkey", content["confirmation"])
            self.assertEqual(task["assignee"], "alice")
            self.assertTrue(any(e == "/api/hitl/wake" for _, e, _ in calls))
            self.assertTrue((root / "markers" / ("c" * 36 + ".json")).exists())

    def test_a_question_on_a_closed_task_is_withdrawn_and_wakes_nobody(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            task = {"id": 7, "assignee": "admin", "status": "closed", "state": "closed"}
            calls = self._pass(root, self._ITEM, task, {"status": "pending"})
            reports = [b for m, e, b in calls if e == "/api/hitl/approval"]
            self.assertEqual(len(reports), 1)
            self.assertTrue(reports[0]["withdrawn"])
            self.assertEqual(reports[0]["result"], {"status": "expired"})
            self.assertFalse(any(e == "/api/hitl/wake" or e.endswith("/handoff") for _, e, _ in calls))
            self.assertTrue((root / "markers" / ("c" * 36 + ".json")).exists())
            # and the next pass leaves it alone
            calls = self._pass(root, self._ITEM, task, {"status": "pending"})
            self.assertFalse(any(e == "/api/hitl/approval" for _, e, _ in calls))

    def test_the_delivery_port_admits_the_outcome_read_and_nothing_wider(self):
        with self.assertRaises(ValueError):
            delivery.api("GET", "/api/approvals")
        with self.assertRaises(ValueError):
            delivery.api("POST", "/api/approvals/" + "c" * 36 + "/answer")


if __name__ == "__main__":
    unittest.main()
