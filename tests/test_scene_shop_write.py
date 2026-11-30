"""Scene compatibility uses the real shared shop transaction, not a second writer."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from charpack_core.character_resources import DesktopPetCharacterResourceService
from companion_v01.care import shop_settings
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.routes.scene import build_scene_router
from companion_v01.scene.adapters.care import CarePort
from companion_v01.scene.contracts import Identity, Snapshot


class SceneShopWriteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'reimu').mkdir()
        self.path = self.root / 'reimu' / 'character.json'
        self.original = {'identity': {'name': 'keep'}, 'other': {'private': 1}, 'care': {
            'enabled': True, 'shop_items': [{'id': 'tea', 'name': '茶', 'price': 7,
                'effects': {'hunger': 2, 'mood': 3}, 'usable_in': ['desktop_pet', 'qq'],
                'image': 'assets/tea.png', 'custom': True}]}}
        self.path.write_text(json.dumps(self.original, ensure_ascii=False), encoding='utf-8')
        self.resources = object.__new__(DesktopPetCharacterResourceService)
        self.resources.characters_dir = self.root
        self.port = CarePort(SimpleNamespace(enabled=True), self.resources)
        self.identity = Identity(profile_user_id='master', session_id='scene-test', character_pack_id='reimu')

    def add(self, **changes):
        return self.port.add_shop_item(self.identity, **{'name': '点心', 'price': 4,
            'description': '', 'effects': {'hunger': 12}, **changes})

    def stored(self):
        return json.loads(self.path.read_text(encoding='utf-8'))

    def test_scene_legacy_names_ids_description_effects_and_missing_care(self):
        name, description = '茶' * 60, '描述' * 100
        entry = self.add(name=name, description=description, effects={'hunger': 250, 'unsupported': 1}, icon='moon')
        self.assertEqual(entry['id'], 'item_' + hashlib.sha256(name.encode()).hexdigest()[:8])
        self.assertEqual(entry['description'], description)
        self.assertEqual(entry['effects'], {'hunger': 250})
        self.assertEqual(entry['usable_in'], ['desktop_pet'])
        self.assertEqual(entry['icon'], 'moon')
        self.assertEqual(self.stored()['other'], self.original['other'])
        self.path.write_text('{"identity":{"name":"keep"}}', encoding='utf-8')
        self.add(item_id='explicit')
        self.assertEqual(self.stored()['care']['shop_items'][0]['id'], 'explicit')
        self.assertTrue(self.stored()['care']['enabled'])

    def test_id_or_name_update_preserves_qq_shelf_artwork_and_unrequested_fields(self):
        for request in ({'item_id': 'tea', 'name': '新茶'}, {'item_id': 'another', 'name': '茶'}):
            with self.subTest(request=request):
                self.path.write_text(json.dumps(self.original), encoding='utf-8')
                item = self.add(**request)
                self.assertEqual(item['id'], 'tea')
                stored = self.stored()['care']['shop_items'][0]
                self.assertEqual(stored['usable_in'], ['desktop_pet', 'qq'])
                self.assertEqual(stored['image'], 'assets/tea.png')
                self.assertTrue(stored['custom'])
                self.assertEqual(stored['effects']['mood'], 3)
                self.assertEqual(len(self.stored()['care']['shop_items']), 1)

    def test_scene_read_interleaves_real_shared_create_without_lost_success(self):
        revision = shop_settings.read_shop(self.resources, 'reimu')['revision']
        entered, resume = threading.Event(), threading.Event()
        read_text, read_bytes = Path.read_text, Path.read_bytes
        def pause(method, path, *args, **kwargs):
            result = method(path, *args, **kwargs)
            if path == self.path and threading.current_thread().name.startswith('scene-writer'):
                entered.set()
                if not resume.wait(5):
                    raise RuntimeError('test did not release scene read')
            return result
        with patch.object(Path, 'read_text', lambda path, *a, **k: pause(read_text, path, *a, **k)), \
             patch.object(Path, 'read_bytes', lambda path, *a, **k: pause(read_bytes, path, *a, **k)), \
             ThreadPoolExecutor(max_workers=1, thread_name_prefix='scene-writer') as scene, \
             ThreadPoolExecutor(max_workers=1, thread_name_prefix='shared-writer') as shared:
            scene_future = scene.submit(self.add)
            self.assertTrue(entered.wait(5))
            shared_future = shared.submit(shop_settings.create_shop_item, self.resources, 'reimu', {
                'revision': revision, 'name': '共享商品', 'price': 5,
                'effects': {'hunger': 1, 'energy': 0, 'affection': 0}}, operation_id='same-store')
            try:
                # The old writer allowed shared success before replacing the stale document.
                try:
                    shared_future.result(timeout=0.15)
                except TimeoutError:
                    pass
            finally:
                resume.set()
            scene_result, shared_result = scene_future.result(5), shared_future.result(5)
        ids = {item['id'] for item in self.stored()['care']['shop_items']}
        self.assertIn(scene_result['id'], ids)
        if shared_result['ok']:
            self.assertIn(shared_result['item_id'], ids)
        else:
            self.assertEqual(shared_result['reason'], 'shop_revision_conflict')
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_two_scene_writers_preserve_both_successes(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda n: self.add(name=f'item-{n}'), range(2)))
        ids = {item['id'] for item in self.stored()['care']['shop_items']}
        for item in results:
            self.assertIn(item['id'], ids)
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_camelcase_shelf_and_modes_are_updated_without_new_shadow_fields(self):
        data = self.original
        data['care']['shopItems'] = data['care'].pop('shop_items')
        item = data['care']['shopItems'][0]
        item['usableIn'] = item.pop('usable_in')
        self.path.write_text(json.dumps(data), encoding='utf-8')
        result = self.add(name='茶')
        self.assertEqual(result['id'], 'tea')
        care = self.stored()['care']
        self.assertNotIn('shop_items', care)
        self.assertNotIn('usable_in', care['shopItems'][0])
        self.assertEqual(care['shopItems'][0]['usableIn'], ['desktop_pet', 'qq'])
        self.assertEqual(shop_settings.read_shop(self.resources, 'reimu')['items'][0]['price'], 4)

    def test_external_revision_conflict_keeps_newer_document_and_cleans_temp(self):
        original_write = shop_settings._write
        external = b'{"care":{"enabled":false,"shop_items":[]},"external":true}'
        def race(path, raw, data):
            path.write_bytes(external)
            return original_write(path, raw, data)
        with patch.object(shop_settings, '_write', side_effect=race):
            result = self.add()
        self.assertEqual(result, {'ok': False, 'status': 'conflict', 'reason': 'shop_revision_conflict'})
        self.assertEqual(self.path.read_bytes(), external)
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_replace_failure_cleans_unique_temporary_file_and_keeps_original(self):
        before = self.path.read_bytes()
        with patch.object(shop_settings.os, 'replace', side_effect=OSError('private-path')):
            with self.assertRaises(OSError):
                self.add()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_invalid_path_is_rejected_without_writes(self):
        before = self.path.read_bytes()
        for pack_id in ('../reimu', '/reimu', 'missing'):
            with self.subTest(pack=pack_id), self.assertRaises(ValueError):
                self.port.add_shop_item(self.identity.model_copy(update={'character_pack_id': pack_id}),
                    name='茶', price=1, description='', effects={})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_http_authorization_conflict_failure_and_success_are_not_flattened(self):
        snapshot = Snapshot.model_validate({
            'protocol': 'scene_v1', 'identity': self.identity.model_dump(), 'character_name': 'fixture',
            'room': {'revision': 0, 'outfit_id': 'default', 'background_id': '', 'music_id': '', 'position': 'center'},
            'care': {'enabled': True, 'reason': '', 'coins': 20, 'hunger': 60, 'energy': 80, 'affection': 0, 'inventory': {}},
            'shop': [], 'catalog': {'revision': 'fixture', 'backgrounds': [], 'outfits': [], 'music': []},
        })
        service = SimpleNamespace(care=self.port, snapshot=Mock(return_value=snapshot))
        app = FastAPI()
        auth = AdminWriteAuth(token='fixture-local-only', require_token=True, allow_loopback_without_token=False)
        app.include_router(build_scene_router(service=service, admin_auth=auth), prefix='/api/bots/main')
        endpoint = '/api/bots/main/scene/shop/items/add'
        payload = {'identity': self.identity.model_dump(), 'name': '茶' * 60, 'price': 4,
            'description': '描' * 200, 'effects': {'hunger': 120}, 'icon': 'cookie'}
        before = self.path.read_bytes()
        with TestClient(app, raise_server_exceptions=False) as client:
            self.assertEqual(client.post(endpoint, json=payload).status_code, 401)
            self.assertEqual(self.path.read_bytes(), before)
            service.snapshot.assert_not_called()
            headers = {'Authorization': 'Bearer fixture-local-only'}
            with patch.object(self.port, 'add_shop_item', return_value={
                    'ok': False, 'status': 'conflict', 'reason': 'shop_revision_conflict'}):
                conflict = client.post(endpoint, json=payload, headers=headers)
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual(conflict.json(), {'detail': 'shop_revision_conflict'})
            service.snapshot.assert_not_called()
            with patch.object(self.port, 'add_shop_item', return_value={'ok': False, 'reason': 'private-path'}):
                failed = client.post(endpoint, json=payload, headers=headers)
            self.assertEqual(failed.status_code, 500)
            self.assertNotIn('private-path', failed.text)
            service.snapshot.assert_not_called()
            with patch.object(self.port, 'add_shop_item', side_effect=OSError('private-path')):
                failed = client.post(endpoint, json=payload, headers=headers)
            self.assertEqual(failed.status_code, 500)
            self.assertEqual(failed.json(), {'detail': 'shop_write_failed'})
            write = shop_settings._write
            def external_update(path, raw, data):
                path.write_bytes(raw + b'\n')
                return write(path, raw, data)
            with patch.object(shop_settings, '_write', side_effect=external_update):
                conflict = client.post(endpoint, json=payload, headers=headers)
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual(conflict.json(), {'detail': 'shop_revision_conflict'})
            service.snapshot.assert_not_called()
            response = client.post(endpoint, json=payload, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            service.snapshot.assert_called_once()
        created = self.stored()['care']['shop_items'][-1]
        self.assertEqual(created['name'], payload['name'])
        self.assertEqual(created['description'], payload['description'])


if __name__ == '__main__':
    unittest.main()
