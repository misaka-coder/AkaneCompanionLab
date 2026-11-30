"""Model runtime ownership, connected modules and instance isolation."""
import ast
import builtins
import symtable
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion_v01.model_runtime import contracts, runtime

ROOT = Path(__file__).resolve().parents[1] / 'companion_v01'
PACKAGE = ROOT / 'model_runtime'
ENTRY = PACKAGE / 'runtime.py'


class ModelRuntimeModuleTests(unittest.TestCase):
    def test_module_contexts_have_no_unbound_global_names(self):
        for path in PACKAGE.rglob('*.py'):
            table = symtable.symtable(path.read_text(encoding='utf-8'), str(path), 'exec')
            bound = {symbol.get_name() for symbol in table.get_symbols()
                     if symbol.is_imported() or symbol.is_assigned() or symbol.is_namespace()}
            bound.update(dir(builtins))
            bound.update({'__name__', '__package__', '__file__', '__doc__', '__builtins__'})

            def check(scope):
                for symbol in scope.get_symbols():
                    if symbol.is_referenced() and symbol.is_global():
                        self.assertIn(symbol.get_name(), bound, f'{path.name}: unbound global')
                for child in scope.get_children():
                    check(child)

            check(table)

    def test_runtime_connects_implementations_without_reverse_imports(self):
        graph = {}

        def visit(path):
            if path in graph:
                return
            graph[path] = set()
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if not isinstance(node, ast.ImportFrom) or not node.level:
                    continue
                base = path.parent
                for _ in range(node.level - 1):
                    base = base.parent
                dependency = base.joinpath(*(node.module or '').split('.')).with_suffix('.py')
                if path != ENTRY and path.is_relative_to(PACKAGE):
                    self.assertNotEqual(dependency, ENTRY, f'{path.name} imports the runtime entry')
                if dependency.is_relative_to(PACKAGE) and dependency.exists():
                    graph[path].add(dependency)
                    visit(dependency)

        visit(ENTRY)
        expected = {path for path in PACKAGE.rglob('*.py') if path.name != '__init__.py'} - {ENTRY}
        self.assertEqual(set(graph) - {ENTRY}, expected, 'an implementation module is not connected')
        active, complete = set(), set()

        def check(path):
            self.assertNotIn(path, active, f'cyclic runtime import at {path.name}')
            if path in complete:
                return
            active.add(path)
            for dependency in graph[path]:
                check(dependency)
            active.remove(path)
            complete.add(path)

        check(ENTRY)

    def test_calls_use_shared_contracts_and_the_supplied_model_target(self):
        def completion(text):
            return SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content=text), finish_reason='stop',
            )])

        create = Mock(side_effect=[completion('{"text":"hello"}'), completion('hello')])
        client = SimpleNamespace(
            _akane_protocol='openai',
            chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        )
        with tempfile.TemporaryDirectory() as temporary, patch(
            'companion_v01.model_runtime.runtime.build_llm_client', return_value=client,
        ):
            model = runtime.LLMRuntime(log_dir=temporary, config_module=SimpleNamespace())
            target = contracts.ModelExecutionTarget(
                role='chat', bundle=contracts.ModelBundle(client, 'chosen-model'),
                model='chosen-model', reason='test-override',
            )
            result = model.call_chat_json_result(
                system_prompt='system', user_prompt='hello', fallback={}, execution_target=target,
            )
            text = model.call_chat_text(
                system_prompt='system', user_prompt='hello', execution_target=target,
            )
        self.assertIsInstance(result, contracts.ChatJSONResult)
        self.assertEqual(result.parsed['text'], 'hello')
        self.assertIsInstance(text, contracts.ChatTextResult)
        self.assertEqual(text.text, 'hello')
        self.assertEqual([call.kwargs['model'] for call in create.call_args_list], ['chosen-model'] * 2)

    def test_method_ownership_does_not_depend_on_mixin_order(self):
        owners = {}
        for owner in runtime.LLMRuntime.__mro__:
            if not owner.__module__.startswith('companion_v01.model_runtime.'):
                continue
            for name, value in vars(owner).items():
                if name.startswith('__') or not isinstance(value, (staticmethod, classmethod, property)) and not callable(value):
                    continue
                self.assertNotIn(name, owners, f'{name} has multiple runtime owners')
                owners[name] = owner
        self.assertTrue(owners)

    def test_log_directory_follows_the_supplied_instance_configuration(self):
        with tempfile.TemporaryDirectory() as temporary, patch(
            'companion_v01.model_runtime.runtime.build_llm_client',
            side_effect=lambda **kwargs: SimpleNamespace(_akane_protocol='openai'),
        ):
            root = Path(temporary)
            first = runtime.LLMRuntime(config_module=SimpleNamespace(LOG_DIR=str(root / 'first')))
            second = runtime.LLMRuntime(config_module=SimpleNamespace(LOG_DIR=str(root / 'second')))
            explicit = runtime.LLMRuntime(
                config_module=SimpleNamespace(LOG_DIR=str(root / 'configured')),
                log_dir=root / 'explicit',
            )
            self.assertEqual(first.log_dir, root / 'first')
            self.assertEqual(second.log_dir, root / 'second')
            self.assertEqual(explicit.log_dir, root / 'explicit')
            first._record_metric('errors')
            self.assertEqual(second.snapshot_metrics()['errors'], 0)


if __name__ == '__main__':
    unittest.main()
