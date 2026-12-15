"""Native list synchronization preserves stars, private items and unrelated lists."""
from datetime import datetime, timedelta, timezone
import importlib.util
import os
import subprocess
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('native', Path(__file__).with_name('sync-native-star-lists.py'))
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


class NativeListsTest(unittest.TestCase):
    def setUp(self):
        self.category = {'id': 'category_01', 'slug': 'ai-coding-agents', 'emoji': '🤖',
                         'name': 'AI Coding Agents', 'description': 'Coding agents.'}
        self.catalog = {'account': 'owner', 'categories': [self.category], 'repositories': [
            {'id': 'live', 'category': 'category_01'}, {'id': 'removed', 'category': 'category_01'}]}
        self.managed = {'id': 'list', 'slug': 'ai-coding-agents', 'isPrivate': False,
                        'name': '🤖 AI Coding Agents', 'description': 'Coding agents.',
                        'items': [{'id': 'removed', 'isPrivate': False}, {'id': 'private', 'isPrivate': True}]}
        self.other = {'id': 'personal', 'slug': 'personal', 'isPrivate': True,
                      'items': [{'id': 'live', 'isPrivate': False}]}

    def test_separate_write_credential_is_never_used_for_inventory_reads(self):
        response = subprocess.CompletedProcess(['gh'], 0, stdout='{"data": {}}', stderr='')
        with patch.dict(os.environ, {'GH_TOKEN': 'read-test', 'GH_LISTS_TOKEN': 'write-test'}):
            with patch.object(native.subprocess, 'run', return_value=response) as run:
                native.graphql('query { viewer { login } }')
                self.assertIsNone(run.call_args.kwargs['env'])
                native.graphql('mutation { operation }')
                self.assertEqual(run.call_args.kwargs['env']['GH_TOKEN'], 'write-test')
                native.graphql('query { viewer { login } }', token='write-test')
                self.assertEqual(run.call_args.kwargs['env']['GH_TOKEN'], 'write-test')

    def test_move_public_members_preserves_private_items_and_other_lists(self):
        desired = native.assignments(self.catalog, {'live'})
        changes = native.membership_changes(desired, {'category_01': self.managed}, [self.managed, self.other])
        self.assertEqual(changes, [{'itemId': 'live', 'listIds': ['list', 'personal']},
                                   {'itemId': 'removed', 'listIds': []}])

    def test_converged_state_does_not_mutate(self):
        self.managed['items'] = [{'id': 'live', 'isPrivate': False}, {'id': 'private', 'isPrivate': True}]
        with patch.object(native, 'graphql') as api:
            result = native.reconcile(self.catalog, {'live'}, [self.managed, self.other], apply=True)
        self.assertEqual(result['membership_updates'], 0)
        self.assertEqual(result['list_edits'], 0)
        api.assert_not_called()

    def test_empty_or_unclassified_inventory_fails_before_writes(self):
        for live in (set(), {'unknown'}):
            with patch.object(native, 'graphql') as api, self.assertRaises(ValueError):
                native.reconcile(self.catalog, live, [self.managed], apply=True)
            api.assert_not_called()

    def test_timestamped_pages_exclude_private_stars(self):
        response = subprocess.CompletedProcess(['gh'], 0, stdout=(
            '[[{"starred_at":"2026-12-15T10:00:00Z","repo":{"private":false,"node_id":"live"}}],'
            '[{"repo":{"private":true,"node_id":"private"}}]]'))
        with patch.object(native.subprocess, 'run', return_value=response) as run:
            self.assertEqual(native.live_public_stars(), {'live': datetime(2026, 12, 15, 10, tzinfo=timezone.utc)})
            self.assertIn('Accept: application/vnd.github.star+json', run.call_args.args[0])

    def test_only_recent_unknown_stars_can_wait_for_next_export(self):
        now = datetime.now(timezone.utc)
        recent = {'live': now, 'new': now - timedelta(minutes=5)}
        with patch.object(native, 'inventory', return_value=[]), patch.object(native, 'graphql') as api, \
                patch.object(native, 'live_public_stars') as read:
            read.return_value = recent
            self.assertEqual(native.synchronize(self.catalog, True, defer_recent=True), 0)
            with self.assertRaises(ValueError):
                native.synchronize(self.catalog, True)
            for stars in ({}, {**recent, 'old': now - timedelta(minutes=46)}):
                read.return_value = stars
                with self.assertRaises(ValueError):
                    native.synchronize(self.catalog, True, defer_recent=True)
            api.assert_not_called()

    def test_retry_recomputes_after_removal_and_fails_on_repeated_drift(self):
        now = datetime.now(timezone.utc)
        before, after = {'live': now, 'removed': now}, {'live': now}
        for final in (after, before):
            with patch.object(native, 'live_public_stars', side_effect=[before, after, after, final]), \
                    patch.object(native, 'inventory', side_effect=[[1], [2], [3], [4]]), \
                    patch.object(native, 'reconcile', return_value={'list_edits': 0, 'membership_updates': 0}) as sync:
                if final == after:
                    self.assertEqual(native.synchronize(self.catalog, True), 0)
                    sync.assert_called_with(self.catalog, {'live'}, [4])
                else:
                    with self.assertRaisesRegex(ValueError, 'both'):
                        native.synchronize(self.catalog, True)
                self.assertEqual(sync.call_args_list[1].args, (self.catalog, {'live'}, [3], True, False))

    def test_new_star_during_apply_defers_before_second_write(self):
        now = datetime.now(timezone.utc)
        changed = {'live': now, 'new': now}
        with patch.object(native, 'live_public_stars', side_effect=[{'live': now}, changed, changed]), \
                patch.object(native, 'inventory', return_value=[]), patch.object(native, 'reconcile', return_value={}) as sync:
            self.assertEqual(native.synchronize(self.catalog, True, defer_recent=True), 0)
            sync.assert_called_once()

    def test_legacy_adoption_is_explicit_and_never_adopts_private_lists(self):
        category = {**self.category, 'id': 'category_02', 'slug': 'ai-assistants-frameworks-orchestration'}
        old = {**self.managed, 'name': 'Old orchestration', 'slug': 'agent-platforms-orchestration'}
        self.assertEqual(native.select_lists([category], [old]), {})
        self.assertEqual(native.select_lists([category], [old], True), {'category_02': old})
        old['isPrivate'] = True
        with self.assertRaises(ValueError):
            native.select_lists([category], [old], True)

    def test_existing_title_prevents_duplicate_creation_after_slug_variation(self):
        self.managed['slug'] = 'ai-coding-agents-1'
        self.assertEqual(native.select_lists([self.category], [self.managed]), {'category_01': self.managed})
        duplicate = {**self.managed, 'id': 'duplicate'}
        with self.assertRaises(ValueError):
            native.select_lists([self.category], [self.managed, duplicate])

    def test_private_visibility_race_aborts(self):
        with self.assertRaises(ValueError):
            native.membership_changes({'private': 'category_01'}, {'category_01': self.managed}, [self.managed])

    def test_dry_run_never_calls_mutations(self):
        with patch.object(native, 'graphql') as api:
            result = native.reconcile(self.catalog, {'live'}, [self.managed, self.other])
        self.assertEqual(result['membership_updates'], 2)
        api.assert_not_called()

    def test_apply_converges_and_does_not_change_private_or_unrelated_memberships(self):
        def api(query, variables):
            self.assertIn('updateUserListsForItem', query)
            self.assertNotIn('addStar', query)
            self.assertNotIn('removeStar', query)
            for change in variables.values():
                self.assertNotEqual(change['itemId'], 'private')
                for item in (self.managed, self.other):
                    item['items'] = [repo for repo in item['items'] if repo['id'] != change['itemId']]
                    if item['id'] in change['listIds']:
                        item['items'].append({'id': change['itemId'], 'isPrivate': False})
            return {}
        with patch.object(native, 'graphql', side_effect=api) as request, patch.object(native, 'inventory', return_value=[self.managed, self.other]):
            first = native.reconcile(self.catalog, {'live'}, [self.managed, self.other], apply=True)
            second = native.reconcile(self.catalog, {'live'}, [self.managed, self.other], apply=True)
        self.assertEqual(first['membership_updates'], 2)
        self.assertEqual(second['membership_updates'], 0)
        self.assertEqual(request.call_count, 1)
        self.assertIn({'id': 'private', 'isPrivate': True}, self.managed['items'])
        self.assertEqual(self.other['items'], [{'id': 'live', 'isPrivate': False}])

    def test_missing_list_is_created_then_receives_members(self):
        def api(query, variables):
            if 'createUserList' in query:
                self.assertFalse(variables['input']['isPrivate'])
                return {'createUserList': {'list': {'id': 'created', 'slug': 'ai-coding-agents'}}}
            self.assertEqual(variables, {'i0': {'itemId': 'live', 'listIds': ['created']}})
            return {}
        with patch.object(native, 'graphql', side_effect=api) as request, patch.object(native, 'inventory', return_value=[{**self.managed, 'id': 'created'}]):
            result = native.reconcile(self.catalog, {'live'}, [], apply=True)
        self.assertEqual(result['list_edits'], 1)
        self.assertEqual(result['membership_updates'], 1)
        self.assertEqual(request.call_count, 2)

    def test_membership_added_to_personal_list_after_initial_read_is_preserved(self):
        initial = [self.managed]
        current = [self.managed, self.other]
        with patch.object(native, 'inventory', return_value=current), patch.object(native, 'graphql') as request:
            native.reconcile(self.catalog, {'live'}, initial, apply=True)
        payloads = request.call_args.args[1].values()
        live = next(change for change in payloads if change['itemId'] == 'live')
        self.assertEqual(live['listIds'], ['list', 'personal'])



if __name__ == '__main__':
    unittest.main()
