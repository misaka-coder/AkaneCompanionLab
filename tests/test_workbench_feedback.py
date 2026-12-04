"""Real provider-stream observation, usage presence and scoped persistence."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.observations import observation_scope
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.model_runtime.diagnostics.observations import ProviderCallObservation, request_usage
from companion_v01.model_runtime.providers.responses import _ResponsesStreamAdapter
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.project_workspaces.contracts import ProjectWorkspaceError
from companion_v01.store import MemoryStore
from services.gemini_native_client import _build_openai_style_response as gemini_response, _gemini_usage
from services.llm_client import _chunk_from_sse_event, _build_openai_style_response as anthropic_response


def chunk(text="", reasoning="", usage=None):
    return NS(choices=[NS(delta=NS(content=text,reasoning_content=reasoning))],usage=usage)


class WorkbenchFeedbackTests(unittest.TestCase):
    def runtime(self):
        runtime=LLMRuntime.__new__(LLMRuntime)
        runtime._build_completion_kwargs=lambda **_: {"model":"actual-model"}
        runtime._observe_completion_request=lambda **_:None
        runtime._persistent_turn_messages_from_payload=lambda **_:[]
        runtime._record_cache_metrics=lambda *a,**k:None
        runtime._record_metric=lambda *a,**k:None
        runtime._capture_runtime_error=lambda *a,**k:None
        runtime._close_stream=lambda _:None
        return runtime

    def test_visible_deltas_precede_completion_and_do_not_include_raw_protocol(self):
        runtime=self.runtime();observed=[]
        def provider():
            yield chunk(reasoning="先检查实际状态。")
            self.assertTrue(any(e[0]=="model_delta" and e[1]["kind"]=="reasoning" for e in observed))
            yield chunk('{"speech":"正在核对')
            self.assertIn("正在核对", "".join(e[1]["text"] for e in observed if e[0]=="model_delta" and e[1]["kind"]=="text"))
            yield chunk('。","memory_metadata":{"secret":"not display"}}',usage={"prompt_tokens":1000,"completion_tokens":25,"prompt_cache_hit_tokens":850})
        runtime._create_completion=lambda **_:provider()
        with observation_scope(lambda *e:observed.append(e)):
            list(runtime._stream_chat_json(bundle=NS(model="actual-model"),system_prompt="",user_prompt="",fallback={},
                temperature=0,prompt_cache_key="test"))
        ends=[e[1] for e in observed if e[0]=="model_end"]
        self.assertEqual(len(ends),1)
        self.assertEqual(ends[0]["usage"]["cached_tokens"],850)
        self.assertEqual(ends[0]["usage"]["input_tokens"],1000)
        self.assertNotIn("not display",repr(observed))
        self.assertEqual(len({e[1]["request_id"] for e in observed}),1)

    def test_cancelled_request_settles_once_without_fabricated_usage(self):
        runtime=self.runtime();observed=[]
        def provider():
            yield chunk(reasoning="实际返回内容")
            raise ModelRequestCancelled("test")
        runtime._create_completion=lambda **_:provider()
        with observation_scope(lambda *e:observed.append(e)),self.assertRaises(ModelRequestCancelled):
            list(runtime._stream_chat_json(bundle=NS(model="actual-model"),system_prompt="",user_prompt="",fallback={},
                temperature=0,prompt_cache_key="test"))
        end=next(e[1] for e in observed if e[0]=="model_end")
        self.assertEqual(end["status"],"cancelled")
        self.assertIsNone(end["usage"]["input_tokens"])

    def test_usage_distinguishes_absent_null_zero_and_normalized_protocols(self):
        runtime=self.runtime()
        for extra,expected in (({},None),({"prompt_cache_hit_tokens":None},None),
            ({"prompt_cache_hit_tokens":0},0),({"prompt_tokens_details":{"cached_tokens":850}},850)):
            self.assertEqual(request_usage(runtime,{"prompt_tokens":1000,**extra})["cached_tokens"],expected)
        self.assertIsNone(request_usage(runtime,_gemini_usage({"promptTokenCount":1000}))["cached_tokens"])
        self.assertEqual(request_usage(runtime,_gemini_usage({"promptTokenCount":1000,"cachedContentTokenCount":0}))["cached_tokens"],0)
        response=anthropic_response({"content":[],"usage":{"input_tokens":20,"cache_read_input_tokens":970,"cache_creation_input_tokens":10}},"test")
        self.assertEqual(request_usage(runtime,response.usage)["input_tokens"],1000)

    def test_usage_totals_ignore_display_pagination_and_separate_other_conversations(self):
        with TemporaryDirectory() as temp:
            store=HostJobStore(Path(temp)/"jobs.db")
            scope=dict(owner=HostJobOwner("owner","parent"),character_pack_id="cecilia",channel="desktop_pet",agent_id="a")
            for i,usage in enumerate(({"input_tokens":1000,"output_tokens":20,"cached_tokens":850},
                                       {"input_tokens":800,"output_tokens":30,"cached_tokens":None})):
                store.append_agent_view_event(**scope,run_id="job",event_key=str(i),kind="model_end",data={"usage":usage})
            self.assertEqual(len(store.agent_view_events(**scope,limit=1)["events"]),1)
            self.assertEqual(store.agent_view_usage(**scope),{"requests":2,"input_reported":2,"output_reported":2,
                "cache_reported":1,"input_tokens":1800,"output_tokens":50,"cached_tokens":850,"cache_input_tokens":1000,"cache_ratio":.85})
            self.assertEqual(store.agent_view_usage(**{**scope,"agent_id":"b"})["requests"],0)

    def test_delta_writes_are_coalesced_instead_of_per_token(self):
        observed=[];clock=[10.0]
        with observation_scope(lambda *e:observed.append(e)),patch("time.perf_counter",side_effect=lambda:clock[0]):
            display=ProviderCallObservation();display.start("test",streaming=True)
            for _ in range(500):display.delta("reasoning","x")
            display.finish(usage={},status="completed")
        deltas=[e for e in observed if e[0]=="model_delta"]
        self.assertEqual(len(deltas),2)
        self.assertEqual("".join(e[1]["text"] for e in deltas),"x"*500)

    def test_public_provider_thinking_is_separate_from_text_and_signatures(self):
        response=gemini_response({"candidates":[{"content":{"parts":[{"thought":True,"text":"公开思考","thoughtSignature":"private-signature"},{"text":"答复"}]}}]},model="test")
        self.assertEqual(response.choices[0].message.reasoning_content,"公开思考")
        self.assertEqual(response.choices[0].message.content,"答复")
        item=_chunk_from_sse_event("content_block_delta",[json.dumps({"delta":{"type":"thinking_delta","thinking":"公开思考"}})],"test")
        self.assertEqual(item.choices[0].delta.reasoning_content,"公开思考")
        self.assertIsNone(_chunk_from_sse_event("content_block_delta",[json.dumps({"delta":{"type":"signature_delta","signature":"private-signature"}})],"test"))
        stream=_ResponsesStreamAdapter(iter([{"type":"response.reasoning_summary_text.delta","delta":"公开摘要"}]))
        self.assertEqual(list(stream)[0].choices[0].delta.reasoning_content,"公开摘要")
        response=self.runtime()._adapt_responses_result({"status":"completed","output":[
            {"type":"reasoning","summary":[{"type":"summary_text","text":"公开摘要"}],"encrypted_content":"private"},
            {"type":"message","content":[{"type":"output_text","text":"答复"}]}]})
        self.assertEqual(response.choices[0].message.reasoning_content,"公开摘要")
        self.assertEqual(response.choices[0].message.content,"答复")

    def test_sync_decode_recovery_records_two_real_attempts_in_order(self):
        runtime=self.runtime();observed=[];calls=[]
        def create(**kwargs):
            calls.append(kwargs)
            if len(calls)==1:raise json.JSONDecodeError("Extra data","{}{}",2)
            return iter([chunk('{"speech":"恢复完成。"}',usage={"prompt_tokens":1000,"completion_tokens":20})])
        runtime._create_completion=create
        with observation_scope(lambda *e:observed.append(e)):
            result=runtime._call_json_result(bundle=NS(model="actual-model"),system_prompt="",user_prompt="",
                fallback={},temperature=0,prompt_cache_key="test")
        self.assertEqual(result.parsed["speech"],"恢复完成。")
        lifecycle=[(kind,data) for kind,data,*_ in observed if kind in {"model_start","model_end"}]
        self.assertEqual([kind for kind,_ in lifecycle],["model_start","model_end","model_start","model_end"])
        self.assertEqual(len({data["request_id"] for _,data in lifecycle}),2)
        self.assertIsNone(lifecycle[1][1]["usage"]["input_tokens"])
        self.assertEqual(lifecycle[3][1]["usage"]["input_tokens"],1000)

    def test_committed_source_diffs_use_existing_bytes_and_failures_emit_no_success(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)/"project";root.mkdir()
            service=ProjectWorkspaceService(store=MemoryStore(Path(temp)/"data"),execution_workspace_root=root)
            observed=[]
            with observation_scope(lambda *e:observed.append(e)):
                result=service.write(scope=None,operation_root=root,path="main.py",content="old\ntail\n")
                service.patch(scope=None,operation_root=root,patch_text=
                    "*** Begin Patch\n*** Update File: main.py\n@@\n-old\n+new\n tail\n*** End Patch\n")
                with self.assertRaises(ProjectWorkspaceError):
                    service.patch(scope=None,operation_root=root,patch_text=
                        "*** Begin Patch\n*** Update File: main.py\n@@\n-missing\n+wrong\n*** End Patch\n")
                service.write(scope=None,operation_root=root,path=".env",content="SECRET=private")
            self.assertEqual(result["status"],"succeeded")
            self.assertEqual(len(observed),3)
            self.assertIn("@@ -1,2 +1,2 @@",observed[1][2])
            self.assertIn("-old\n+new\n",observed[1][2])
            self.assertEqual([(d['added_lines'],d['removed_lines']) for _,d,*_ in observed[:2]],[(2,0),(1,1)])
            self.assertNotIn('added_lines',observed[2][1])
            self.assertEqual(observed[2][1]["preview_unavailable"],"sensitive_configuration")
            self.assertNotIn("private",repr(observed))
            self.assertEqual((root/"main.py").read_text(),"new\ntail\n")
            with observation_scope(lambda *e:observed.append(e)):
                service.write(scope=None,operation_root=root,path='main.py',content='+' * 132_000 + '\nend')
            data = observed[-1][1]
            self.assertTrue(data['truncated'])
            self.assertEqual((data['added_lines'],data['removed_lines']), (2,2))
            # A broken display sink cannot make a committed operation look failed.
            with observation_scope(lambda *_:(_ for _ in ()).throw(RuntimeError("sink unavailable"))):
                with self.assertLogs("akane.observations",level="ERROR"):
                    self.assertEqual(service.write(scope=None,operation_root=root,path="other.py",content="done")["status"],"succeeded")
