#!/usr/bin/env python3
"""Reconcile native GitHub Star Lists with the public star catalog."""
import argparse
from collections import defaultdict
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

LIMIT = 32
ITEMS = """nodes { ... on Repository { id nameWithOwner isPrivate } }
           pageInfo { hasNextPage endCursor } totalCount"""
LISTS = """query Lists { viewer { login lists(first:100) { nodes {
    id name slug description isPrivate
} } } }"""
LIST_ITEMS = """query Items($id:ID!, $cursor:String) {
    node(id:$id) { ... on UserList { items(first:100, after:$cursor) { %s } } }
}""" % ITEMS


class MissingScopeError(RuntimeError):
    pass


class GitHub:
    def __init__(self, token):
        self.token = token

    def query(self, query, **variables):
        body = json.dumps({"query": query, "variables": variables}).encode()
        request = Request("https://api.github.com/graphql", data=body, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
        })
        for attempt in range(4):
            try:
                with urlopen(request, timeout=60) as response:
                    result = json.load(response)
                break
            except HTTPError as error:
                error.close()
                if error.code not in (429, 502, 503, 504) or attempt == 3:
                    raise
                time.sleep(2 ** attempt)
        errors = result.get("errors", [])
        if any("INSUFFICIENT_SCOPES" in (err.get("type"), err.get("extensions", {}).get("code"))
               for err in errors):
            raise MissingScopeError("GitHub requires the user scope. Run gh auth refresh -s user "
                                    "and add the user scope to GH_STARS_TOKEN for CI.")
        if errors:
            raise RuntimeError("GitHub GraphQL: " + ", ".join(err["message"] for err in errors))
        return result["data"]

    def mutate(self, operation, input_type, selection, **fields):
        query = f"mutation($input:{input_type}!) {{ {operation}(input:$input) {{ {selection} }} }}"
        return self.query(query, input=fields)[operation]


@dataclass
class DesiredList:
    category_id: str
    slug: str
    name: str
    description: str


@dataclass
class RemoteList:
    id: str
    name: str
    slug: str
    description: str
    is_private: bool
    items: list[dict]


@dataclass
class SyncPlan:
    to_create: list[DesiredList] = field(default_factory=list)
    to_update: list[tuple[RemoteList, DesiredList]] = field(default_factory=list)
    to_delete: list[RemoteList] = field(default_factory=list)
    preserved_obsolete: list[tuple[RemoteList, list[str]]] = field(default_factory=list)
    item_updates: list[tuple[str, str, list[str], list[str]]] = field(default_factory=list)
    unsorted_skipped: list[str] = field(default_factory=list)

    @property
    def has_drift(self):
        return any((self.to_create, self.to_update, self.to_delete,
                    self.item_updates, self.unsorted_skipped))


def desired_lists(catalog):
    if not catalog["categories"]:
        raise ValueError("Cannot sync an empty category catalog")
    if len(catalog["categories"]) > LIMIT:
        raise ValueError(f"GitHub supports at most {LIMIT} Star Lists")
    return [DesiredList(cat["id"], cat["slug"], f"{cat['emoji']} {cat['name']}", cat["description"])
            for cat in catalog["categories"]]


def remote_lists(client, account):
    viewer = client.query(LISTS)["viewer"]
    if viewer["login"].casefold() != account.casefold():
        raise ValueError(f"Token belongs to {viewer['login']}, expected {account}")
    lists = []
    for node in viewer["lists"]["nodes"]:
        items = []
        cursor = None
        while True:
            data = client.query(LIST_ITEMS, id=node["id"], cursor=cursor)
            page = data["node"]["items"]
            items.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            cursor = page["pageInfo"]["endCursor"]
        if (any(not item or "isPrivate" not in item for item in items)
                or len({item["id"] for item in items}) != page["totalCount"]):
            raise ValueError("Incomplete GitHub list inventory. Retry with a token that can read its items.")
        lists.append(RemoteList(node["id"], node["name"], node["slug"], node["description"] or "",
                                node["isPrivate"], items))
    return lists


def normalized(name):
    return re.sub(r"^[^\w]+", "", name).casefold()


def plan_sync(desired, remote, repositories, force_prune=False):
    plan = SyncPlan()
    remaining = {entry.id: entry for entry in remote}
    matches = {}
    for key in (lambda entry: entry.name, lambda entry: entry.slug,
                lambda entry: normalized(entry.name)):
        for category in desired:
            if category.category_id in matches:
                continue
            match = next((entry for entry in remaining.values() if key(entry) == key(category)), None)
            if match:
                matches[category.category_id] = remaining.pop(match.id)

    reusable = []
    for entry in remaining.values():
        private = [item["nameWithOwner"] for item in entry.items if item["isPrivate"]]
        if private and not force_prune:
            plan.preserved_obsolete.append((entry, private))
        else:
            reusable.append(entry)
    missing = [category for category in desired if category.category_id not in matches]
    for category, entry in zip(missing, reusable):
        matches[category.category_id] = entry
    plan.to_create = missing[len(reusable):]
    plan.to_delete = reusable[len(missing):]
    for category in desired:
        entry = matches.get(category.category_id)
        if entry and (entry.name != category.name or entry.description != category.description or entry.is_private):
            plan.to_update.append((entry, category))

    current = defaultdict(set)
    stale_candidates = {}
    private_ids = set()
    managed = {entry.id for entry in matches.values()}
    for entry in remote:
        for item in entry.items:
            repo_id = item["id"]
            if item["isPrivate"]:
                private_ids.add(repo_id)
                continue
            current[repo_id].add(entry.id)
            if entry.id in managed:
                stale_candidates[repo_id] = item["nameWithOwner"]

    # A new list has no GitHub ID until creation. Resolve its category ID at apply time.
    targets = {category.category_id: category.category_id for category in plan.to_create}
    targets.update({category_id: entry.id for category_id, entry in matches.items()})
    for repo in repositories:
        repo_id = repo["id"]
        stale_candidates.pop(repo_id, None)
        if repo_id in private_ids:
            continue
        if repo["category_id"] == "unsorted":
            plan.unsorted_skipped.append(repo["name"])
            continue
        target = targets[repo["category_id"]]
        if current[repo_id] != {target}:
            plan.item_updates.append((repo_id, repo["name"], sorted(current[repo_id]), [target]))
    for repo_id, name in stale_candidates.items():
        if repo_id not in private_ids:
            plan.item_updates.append((repo_id, name, sorted(current[repo_id]), []))
    return plan


def apply_plan(client, plan, remote_count):
    if remote_count + len(plan.to_create) > LIMIT:
        raise ValueError("Preserving obsolete lists would exceed GitHub's 32-list limit. "
                         "Review the preserved lists before using --force-prune.")
    created = {}
    for entry, category in plan.to_update:
        client.mutate("updateUserList", "UpdateUserListInput", "list { id }", listId=entry.id,
                      name=category.name, description=category.description, isPrivate=False)
    for category in plan.to_create:
        result = client.mutate("createUserList", "CreateUserListInput", "list { id }",
                               name=category.name, description=category.description, isPrivate=False)
        created[category.category_id] = result["list"]["id"]
    for repo_id, _, _, targets in plan.item_updates:
        client.mutate("updateUserListsForItem", "UpdateUserListsForItemInput", "clientMutationId",
                      itemId=repo_id, listIds=[created.get(target, target) for target in targets])
    for entry in plan.to_delete:
        client.mutate("deleteUserList", "DeleteUserListInput", "clientMutationId", listId=entry.id)


def print_plan(plan):
    for entry, category in plan.to_update:
        print(f"Update {entry.name} ({entry.id}) -> {category.name} (public): {category.description}")
    for category in plan.to_create:
        print(f"Create {category.name} ({category.category_id}, public): {category.description}")
    for _, name, current, targets in plan.item_updates:
        print(f"Set {name}: {current} -> {targets}")
    for entry in plan.to_delete:
        print(f"Delete {entry.name} ({entry.id})")
    for entry, private in plan.preserved_obsolete:
        print(f"Preserve {entry.name} ({entry.id}, {len(private)} private items)")
    for name in plan.unsorted_skipped:
        print(f"Skip unsorted {name}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("docs/stars/catalog.json"))
    parser.add_argument("--stars", type=Path, default=Path("docs/stars/stars.json"))
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="exit 1 on drift (default)")
    modes.add_argument("--dry-run", action="store_true", help="print the full plan")
    modes.add_argument("--apply", action="store_true", help="execute the reconciliation plan")
    parser.add_argument("--force-prune", action="store_true", help="reuse or delete obsolete lists containing private items")
    parser.add_argument("--allow-missing-scope", action="store_true", help="warn on missing mutation scope during apply")
    args = parser.parse_args(argv)
    try:
        catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
        desired = desired_lists(catalog)
        stars = json.loads(args.stars.read_text(encoding="utf-8"))
        if stars["account"].casefold() != catalog["account"].casefold():
            raise ValueError("Star export and catalog belong to different accounts")
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token:
            raise ValueError("Set GH_TOKEN or GITHUB_TOKEN for the catalog owner")
        client = GitHub(token)
        remote = remote_lists(client, catalog["account"])
        plan = plan_sync(desired, remote, stars["repositories"], args.force_prune)
        if args.apply:
            apply_plan(client, plan, len(remote))
        elif args.dry_run:
            print_plan(plan)
        print(f"{'Applied' if args.apply else 'Plan'}: create={len(plan.to_create)} "
              f"update={len(plan.to_update)} delete={len(plan.to_delete)} "
              f"items={len(plan.item_updates)} preserved={len(plan.preserved_obsolete)} "
              f"unsorted={len(plan.unsorted_skipped)}")
        return int(not (args.apply or args.dry_run) and plan.has_drift)
    except MissingScopeError as error:
        if args.apply and args.allow_missing_scope:
            print(f"Warning: {error}", file=sys.stderr)
            return 0
        print(error, file=sys.stderr)
    except (KeyError, ValueError, OSError, URLError, RuntimeError) as error:
        print(error, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
