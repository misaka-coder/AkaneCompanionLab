# 插件公共结果、回读与制品交接

[模块地图](../README.md)负责装配，[进程专题](process_and_callbacks.md)负责IPC与调用收尾；这里区分公共结果完整性、模型展示预算、文件登记和真实交付。

<a id="projection"></a>
## 公共结果完整性

[projection.py](../results/projection.py)的 project_capability_result/sanitize_capability_result 产出脱离原对象的公共JSON快照，保留 typed value（包括空值、False、0）与 SDK Result.followup。映射键必须为字符串，有限数字、JSON可序列化/UTF-8、无循环；重复引用合法，tuple在wire层转数组。深度/类型/编码失败返回明确公共错误，不静默删字段或截断原始业务结果；MAX_PLUGIN_RESPONSE_BYTES 没有插件全局业务字节上限，进程传输与模型展示预算是不同边界。

私有性依据当前 invocation 经连接端口实际取得的 private_values，而非业务字段名或“看似路径”的文本；状态/原因、内容、value及键均检查实际私有值。安全状态词规范化不回显任意内部异常。持久任务与IPC还原须保留 followup，见[Jobs结果回执](../../jobs/docs/completion_delivery.md#结果与文件回执)及 [process/codec.py](../process/codec.py)。

<a id="experience"></a>
## 反馈语义与依赖来源

[experience.py](../results/experience.py)只接受 typed PluginResultPayload/PluginResultExperience；summary必填，facts、warnings、解释提示和建议动作各有数量/长度限制，不合法时明确拒绝。该层拥有 result_experience 与 managed_artifacts 保留字段，业务字典不能靠同名键伪造已结算宿主信息；模型展示语义不改变原 typed value。

[forwarding.py](../results/forwarding.py)在当前 ResourceInvocation 记录实际收到的依赖结果指纹，host/artifacts 的最终结算先检查是否为同次收到的完整结果。指纹覆盖公共结果、值、来源与交付意图，仅忽略宿主分配的 forwarded_by_tool；匹配才转交并标当前转交者，文件不复制/登记第二遍，created_by_tool仍为原生产者。换 invocation、改交付意图或伪造JSON不能制造回执。撤销阻止新操作与交付，不抹掉该仍被持有scope已确认结果；scope关闭清回执。

<a id="presentation"></a>
## 模型预览与同次全文回读

[presentation.py](../results/presentation.py) 的 `project_model_result` 使用消费者预算（默认 16,000 字符）。超预算保存同次 content JSON 或调用方指定的展示文本，`send_to_user=false`，成功提供 `inspect_generated_file` 续读。[工具编排](../../tools/orchestration/README.md) 可传已分块且有省略的预览：原样保留预览次序，仍保存原结构化结果，不把短预览标为完整。公共反馈层保留生产者分页，不再盲截。

保存失败仍保留预览并明确 complete=false/缺全文原因，不能据预览声称读完，也不能为了续读重跑有副作用能力。该物化沿原 GeneratedFileService 的作用域和存储，不建立第二个结果库；“已保存全文”只说明可回读，不说明已经发送给用户或被模型消费。

<a id="artifacts"></a>
## 制品验证、复制与来源

[host_services/artifacts.py](../host_services/artifacts.py)的 validate_managed_artifact_draft 在 host/artifacts 结算前检查 typed draft、非空bytes或普通文件、尺寸、标题、格式/MIME、file/voice/both模式；voice/both只接受音频类型。bytes构造受 SDK内联上限，file路径允许流式复制，输出声明另限制整个制品集合总大小。source_handles只能是不透明句柄，revision_of必须指向生成文件；带来源/修订需要resource.read，最终 sink按当前profile/session再次解析来源和修订，不接受跨会话引用。

GeneratedFileManagedArtifactSink 使用材料服务原子预留的独占输出位置，复制到本次临时文件后 replace并登记。取消要等复制线程真实退出，登记失败只清理本次分配文件；同名同秒、多会话或独立服务实例并发产物互不覆盖。返回公共引用核对实际尺寸、标题、MIME、生产者、来源及交付模式，不公开物理路径。特定宿主 transient_audio_scope 只为当前会话、固定TTS字节消费提供短期音频，要求不发送且无来源/修订，不登记为可交付持久材料。

[process/artifacts.py](../process/artifacts.py)为worker生成 generation私有 outbox；数据字节不塞IPC，先写临时数据/元数据再replace，只返回不透明token引用。父侧根据自己持有的根恢复路径并校验token、handle、元数据、能力ID、尺寸和模式，重新验证draft后交真实sink。旧outbox缺mode/lineage时仅按file/空来源兼容。元数据上限16KiB，路径必须位于本代次根；不接受worker任意路径。

[process/invocation.py](../process/invocation.py)对返回集合先检查非空、重复ID、唯一generated_file输出声明和总预算，再依次物化；后项失败保留已登记引用并标partial，finally清剩余outbox。worker的 artifact_handoff_scope 清理取消/未发送结果的暂存，成功发出响应才转移清理责任。复制原语 [file_io.py](../process/file_io.py)按块核对尺寸并等待取消写者，不在活跃线程下删文件。

<a id="delivery"></a>
## 文件事件与文本展示

[artifact_events.py](../results/artifact_events.py)供同步工具和 [Jobs完成交付](../../jobs/completions/delivery.py)投影 generated_file_ready：只从成功结果读取合法generated ID/handle、生产者或已验证转交者、bool send_to_user及合法模式。它不发送文件，错误/partial结果不会在此冒充全部成功发事件；已登记部分引用仍保留在原结果中。实际交付由渠道按原句柄解析/权限/传输回执完成，登记、事件、发送与收件确认不是同一事实。

[工具消费者](../../tools/handlers/plugins.py)对 `result_consumer="program"` 跳过模型预览/全文物化，但仍执行同一产物和审批事件投影及撤权过滤；正式结果 value/content 原样交给程序，不反解析展示文本。[编排宿主](../../tools/orchestration/host.py)再把当前执行的渠道效果中继到外层，普通历史查询不重放交付。真实安装文档插件、并发生成/精确句柄发送、跨会话拒绝和 QQ 传输序列化见 [编排文档交付测试](../../../tests/test_orchestration_document_delivery.py)，网络替身不构成真实收件验收。

[text.py](../results/text.py)仅供指定插件通知/完成回合按声明删除开头一次直接称呼，优先较长称呼；speech、首个非空speech_segment及可解析的provider JSON同步处理，不改其他业务数据。调用入口包括 [routes/think.py](../../routes/think.py)桌宠事件呈现与渠道对应流程，不是全局对所有回复的清洗规则。

## 验证入口

- [托管制品](../../../tests/test_plugin_managed_artifacts.py)：schema错误零物化、同名并发隔离、取消写者排空、总预算/partial、公开事件不暴露路径；[来源](../../../tests/test_plugin_artifact_lineage.py)：跨会话拒绝、outbox篡改和修订链。
- [完整结果/后续选择](../../../tests/test_plugin_followup.py)、[公共分页](../../../tests/test_tool_followup_paging_contract.py)：False/0/None/followup跨wire保留、producer_bounded不二次截断；[引擎桥接](../../../tests/test_plugin_engine_bridge.py)核同次全文跨页完整、跨会话拒绝、adapter只调用一次及保存失败不改动作成功；[组合调用](../../../tests/test_plugin_sdk_composition.py)核只在最终模型消费时投影与真实制品内容。
- [连接](../../../tests/test_plugin_connections.py)核真实私有值不外泄；[进程终态](../../../tests/test_plugin_generation_terminal.py)核捕获取消后真实成功、未知失败与文件交接；[文本](../../../tests/test_plugin_text_presentation.py)核限定展示策略。文件真实发送效果由相应渠道另行验收。
