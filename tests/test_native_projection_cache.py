"""Pure presentation reuse must not retain authorization or stale descriptions."""
from copy import deepcopy
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE
from companion_v01.tools.protocol import schema


class NativeProjectionCacheTests(unittest.TestCase):
    def setUp(self):
        schema._NATIVE_PROJECTION_CACHE.clear()

    def tearDown(self):
        schema._NATIVE_PROJECTION_CACHE.clear()

    def test_equal_spec_reuses_projection_and_return_values_are_detached(self):
        spec = TOOL_SPEC_BY_TYPE['project_inspect']
        with patch.object(schema, '_build_openai_native_tool_from_spec_uncached', wraps=schema._build_openai_native_tool_from_spec_uncached) as build:
            first = schema.build_openai_native_tool_from_spec(spec)
            expected = deepcopy(first)
            first['function']['parameters']['properties'].clear()
            second = schema.build_openai_native_tool_from_spec(replace(spec))
            self.assertEqual(second, expected)
            self.assertEqual(build.call_count, 1)

    def test_description_and_mutable_schema_changes_invalidate_even_same_hash(self):
        source = TOOL_SPEC_BY_TYPE['project_inspect']
        spec = replace(source, input_schema=deepcopy(source.input_schema))
        original = schema.build_openai_native_tool_from_spec(spec)
        changed = replace(spec, description=spec.description + ' New usage.')
        self.assertEqual(changed.schema_hash, spec.schema_hash)
        self.assertNotEqual(schema.build_openai_native_tool_from_spec(changed), original)
        spec.input_schema['description'] = 'local mutable test'
        try:
            self.assertNotEqual(schema.build_openai_native_tool_from_spec(spec), original)
        finally:
            spec.input_schema.pop('description')

    def test_concurrent_returns_do_not_share_mutable_containers(self):
        spec = TOOL_SPEC_BY_TYPE['project_inspect']
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(schema.build_openai_native_tool_from_spec, [spec] * 24))
        expected = deepcopy(results[1])
        results[0]['function'].clear()
        self.assertEqual(results[1], expected)
        self.assertEqual(schema.build_openai_native_tool_from_spec(spec), expected)

    def test_cache_has_bounded_retention(self):
        with patch.object(schema, '_NATIVE_PROJECTION_CACHE_LIMIT', 3):
            for i in range(6):
                schema.build_openai_native_tool_from_spec(replace(TOOL_SPEC_BY_TYPE['project_inspect'], description=str(i)))
            self.assertEqual(len(schema._NATIVE_PROJECTION_CACHE), 3)


if __name__ == '__main__':
    unittest.main()
