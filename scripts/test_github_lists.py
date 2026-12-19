"""Exercise native Star List reconciliation without writing to GitHub."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("github_lists", ROOT / "scripts/sync-github-lists.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


def remote(index, items=()):
    return sync.RemoteList(f"L{index}", f"Old {index}", f"old-{index}", "", False, list(items))


def item(repo_id, private=False):
    return {"id": repo_id, "nameWithOwner": f"owner/{repo_id}", "isPrivate": private}


def repo(repo_id, category):
    return {"id": repo_id, "name": f"owner/{repo_id}", "category_id": category}


class MockLists(sync.GitHub):
    """Model GitHub's replacement semantics and hard list cap for end-to-end CLI runs."""

    def __init__(self, lists):
        self.lists = {entry.id: entry for entry in lists}
        self.operations = []
        self.peak = len(lists)

    def query(self, query, **variables):
        if query == sync.LIST_ITEMS:
            items = self.lists[variables["id"]].items
            return {"node": {"items": {"nodes": items, "totalCount": len(items),
                                       "pageInfo": {"hasNextPage": False}}}}
        if "mutation" not in query:
            nodes = [{
                "id": e.id, "name": e.name, "slug": e.slug, "description": e.description,
                "isPrivate": e.is_private,
            } for e in self.lists.values()]
            return {"viewer": {"login": "OWNER", "lists": {"nodes": nodes}}}
        fields = variables["input"]
        mutation = query.split("{ ")[1].split("(")[0]
        self.operations.append((mutation, fields))
        if mutation in ("updateUserList", "createUserList"):
            if mutation == "createUserList":
                if len(self.lists) >= 32:
                    raise AssertionError("GitHub rejected list 33")
                entry = remote(len(self.lists) + 100)
                self.lists[entry.id] = entry
                self.peak = max(len(self.lists), self.peak)
            else:
                entry = self.lists[fields["listId"]]
            entry.name = fields["name"]
            entry.description = fields["description"]
            entry.is_private = fields["isPrivate"]
            return {mutation: {"list": {"id": entry.id}}}
        if mutation == "deleteUserList":
            del self.lists[fields["listId"]]
        elif mutation == "updateUserListsForItem":
            for entry in self.lists.values():
                entry.items = [i for i in entry.items if i["id"] != fields["itemId"]]
            for list_id in fields["listIds"]:
                self.lists[list_id].items.append(item(fields["itemId"]))
        else:
            raise AssertionError(mutation)
        return {mutation: {"clientMutationId": None}}


class ListTests(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads((ROOT / "docs/stars/catalog.json").read_text())
        self.catalog["account"] = "owner"
        self.desired = sync.desired_lists(self.catalog)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.catalog_path = Path(self.directory.name) / "catalog.json"
        self.catalog_path.write_text(json.dumps(self.catalog))
        self.stars_path = self.catalog_path.with_name("stars.json")
        self.snapshot([])

    def snapshot(self, repos):
        self.stars_path.write_text(json.dumps({"account": "owner", "repositories": repos}))

    def run_cli(self, api, *args):
        out, err = StringIO(), StringIO()
        with (patch.dict(os.environ, GH_TOKEN="mock"), patch.object(sync.GitHub, "query", api.query),
              redirect_stdout(out), redirect_stderr(err)):
            status = sync.main(["--catalog", str(self.catalog_path), "--stars", str(self.stars_path), *args])
        return status, out.getvalue(), err.getvalue()

    def test_migration_and_idempotency(self):
        old = [remote(i, [item(f"stale-{i}")]) for i in range(21)]
        for entry, category in zip(old[:3], self.desired):
            entry.name, entry.description = category.name, category.description
        api = MockLists(old)
        repos = [repo(f"r{i}", category.category_id) for i, category in enumerate(self.desired)]
        self.snapshot(repos)
        self.assertEqual(self.run_cli(api, "--check")[0], 1)
        status, out, _ = self.run_cli(api, "--dry-run")
        self.assertEqual(status, 0)
        self.assertIn("owner/stale-20", out)
        self.assertEqual(api.operations, [])
        self.assertEqual(self.run_cli(api, "--apply")[0], 0)
        operations = [name for name, _ in api.operations]
        self.assertEqual(operations, ["updateUserList"] * 18 + ["createUserList"] * 5
                         + ["updateUserListsForItem"] * 47)
        self.assertIn(("updateUserListsForItem", {"itemId": "stale-20", "listIds": []}), api.operations)
        self.assertEqual(api.peak, 26)
        by_name = {e.name: e for e in api.lists.values()}
        for i, category in enumerate(self.desired):
            self.assertEqual(by_name[category.name].items, [item(f"r{i}")])
        api.operations.clear()
        self.assertEqual(self.run_cli(api)[0], 0)
        self.assertEqual(self.run_cli(api, "--apply")[0], 0)
        self.assertEqual(api.operations, [])

    def test_private_obsolete_preserved_unless_forced(self):
        private = remote(0, [item("secret", private=True)])
        old = remote(1)
        plan = sync.plan_sync(self.desired[:1], [private, old], [])
        self.assertEqual(plan.preserved_obsolete, [(private, ["owner/secret"])])
        self.assertEqual(plan.to_update, [(old, self.desired[0])])
        self.assertEqual(plan.to_delete, [])
        plan = sync.plan_sync(self.desired[:1], [private, old], [], force_prune=True)
        self.assertEqual(plan.to_update, [(private, self.desired[0])])
        self.assertEqual(plan.to_delete, [old])
        self.assertEqual(plan.item_updates, [])
        api = MockLists([private, old])
        sync.apply_plan(api, plan, 2)
        self.assertEqual(list(api.lists), [private.id])
        self.assertEqual(private.items, [item("secret", private=True)])

    def test_no_partial_apply_if_private_lists_block_capacity(self):
        api = MockLists([remote(i, [item(str(i), private=True)]) for i in range(8)])
        status, _, error = self.run_cli(api, "--apply")
        self.assertNotEqual(status, 0)
        self.assertIn("32-list limit", error)
        self.assertEqual(api.operations, [])

    def test_unsorted_is_drift_but_not_an_item_mutation(self):
        self.snapshot([repo("pending", "unsorted")])
        api = MockLists([remote(1, [item("pending")])])
        self.assertEqual(self.run_cli(api, "--apply")[0], 0)
        api.operations.clear()
        self.assertEqual(self.run_cli(api, "--check")[0], 1)
        self.assertIn("Skip unsorted owner/pending", self.run_cli(api, "--dry-run")[1])
        self.assertEqual(self.run_cli(api, "--apply")[0], 0)
        self.assertEqual(api.operations, [])
        self.assertEqual(api.lists["L1"].items, [item("pending")])

    def test_matching_priority_and_duplicate_memberships(self):
        first, second, third = self.desired[:3]
        exact = remote(2, [item("r")])
        exact.name, exact.slug = second.name, first.slug
        exact.description, exact.is_private = second.description, True
        slug = remote(1, [item("r")])
        slug.slug = first.slug
        normalized = remote(3)
        normalized.name = "  ⭐ " + third.name.split(" ", 1)[1].upper()
        plan = sync.plan_sync([first, second, third], [exact, slug, normalized],
                              [repo("r", second.category_id)])
        self.assertEqual(plan.to_update, [(slug, first), (exact, second), (normalized, third)])
        self.assertEqual(plan.item_updates, [("r", "owner/r", ["L1", "L2"], ["L2"])])

    def test_pagination_can_discover_private_items_on_last_page(self):
        api = MockLists([remote(1, [item(str(i)) for i in range(100)])])
        viewer = api.query(sync.LISTS)
        first_page = api.query(sync.LIST_ITEMS, id="L1")
        page = first_page["node"]["items"]
        page.update(pageInfo={"hasNextPage": True, "endCursor": "after-100"}, totalCount=101)
        last_page = {"node": {"items": {"nodes": [item("secret", True)], "totalCount": 101,
                                         "pageInfo": {"hasNextPage": False}}}}
        client = sync.GitHub("mock")
        with patch.object(client, "query", side_effect=[viewer, first_page, last_page]) as query:
            lists = sync.remote_lists(client, "owner")
            query.assert_called_with(sync.LIST_ITEMS, id="L1", cursor="after-100")
        self.assertEqual(len(sync.plan_sync(self.desired, lists, []).preserved_obsolete), 1)

    def test_token_owner_and_category_ceiling(self):
        with self.assertRaisesRegex(ValueError, "Token belongs"):
            sync.remote_lists(MockLists([]), "other")
        self.catalog["categories"] *= 2
        with self.assertRaisesRegex(ValueError, "32"):
            sync.desired_lists(self.catalog)

    def test_scope_errors(self):
        error = {"errors": [{"type": "INSUFFICIENT_SCOPES", "message": "scope required"}]}
        client = sync.GitHub("mock")
        def response(document):
            return BytesIO(json.dumps(document).encode())

        with patch.object(sync, "urlopen", return_value=response(error)):
            with self.assertRaisesRegex(sync.MissingScopeError, "gh auth refresh -s user"):
                client.query("mutation")
        for flags, expected in [([], 2), (["--allow-missing-scope"], 0)]:
            viewer = {"data": MockLists([]).query(sync.LISTS)}
            stderr = StringIO()
            with (patch.dict(os.environ, GH_TOKEN="mock"), redirect_stderr(stderr),
                  patch.object(sync, "urlopen", side_effect=[response(viewer), response(error)])):
                status = sync.main(["--apply", "--stars", str(self.stars_path),
                                    "--catalog", str(self.catalog_path), *flags])
            self.assertEqual(status, expected)
            self.assertIn("user scope to GH_STARS_TOKEN", stderr.getvalue())
            self.assertEqual("Warning:" in stderr.getvalue(), bool(flags))

    def test_transient_errors_retry_up_to_four_attempts(self):
        client = sync.GitHub("mock")
        failures = [HTTPError("url", code, "transient", {}, None) for code in (502, 503, 504)]
        with (patch.object(sync, "urlopen", side_effect=[*failures, BytesIO(b'{"data": {}}')]) as call,
              patch.object(sync.time, "sleep") as sleep):
            self.assertEqual(client.query("query"), {})
            self.assertEqual(call.call_count, 4)
            self.assertEqual([x.args[0] for x in sleep.call_args_list], [1, 2, 4])
        with (patch.object(sync, "urlopen", side_effect=HTTPError("url", 429, "slow", {}, None)) as call,
              patch.object(sync.time, "sleep"), self.assertRaises(HTTPError)):
            client.query("query")
        self.assertEqual(call.call_count, 4)


if __name__ == "__main__":
    unittest.main()
