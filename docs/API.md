# API 与数据合同

API 以实际 OpenAPI 和 Pydantic/JSON Schema 为准。实际读写权限由当前本地/企业安全模式决定；项目资产和任务必须在授权项目范围内。请求禁止夹带显示标签、任意 SQL、任意文件路径或未经确认的执行属性。错误应按真实 HTTP 状态及响应详情处理。

## Data Foundation

统一前缀：`/api/v1/projects/{pid}/data-foundation`。

| 方法 | 相对路径 | 功能 |
|---|---|---|
| GET/POST/DELETE | `/workflow-draft` | 草稿加载、保存及清除 |
| GET | `/assets/{asset_id}/versions/{version_id}/inspect` | 数据检查 |
| POST | `/assets/{asset_id}/versions/{version_id}/distribution-profile` | 全列分布、分位数、直方图、类别频数与描述性尾部诊断 |
| GET | `/temporal-methods` | 时序分析注册方法、样本/滞后约束及依赖状态 |
| POST | `/assets/{asset_id}/versions/{version_id}/temporal-analysis` | 单实体、截至获知时间的签名时序统计诊断 |
| GET | `/model-adapters` | 统一能力、执行路径、状态及依赖可发现性；基础模型默认不可用 |
| GET | `/sequence-models` | 可执行序列模型及资源边界；optional_models 显示待验收模型 |
| GET | `/assets/{asset_id}/versions/{version_id}/sequence-context` | 正式语义、目标、历史及未来字段候选 |
| POST | `/assets/{asset_id}/versions/{version_id}/sequence-preflight` | 复用正式输入构造，不训练；返回训练窗口、预测成员和签名 |
| POST | `/assets/{asset_id}/versions/{version_id}/sequence-forecast` | 签名序列回测或未来预测 |
| POST | `/assets/{asset_id}/versions/{version_id}/sequence-plan` | 截止首个起点前的诊断及候选计划 |
| POST | `/assets/{asset_id}/versions/{version_id}/sequence-comparison` | 复核计划签名并真实执行开发候选比较 |
| GET | `/statistical-methods` | 18种假设检验方法及输入、条件和零假设 |
| GET | `/assets/{asset_id}/versions/{version_id}/statistical-context` | 当前资产的可审核语义版本清单 |
| POST | `/assets/{asset_id}/versions/{version_id}/statistical-analysis` | 显式假设检验及签名结果、Holm批次校正 |
| GET | `/enterprise-contracts/templates`、`/enterprise-contracts/templates/{template_id}` | 合同候选 |
| POST | `/enterprise-contracts/recommend`、`/enterprise-contracts/preview`、`/enterprise-contracts/data-profile` | 标准推荐和预检 |
| POST | `/enterprise-contracts/visibility-preview`、`/enterprise-contracts/crosswalk-preview`、`/enterprise-contracts/change-impact` | 时点、映射及变更只读审计 |
| GET/POST | `/entity-mappings` | 登记、列出映射 |
| GET | `/entity-mappings/{mapping_set_id}` | 映射详情 |
| GET/POST | `/quality-reviews` | 整改复检记录 |
| GET | `/quality-reviews/{review_id}` | 整改详情 |
| POST | `/standardization-jobs/preview`、`/standardization-jobs/publish` | 持久化任务 |
| GET | `/standardization-jobs/{job_id}` | 任务状态 |
| GET | `/assets/{asset_id}/versions/{version_id}/standardization-jobs` | 任务清单 |
| POST | `/standardization-jobs/{job_id}/cancel`、`/standardization-jobs/{job_id}/retry` | 取消及重试 |
| POST | `/standardizations/preview`、`/standardizations/publish` | 兼容同步接口 |
| GET | `/standardizations/{run_id}`、`/standardizations/{run_id}/rows`、`/standardizations/{run_id}/download` | 标准资产凭证、分页、导出 |
| GET | `/assets/{asset_id}/versions/{version_id}/standardizations` | 标准化记录 |
| POST | `/semantics` | 正式语义登记 |
| GET | `/assets/{asset_id}/versions/{version_id}/semantics/{semantic_sha256}` | 签名语义 |
| POST | `/relations/suggest`、`/relations/preview` | 关系建议与检查 |
| POST/GET | `/bundles`（POST）、`/bundles/{bundle_id}`（GET） | 冻结组合 |
| POST | `/feature-candidates` | 正式特征候选 |
| POST | `/task-views/calendar-plan` | 独立自然月跨度计划 |
| POST | `/task-views/preview`、`/task-views/materialize` | 预检及发布签名样本 |
| GET | `/task-views/{view_id}`、`/task-views/{view_id}/rows`、`/task-views/{view_id}/download` | 样本、来源及导出 |
| GET | `/task-views/{view_id}/feature-experiments/runs` | 已完成实验 |
| POST | `/task-views/{view_id}/feature-experiments/compare` | 同折特征比较 |
| GET | `/feature-methods` | 由正式 schema/注册表生成的方法合同、执行状态与概念映射 |
| GET | `/task-index?offset=0&limit=50` | 七类持久化任务状态和结果引用（含标准化、分区计算和冻结预测），只读；项目/所有者权限不变，最多100条 |
| POST | `/task-views/{view_id}/feature-study/recommend` | 首个开发训练折 X 的预处理建议与证据，不拟合、不评分、不消费最终集 |
| POST | `/task-views/{view_id}/feature-study/preview` | 实验计划、样本划分及计划签名；不解析留出数值、不训练 |
| POST | `/task-views/{view_id}/feature-study` | 确认计划及留出未用于选择，提交后台开发实验 |
| GET | `/task-views/{view_id}/feature-study` | 读取持久化状态、开发摘要与最终结果 |
| GET | `/task-views/{view_id}/feature-study/evidence` | 开发逐折预测证据（variant_id、fold、offset、limit） |
| POST | `/task-views/{view_id}/feature-study/final` | 按开发记录签名确认最终评价 |
| GET | `/task-views/{view_id}/model-task/preview`、`/task-views/{view_id}/model-task/latest`、`/task-views/{view_id}/model-task/evaluation` | 模型预检、最近任务、评价 |
| POST | `/task-views/{view_id}/model-task` | 创建模型任务 |

请求 Schema 位于 `contracts/data_foundation/`。自然月设置 `calendar_horizon: {months: 1, alignment: "month_start"}` 或 `month_end`，与固定秒跨度互斥。`calendar-plan` 接收未确认的 `template` 及不同 `months` 数组，返回逐跨度规格和签名，不写资产、不训练。正式发布前逐个调用 preview/materialize；模型执行要求已发布视图及真实验证协议。

### 统计检验请求

`statistical_request.schema.json` 为请求合同。示例（对独立抽样的同一测量字段在两个类别组比较）：

```json
{"tests":[{"method":"welch_t","column":"temperature","other_column":"batch_type","group_a":"A","group_b":"B","design":"independent_groups","design_confirmed":true,"design_note":"每行独立采样，组间独立，参考业务抽样方案，预设双侧比较"}],"alpha":0.05}
```

`semantic_sha256` 可显式选择已确认的版本；标准资产自动绑定发布语义，普通资产只有一条已审核语义时自动绑定，多版本需选择。方法目录返回 `inputs`，额外参数包括 `reference_mean`、`expected_probabilities`、`threshold`。每项必须确认规定的 `design`（iid_rows、paired_rows、independent_groups），并提供依据。结果含源字节 SHA256、语义、请求、有效及排除行数、统计量、p、Holm校正p及适用时的效应和区间。分析报告签名排除 `analysis_sha256` 后按 `content_sha` 重算。统计检验是只读探索接口；当前没有后端持久化统计实验记录；独立样本p值不用于训练折排序。数据不适用时返回明确原因，签名/授权或设计不合法则拒绝请求。前端可导出结果JSON。

`feature-candidates` 增加 `include_statistical_windows`（默认false），启用正式历史P90、MAD、零占比、偏度和超额峰度候选；它们经TaskView逐样本审核，不消费全量检验的p值或全量数据拟合参数。

### 时序统计请求

`temporal_analysis_request.schema.json` 规定请求。`semantic_sha256` 必须是所选实际观测资产的正式语义，`entity_value` 对面板必填且为准确编码（保留前导零），`as_of` 是分析截止时间/获知时点，`start_at` 可选。`cadence` 为 `fixed_seconds`（必须提供 `step_seconds`）、`month_start` 或 `month_end`（不提供秒数）。例如已确认月末的设备系列：

```json
{"semantic_sha256":"<实际64位语义签名>","column":"temperature","entity_value":"0001","as_of":"2026-10-31T23:00:00+08:00","cadence":"month_end","methods":["acf","pacf","periodogram","stl"],"max_lag":12,"seasonal_period":12,"alpha":0.05}
```

示例签名占位值必须替换为统计上下文返回的真实签名；选择真实时区和观测周期。截止时点前的可见同实体观测被排序并核查间隔；不补缺，不合并重复记录。`max_lag` 同时指定各方法滞后上界或截断滞后，`block_length` 为循环分块均值 Bootstrap 的明确采样步长（2–256），ADF/KPSS的 `regression` 可选 `c` / `ct`。响应含实际分析区间、排除数、原值、逐行来源及可用时间、方法结果/不适用理由、计算依赖版本、`series_sha256`、`analysis_sha256`。时序诊断仅为探索，未经多重校正，不会修改资产或自动决定正式特征。签名可按 `content_sha` 对去掉自身哈希的结果重算。

### 序列预测请求

`contracts/data_foundation/sequence_request.schema.json` 定义 `SequenceRequest`。以下为格式示例，签名、实体和日期均须替换为已审核源数据中的真实值：

```json
{"semantic_sha256":"<实际64位语义签名>","target":"temperature_c","historical_columns":["vibration_mm_s"],"entities":["0001","0002"],"history_start_at":"2024-01-01T00:00:00+08:00","origins":["2024-03-31T00:00:00+08:00"],"cadence":"fixed_seconds","step_seconds":86400,"decision_delay_seconds":3600,"context_steps":12,"horizons":[1,3,7],"models":["multioutput_ridge"],"mode":"future_inference"}
```

`month_start/month_end` 不提供 `step_seconds`；面板实体须明确选择，单序列使用空数组。`future` 可指定 `asset_id/version_id/semantic_sha256/columns/scope`，其中 scope 为 entity（同命名空间）或 global（无实体键），只接受已审核 future_known 计划/预测字段。`development_backtest` 需要 `evaluation_as_of` 和 `confirm_development_only:true`，最多5个严格递增起点；`future_inference` 仅一个起点、一个模型且不接收评价时刻。响应包含 request、源及语义签名、fit 摘要、逐预测实体/跨度/时点、上下文/历史 X/未来 X 来源、回测真实值、按跨度指标和 `result_sha256`。训练窗口明细签名可通过原始签名版本及参数重算，未持久化训练明细。接口为同步有界计算，历史网格最多600步、8个实体、48点窗口、12个跨度、每源100000行、64 MiB；外生每实体/时间/字段最多128个版本；最大训练窗口4800。该接口与自动特征实验、旧模型训练分离，未接通部署、后台任务、原生 BI 和全局盲测。

### 统计诊断驱动的序列候选比较

`SequenceRequest` 可选 `spectral_features:true`，要求 Ridge 及至少16步历史，频谱不适用时失败。`sequence_plan_request.schema.json` 请求形如 `{"template": <SequenceRequest>, "calibration_as_of": "2025-01-01T00:00:00+08:00"}`（模板必须为显式确认的开发回测）。校准早于首个起点，最多2个实体、3个起点。返回预起点诊断签名、共同周期/滞后、候选请求、固定秒窗口建议及 `plan_sha256`。用户确认后调用 comparison，按 `sequence_comparison_request.schema.json` 提交 `{"plan": <原完整计划请求>, "expected_plan_sha256": "<预览签名>"}`。服务端重算计划；不信任客户端候选配置。`plan_sha256=content_sha(plan_identity)` 绑定源版本（包括外生资产）、校准成员和可执行配置；关联阈值按10位小数判断，完整浮点诊断独立保留 `analysis_sha256` 与 `receipt_sha256`（后者对去除自身字段的完整响应重算），不以诊断报告的微小舍入差异改变执行身份。若候选集合或配置改变仍拒绝执行。返回完整逐候选运行结果或失败原因、共同评价成员签名、频域同训练窗签名核验及完整时的开发排名。未使用最终留出锁、未持久化模型或实验，重复开发回测不能宣称为独立测试。所有响应含内容签名，支持独立重算。

### 自动特征实验请求

`feature_study_request.schema.json` 为预览合同，示例：`{"baseline":["x_now"],"candidates":["median_y","range_y"],"ablation_groups":{"variation":["range_y"]},"task_kind":"tabular_regression","model":"linear","folds":2,"test_fraction":0.2,"policy":{"rank_method":"spearman","max_selected":1}}`。实际字段必须是签名视图的非技术 X，二分类须填写准确 `positive_label`、`negative_label`。提交合同为 `feature_study_submission.schema.json`，传入原 request、服务端 `plan_sha256`、`confirm:true` 与 `confirm_test_not_used:true`。开发状态 `queued/running/development_ready/failed`；最终提交必须传 `feature_study_final.schema.json` 规定的 `development_sha256` 与 `confirm:true`，状态 `final_queued/final_running/completed/failed`。计划与相同目标样本集合不可重复注册，重复同一确认只返回现有任务。普通状态接口省略开发逐折原始预测，完整内容签名由服务端校验；证据接口按组和折分页（最多200行），返回该折预测签名、指标和成员签名。最终结果提供冻结特征、实际/预测值、指标和内容签名。权限继承项目及提交者，单机 Feature Worker 执行；该记录不是原有 ModelTask 预测资产。实验只能保证自身不使用最终留出做选择，其他授权访问仍存在。

可选 `preprocessing_candidates: ["robust","yeo_johnson","pca95"]`，仅 `model=linear`，最多3个不同方法。每个候选按同一开发折和全特征组比较；默认空数组保持原有计划；启用时 `plan.preprocessing_contract` 绑定版本与方法参数。推荐接口接受同一 StudyRequest，返回首训练折 X 统计、建议及证据哈希，不替代人工确认。返回的 `cost.preprocessing` 保留实际训练拟合参数、训练 X 签名、输入和输出维数；`development.frozen_preprocessing` 和 `final.preprocessing` 记录冻结/最终实际方案（未启用候选的历史合同可无此字段）。新增 `history_diff` 与 `history_cv` 见 TaskView schema；后者仅审核无量纲输入。

任务目录返回 `kind/task_id/state/normalized_state/subject_id/version_id/progress_done/progress_total/progress_kind/development_ref/final_ref/created_at/updated_at`，`kind` 为 `feature_study/sequence/tabular`，前两类仅本人可见，表格运行继承项目读取权限。`state` 是原存储记录，`normalized_state` 是展示映射，可能已过期；不证明结果签名、当前模型审批或部署有效。`progress_kind` 区分实际拟合与数值子任务，不能相加。详细证据由原接口核验。

## FeatureLab 与 BI

FeatureLab 前缀 `/api/v1/projects/{pid}/feature-lab`，现有兼容接口由 `feature_lab_api.py`、`feature_lab_v2_api.py` 注册。提供语义、算子发现、数据分析仪表盘、候选管理、编译、物化、训练折筛选/搜索、评价及可选高级工具。`contracts/featurelab/evaluation_protocol.schema.json` 中 `selection.rank_method` 支持 `univariate`、`quality_only`、`spearman`、`mutual_information`、`f_score`、`chi_square_binary`，选择证据在每折 `training_feature_selection` 中，不使用IID p值。使用运行服务的 `/docs` 查看实际请求及响应模型。BI 和模型旧接口由相应路由注册；标准来源资产不得使用绕开签名 TaskView 的监督入口。缺少原生依赖时应返回明确不可用状态。

核心标准化、数据和特征规则均须经过项目权限、签名版本及实际适用条件校验；API 调用成功并不证明真实生产门禁通过。

## 模型资产与统一结果读取

以下路径相对于 `/api/v1/projects/{pid}/data-foundation`。

| 请求 | 内容与权限 |
|---|---|
| POST `/assets/{asset_id}/versions/{version_id}/freeze-ridge` | `{request: SequenceRequest, confirm: true}`；仅一个未来预测起点、模型 multioutput_ridge；编辑权限；返回 model_id、model、result_id、result |
| GET `/model-assets?offset=0&limit=50` | 项目模型与已保存结果索引（查看权限，limit 1–100） |
| GET `/model-assets/{model_id}` | 读取已校验数值权重、配置和拟合凭证 |
| POST `/model-assets/{model_id}/predict` | `{asset_id, version_id, request: SequenceRequest}`；保持冻结合同，允许同资产相容版本与不早于拟合的起点；编辑权限；不拟合，返回 model_id、result_id、result |
| POST `/assets/{asset_id}/versions/{version_id}/sequence-forecast?persist=true` | 原请求合同不变，额外持久化服务端计算结果；省略 persist 仍为原有只读计算 |
| POST `/assets/{asset_id}/versions/{version_id}/sequence-comparison?persist=true` | 持久化完整候选比较及失败凭证，原返回结构不变 |
| GET `/model-results/{result_id}` | 已登记 sequence/comparison 原始凭证及完整来源 |
| GET `/model-results/{result_id}/csv` | 统一结果行 CSV；为防电子表格公式注入对危险文本前置单引号，原始字符串查看 JSON |
| GET `/model-result-rows?kind=sequence&reference=...&offset=0&limit=100` | 统一预测结果分页，limit 1–200；可传 expected_evidence_sha256 防止混读 |

`kind` 与 reference 对应：sequence/comparison 为 result_id，study_development/study_final 为 view_id（开发需 variant 和 fold），tabular 为 task_id（可用 variant 作为模型 ID、fold 筛选）。结果字段 scope、prediction_kind、model、variant、fold、sample_id、entity、decision_at、event_at、target_at、horizon、actual、prediction、source_row、source_row_sha256、unit；未提供的字段为 null，不将普通观测时刻推断为预测目标时刻。响应带 evidence_sha256、next_offset、total（旧表格筛选后可能未知）。来源行号沿用原执行器口径，不能跨来源直接对比。特征实验原有所有者与单次最终评价约束不变。旧表格仍需当前批准运行有效。

冻结模型是待独立验证的拟合候选，不意味着生产批准。原训练版本失效、字段/时点/单位不兼容、早于训练起点、权重或来源校验失败均阻断。禁止客户端上传任意权重。序列非 Ridge 权重持久化尚未开放；序列后台任务及项目内部试运行另见下文。

`SequenceRequest.models` 支持最多6个不同模型：`last_value`、`seasonal_naive`、`damped_holt`、`multioutput_ridge`、`ets_additive`、`sarima`。后两者要求 `context_steps>=12` 且 `context_steps>=3*seasonal_period`；当前固定模型结构，不支持逐模型参数搜索、SARIMAX外生 X 或非 Ridge 权重冻结。`sequence-preflight` 使用同一请求 Schema，响应 `status=ready_to_fit`、`training_windows`、`prediction_members`、`prediction_count`、`preflight_sha256`；没有预测值/指标，不承诺收敛。预检及正式结果均包含 `adapter_contract`（静态能力及配置、独立 SHA256）；旧已保存结果保留其原格式。`model-adapters` 包含当前序列、原有表格适配以及基础模型的静态能力和本机依赖可发现状态；不代表实际权重可加载。

## 后台序列任务及最终留出

以下路径仍相对于 `/api/v1/projects/{pid}/data-foundation`。`sequence_job_request.schema.json`、`sequence_job_submission.schema.json`、`sequence_final_confirmation.schema.json` 定义完整请求。

| 方法及路径 | 合同 |
|---|---|
| POST `/assets/{asset_id}/versions/{version_id}/sequence-jobs/preview` | `SequenceJobRequest`：kind=forecast/comparison/study，分别附 forecast 或 comparison，study 还需 final（origins 1–3 个、evaluation_as_of、confirm_rolling_refit=true）；wall_seconds 10–180 |
| POST `/assets/{asset_id}/versions/{version_id}/sequence-jobs` | request、expected_preview_sha256、confirm=true；重新核验计划；重复提交返回原任务 |
| GET `/assets/{asset_id}/versions/{version_id}/sequence-jobs` | 当前用户最近30个本资产版本任务 |
| GET `/sequence-jobs/{job_id}` | 状态、阶段、numeric_children_done、尝试次数、选择凭证、development_id/final_id、资源记录及错误 |
| POST `/sequence-jobs/{job_id}/cancel` | 取消待执行任务或请求终止运行数值子进程；最终阶段取消后封存 |
| POST `/sequence-jobs/{job_id}/retry` | 无已提交开发结果且未消耗最终阶段的失败/取消任务可重试，开发最多3次 |
| POST `/sequence-jobs/{job_id}/final` | expected_development_sha256（development_id）、confirm=true；核验冻结选择，一次最终滚动重训 |
| GET `/model-results/{result_id}` | 已提交的实际序列或比较凭证；最终序列记录 evaluation_scope=final_rolling_refit |

状态：queued → running → completed 或 development_ready → final_queued → final_running → completed；可能 failed、cancel_requested、cancelled。阶段/epoch、进程锁和事务防止取消或失效 claim 发布。崩溃后运行记录标记失败，开发允许人工重试，最终禁止重放。权限按提交者复核；任务仅提交者读取，结果继承项目模型资产读取权限。预检不执行数值拟合，最终成员为日历计划，最终标签直到评价执行才数值化；原始签名文件仍需全量字节验证。旧同步 API 保留，不受内部留出锁全局隔离。当前仅 CPU 数值子任务隔离，未统一旧表格/FeatureStudies 任务表及 GPU 调度。资源记录为实际成功子任务监督结果；失败与取消记录保留错误，不保证完整资源轨迹。

## 统一结果与报告接口

项目前缀 `/api/v1/projects/{pid}/data-foundation`。`GET /result-directory?offset=0&limit=50` 列出引用；`GET /result-options?kind=...&reference=...&version_ref=...` 核验目录选项并返回原证据哈希。`POST /result-slice?offset=0&limit=20&native=false` 使用 `contracts/data_foundation/result_selection.schema.json`（kind、reference、可选 variant/fold/model/entity/horizon/scope；开发实验必须选 variant/fold），输出 manifest、groups、items、next_offset 及明确 backend。后续请求带 `expected_evidence_sha256`、`expected_slice_sha256`，失配阻断。`POST /result-slice/report` 生成签名 JSON；`/result-slice/report-md` 生成 Markdown；`/result-slice/csv` 导出同一切片并防电子表格公式注入；两个文件响应头带 X-Result-Slice-SHA256。`POST /result-slice/lineage/{prediction_id}` 复核样本后转交原证据服务；旧表格运行如果没有可用血缘则返回原错误。`POST /result-slice/native` 需要编辑权限、真实 PyArrow/DuckDB；不存在或受损的原生快照阻断 `native=true` 查询。所有普通统计最多扫描5000条原选择结果；额外展示筛选不会绕过扫描上限。原生路径仍为有界实现，未完成原生依赖实测。

`POST /result-slice/arrow` 要求同时指定 expected_evidence_sha256、expected_slice_sha256，且已经发布完全相同的原生快照。返回 `application/vnd.apache.arrow.stream`、`Cache-Control: no-store` 及 X-Result-Slice-SHA256、X-Result-Evidence-SHA256、X-Native-Receipt-SHA256；超限32 MiB、哈希/行序/类型/源证据失配或缺少依赖均阻断。`native=true` 页结果新增 native_aggregates_verified；DuckDB 以固定分组键独立重算行数、有效数及回归 MAE/RMSE/Bias/WAPE、分类 Brier 和混淆计数，与 Python 规范指标交叉校验，AP/AUC、直方图及校准箱仍由 Python 计算。每次请求仍复核原始证据并扫描有界结果，不能视为大规模查询下推。

## Model Hub 外部模型包与自定义推理（v0.42.44）

前缀：`/api/v1/projects/{pid}/data-foundation/model-hub/`。所有操作沿用项目成员授权。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/models` | 项目模型列表 |
| POST | `/packages` | multipart `package` 上传标准 ZIP 模型包 |
| POST | `/custom-packages` | multipart 表单登记 Python 源码、输入/输出 JSON Schema、可选权重及 requirements.lock |
| GET | `/models/{model_id}/versions` | 模型版本列表 |
| GET | `/models/{model_id}/versions/{version}` | 模型版本、文件摘要及运行时构建状态 |
| POST | `/models/{model_id}/versions/{version}/build` | 按 `TIMEPILOT_MODEL_RUNTIME` 构建或登记运行时 |
| POST | `/models/{model_id}/versions/{version}/predict` | 执行同步推理，JSON body 包含 `input`、可选 `parameters`、`device` 和 `request_id` |
| GET | `/runs` | 当前用户推理记录列表 |
| GET | `/runs/{run_id}` | 读取指定推理凭证及输入/输出 |
| POST | `/models/{model_id}/versions/{version}/jobs` | 提交异步推理任务，返回 `202` 和 `job_id` |
| GET | `/jobs?limit=50` | 查询当前用户的推理任务 |
| GET | `/jobs/{job_id}` | 查询任务状态、阶段和成功结果 |
| POST | `/jobs/{job_id}/cancel` | 仅取消尚未开始的排队任务 |
| POST | `/jobs/{job_id}/retry` | 失败任务在最多3次尝试内人工重试 |
| GET | `/runtime-instances?limit=50` | 查询长驻模型实例状态、设备、请求数和延迟 |

Python Adapter 入口实现 `load(context)`、`predict(batch, context)`、`health()`、`close()`。输入先按包内 JSON Schema 校验，执行结果再按输出合同校验。每次成功/失败的执行均记录模型版本、输入摘要、输出摘要（成功时）、运行时 Provider、延迟和状态。异步任务由独立 `model` Worker 串行消费；同一模型版本/设备/Provider 的实例在 Worker 生命周期内复用，默认最多8个实例，空闲30分钟回收。

运行时默认 `disabled`，不会执行用户代码。`local-dev` 必须同时显式设置 `TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=1`，只适用于开发者本人信任的代码；它是主机子进程，不是安全沙箱。生产使用 `oci`，需 Docker/Podman CLI 和经过审批的运行时镜像。当前 OCI Provider 尚未在本次执行环境中通过真实容器 daemon 验收。详情见 `docs/MODEL_HUB.md`。

## 冻结模型与内部试运行

以下路径相对于 `/api/v1/projects/{pid}/data-foundation`。请求采用 `contracts/data_foundation` 下对应 Schema。

| 请求 | 用途 |
|---|---|
| GET `/task-views/{view_id}/frozen-study` | 已完成最终评价的本人实验，读取数值状态元数据及字段顺序 |
| POST `/task-views/{view_id}/frozen-study/predict` | `FrozenStudyInput`：预期状态摘要、字段顺序、1–5000行（最多16列）的数值/null矩阵及明确确认；仅预览，不登记正式预测资产 |
| GET `/model-assets/{model_id}/lifecycle` | 核验冻结序列模型、验证和内部批准状态 |
| POST `/model-assets/{model_id}/validate` | `ValidateFrozen`：原冻结预测请求改为开发回测、至少两个严格晚于训练的起点、评价截止、每跨度 MAE 上限及可选 WAPE 上限、内部评价确认；仅一次冻结验证 |
| POST `/model-assets/{model_id}/approve-pilot` | `ApproveFrozen`：验证摘要、审核说明、明确内部试运行确认 |
| GET `/deployments`、GET `/deployments/{slot}` | 已登记的项目试运行槽位及版本历史 |
| POST `/deployments/{slot}` | `ChangeDeployment`：预期 revision、model_id 或 null、确认及说明；激活、切换、回滚或停用均追加版本 |
| POST `/deployments/{slot}/predict` | `DeploymentBatch`：当前预期 revision、1–5个单起点冻结预测请求；同一事务登记完整批次 |
| GET `/deployments/{slot}/receipts` | 批次及监控凭证索引，offset/limit |
| GET `/deployments/{slot}/batches/{receipt_id}` | 校验批次及结果引用 |
| POST `/deployments/{slot}/monitor` | `MonitorInput`：已登记 result_id、兼容源版本、语义摘要及 as_of；只匹配已可获得且成熟的真实值 |
| GET `/deployments/{slot}/monitor/{receipt_id}` | 校验追加的独立实际值评价凭证 |

读取遵循原实验所有者或项目查看权限；序列验证、批准、切换、预测和监控需项目编辑权限。编辑者可以自行批准序列内部试运行；外部表格评价另使用第三身份证据审阅。所有内部验证均可通过已有授权源访问，不能作为外部盲测。历史研究预测入口保持独立；`production_eligible=false`。拒绝用户上传权重。

## 新源冻结推理与外部独立评价

以下路径沿用项目 data-foundation 前缀。请求 JSON Schema 位于 `contracts/data_foundation/`。

| 方法及路径 | 合同及返回 |
|---|---|
| POST `/task-views/{view_id}/frozen-study/review-source` | `RawSourceReview`：新资产/版本、审核说明、确认；登记无标签专用语义，冻结沿用原其他源的组合，返回 bundle_id、replacement_reviews |
| POST `/task-views/{view_id}/frozen-study/predict-source` | `RawFrozenInput`：bundle_id、expected_state_sha256、source_rows、as_of（时序带偏移）、replacement_reviews（仅替换的别名）、confirm；返回不可变预测凭证及逐条特征和来源 |
| GET `/frozen-source-results/{result_id}` | 实验所有者及当前项目授权；重新核对模型与源 |
| GET / POST `/external-evaluations` | 企业模式下的有界目录 / `ExternalPlanInput` 冻结预测结果、批次、指标、门槛、评价截止、确认 |
| GET `/external-evaluations/{case_id}` | 所有者或管理员读取计划及聚合凭证，不返回标签 |
| POST `/external-evaluations/{case_id}/deposit` | `ExternalDeposit`：计划摘要、来源说明、精确成员标签、独立性声明；非提交者管理员封存 |
| POST `/external-evaluations/{case_id}/open` | `ExternalOpen`：计划摘要、不可逆确认；同一保管者开启一次 |
| POST `/external-evaluations/{case_id}/approve` | `ExternalApproval`：通过的结果摘要、审阅说明、确认；第三身份管理员只审阅证据 |
| POST `/task-views/{view_id}/feature-study/auto-plan` | `AutoStudyRequest`：StudyRequest 与开发拟合次数预算；返回真实首训练折统计建议及固定执行计划 |
| POST `/task-views/{view_id}/feature-study/auto-submit` | `AutoStudySubmission`：相同请求、auto_plan_sha256、两项人工确认；复用原实验队列 |

外部标签按 `position_sha256` 对齐，`actual` 为字符串（回归有限数值或已审核二分类原标签），时序 `available_at` 为带偏移的真实可用时间；静态不得填虚构时钟。保管者声明其来源。结果只返回整批聚合指标，失败封存不返回秘密值。没有生产激活接口；独立评测不支持序列原生模型。模型结果工作台增加 `kind=tabular_frozen`。

### 标准化推理范围

标准化预检及发布沿用 `StandardizationPlan`，新增可选 `inference_target`；发布请求仍绑定预检哈希和人工确认。请求合同见 `contracts/data_foundation/standardization_plan.schema.json`、`standardization_publish.schema.json`。预检/发布凭证返回 `scope`、`inference_target`、`no_label_rows` 和 `optional_outcome_clocks`；已发布资产的 inspect 返回相应范围摘要。普通监督任务拒绝 `inference_only`；冻结模型来源审核可核验并复用其签名语义。旧普通标准化凭证缺少新字段时按普通范围读取。


### 分区特征资产

在 `/api/v1/projects/{pid}/data-foundation` 下：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/partitioned-task-views` | `{"specification": TaskViewInput, "partition_rows": 5000}`；兼容同步接口；推荐新后台接口。支持单源历史/跨度、多源时序关系 |
| POST | `/partition-jobs` | 同分区请求；HTTP 202，签名持久化并返回任务ID |
| GET | `/partition-jobs`、`/partition-jobs/{job_id}` | 当前所有者的任务、阶段、已处理/阶段总行数、尝试次数及成功凭证 |
| POST | `/partition-jobs/{job_id}/cancel` | 排队立即取消；运行中的取消在检查点生效；提交边界后拒绝取消 |
| POST | `/partition-jobs/{job_id}/retry` | 失败或已取消、未达3次执行上限的同请求重试 |
| GET | `/partitioned-task-views/{asset_id}/history` | 归档/恢复操作历史，含旧状态迁移基线 |
| POST | `/partitioned-task-views/{asset_id}/model-view` | `{"manifest_sha256":"...","confirm":true}`；完整80–20000行、128MiB数据及血缘预算；返回规范TaskView及 `partition_origin` |
| GET | `/partitioned-task-views?offset=0&limit=50&status=all` | 项目资产目录；status 可选 all、active、archived；只校验清单及生命周期摘要 |
| GET | `/partitioned-task-views/{asset_id}` | 全量核对当前源及所有分区文件；返回不可变清单、输出行数、排除计数与每分区摘要 |
| GET | `/partitioned-task-views/{asset_id}/parts/{number}/{kind}` | 当前源及指定分区CSV和血缘摘要校验；kind=data 下载CSV，kind=lineage 下载JSON；不扫描其他分区 |
| POST | `/partitioned-task-views/{asset_id}/lifecycle` | `{"action":"archive","expected_revision":0,"confirm":true}`；恢复 action=restore；乐观版本核对，恢复全量核验 |

清单保留 `rows`（输出）、`source_rows`（全量源记录）、`excluded_source_rows`（固定跨度缺失或未成熟目标排除）、`issues`、`partitions` 及 `manifest_sha256`。旧v1清单缺少新增计数时按原行数解释。分区行范围为输入锚点范围，排除后可能少于范围行数；全空分区不输出文件。历史窗口、预测跨度使用完整源记录索引与原编译器，不把分区边界视为时间边界。普通直接特征和非跨度监督标签仍要求完整覆盖；不能静默截断。上限1,000,000源行、每分区100–20,000源行；每个历史窗口4096候选、每分区200万历史扫描和25万历史血缘引用。多源时序关系采用v3清单、绑定全部源签名及冻结数据集合；关系结构审核支持单源100万/合计400万行，磁盘SQLite计数与有效期审阅。每个关联键最多4096候选、每分区100万候选对及25万总血缘；独立样本多源、DuckDB分区及推理专用源明确拒绝。归档为目录状态，不撤销读权限；不删除任何源或产物，归档状态不允许新建模型输入。模型输入复制后独立校验，归档不撤回既有输入。任务阶段进度按当前阶段计算，不代表全任务百分比；单机Worker异常退出后重建源索引并复用经摘要校验的完整分区检查点，已提交目录可幂等恢复；明确失败或取消清理检查点。并发锁超时返回409，其他合同或完整性拒绝返回422。生命周期请求JSON Schema见 `contracts/data_foundation/partition_lifecycle_input.schema.json`。

### 大规模时序数值回归与自动建模

同一数据基础项目前缀下，以下API仅接受已核验、未归档且包含20,001–1,000,000行的时序分区资产；普通TaskView晋升仍为80–20,000行。权限沿用编辑者提交、任务所有者读取及Worker重新核验角色。

| 方法 | 路径 | 请求 / 返回 |
|---|---|---|
| POST | `/partitioned-task-views/{asset_id}/training-plan` | `{"request":{...训练请求...},"use_llm":false}`；返回模式建议、注册工具序列、预算、计划摘要和零写入计数，不创建训练任务；显式启用LLM时仅发送行数、特征数及模式。 |
| POST | `/partitioned-task-views/{asset_id}/training` | `{"manifest_sha256":"...","features":["price_x"],"train_before":"2025-06-01T00:00:00+08:00","final_from":"2025-09-01T00:00:00+08:00","alphas":[0.0001,0.01,1.0],"mode":"auto","confirm":true}`；202与任务ID；`mode`省略时兼容旧版 `ridge` |
| GET | `/partition-training`、`/partition-training/{job_id}` | 所有者最近50个任务或指定任务；阶段扫描进度、开发/最终摘要、错误 |
| POST | `/partition-training/{job_id}/final` | `{"development_sha256":"...","confirm":true}`；冻结方案最终评价排队，重复请求返回原状态 |
| POST | `/partition-training/{job_id}/retry` | 原任务失败后重试，最多3次执行尝试；最终重试固定开发摘要和参数 |

合同见 `contracts/data_foundation/partition_train_request.schema.json`、`contracts/data_foundation/partition_train_plan.schema.json`、`contracts/data_foundation/partition_train_final.schema.json`。建议接口为只读模式建议，计划摘要用于审阅，不作为授权凭证；注册执行器依据显式训练请求运行。时间必须显式带UTC偏移；训练和验证边界分别排除当时尚未成熟的标签，最终留出独立确认。`ridge`训练期标准化并求解最多4种正则参数；`auto`最多32列、11候选（均值基线、全特征/筛选组Ridge、单轮全量SGD、最多5万训练行的决策树），开发返回`diagnostics`、`ranking`、`selected_features`、`feature_comparison`、`candidates`、`skipped_candidates`、`winner`等，诊断与填补参数仅来自训练集；各候选验证成员一致，验证MAE最低者冻结，不用验证集重拟合。每个阶段扫描全资产，但开发阶段不解析最终留出Y的数值。每分区每个数据/血缘文件128MiB上限；`ridge`明确拒绝非数值/缺失X/Y；`auto`仅对空白X应用冻结训练均值，排除全缺失/常数训练列，非法数值与缺失Y拒绝；三组至少20条。源、分区、血缘摘要在计算中核验。按相同冻结源、数据集合与特征配方（忽略分区大小和普通max_rows）建立项目级唯一声明，禁止改参数重开留出。原数据可被项目授权者读取，内部留出不构成独立外部盲测。训练任务恢复以同一冻结请求从阶段起点重跑；暂无训练取消、模型生产发布或跨项目盲测锁。`/task-index` 汇总其状态与结果摘要。


特征实验请求支持 `compare_forest`（默认false）。自动规划请求 `tool_sequence` 仅允许 `recommend_preprocessing`、`preview_feature_study` 按序执行。`auto-submit` 以相同请求摘要和计划摘要幂等返回原研究记录；变更预算、工具或请求不得重用原计划。返回 `automatic_plan` 包含预算、计划拟合次数、原请求及计划摘要、工具序列；历史手动/旧自动实验未保存此凭证时不补造。最终评价仍需独立确认。外部评价计划请求支持 `result_kind=tabular_frozen`（默认）或 `sequence`。


### 分区回归最终结果（新完成的实验）

| 方法 | 路径 | 返回 |
|---|---|---|
| GET | `/partition-training/{job_id}/prediction-asset` | 全量核验冻结模型、CSV分区、Markdown报告及SQLite索引；返回 `partition-regression-result-v1` 清单及摘要 |
| GET | `/partition-training/{job_id}/prediction-asset/query` | 参数 `entity`（精确匹配）、`start`（含）、`end`（不含）、`offset`、`limit`（1–200，默认50）、`group`（entity/month）、`group_offset`（每组页50）；返回匹配全量聚合、残差直方图、分组指标与逐样本页 |
| GET | `/partition-training/{job_id}/prediction-asset/model` | 冻结数值模型JSON；摘要 `model_sha256` |
| GET | `/partition-training/{job_id}/prediction-asset/report` | 评价Markdown，摘要 `report_sha256` |
| GET | `/partition-training/{job_id}/prediction-asset/parts/{number}` | 单个原分区编号的最终评价CSV，摘要见清单；空分区不输出 |
| GET | `/partition-training/{job_id}/prediction-asset/lineage/{sample_id}` | 定位原特征分区并核验原源与该分区，返回完整样本血缘 |

所有读取沿用训练任务所有者及项目授权；未完成提交返回422，旧已完成实验没有行资产则返回404。目录 `/result-directory` 增加 `partition_final`，`/result-options` 返回 `reader=partition_prediction_asset`，进入专用工作台；旧 `result-slice` 上限不变。结果目录本身只提供元数据，打开时核验原任务签名、清单和全部结果文件。筛选读取签名索引，不重新评价或拟合；行号/时间窗/分组值均按实际记录，UTC月分组。`residual=prediction-actual`；WAPE分母为绝对实际值之和，分母零时返回null；空筛选返回0行、空直方图和null指标。结果资产保存上限1GiB（CSV和索引），非防管理员篡改签名。历史原特征血缘可能因源版本失效而无法重新核验，已发布评价摘要及模型文件仍按自身收据核验。

### 大规模回归：多策略、滚动及跨实体诊断

原 `POST /partitioned-task-views/{asset_id}/training` 和 `training-plan`（其 `request` 子对象）增加三个可选字段；`mode=auto` 才允许高级设置。旧请求默认为 `feature_strategy=pearson`、空 `rolling_starts` 和空 `holdout_entities`，历史任务请求摘要不重写。

| 字段 | 类型及约束 | 含义 |
|---|---|---|
| `feature_strategy` | `pearson`（API默认）/ `multi_strategy` | 全特征及 Pearson 子集对照；高级模式加入互信息和置换贡献子集、训练集探索性检验 |
| `rolling_starts` | 0–3 个严格递增含时区时间，早于 `train_before` | 早期验证起点；相邻起点（含主训练截止）形成互不重叠的验证窗口，主验证结束仍为 `final_from` |
| `holdout_entities` | 0–64 个唯一非空真实实体 ID | 在主验证窗口内进行独立跨实体诊断，训练和开发选模均排除留出实体 |

高级计划返回 `membership_preview`：按折统计训练/验证/后续未评分行数、边界未成熟样本及可选实体三组样本量；一次签名元数据扫描，`numeric_values_parsed=0`，不创建任务。每折训练、验证和后续未评分样本至少20行；实体诊断的其余实体训练/其余实体验证/留出实体验证均至少20行，每个指定实体须有合格验证成员。新声明提交前再次检查；有问题返回422，不创建新任务。百万行同步预检仍需要一次全资产扫描。高级配置保持确定性自动模式，`use_llm=true` 时不调用外部服务（`fallback_reason=advanced_options_require_auto`）。预览 `max_candidates` 指每次开发运行上限，`max_development_runs` 指折数加独立实体开发次数，`max_candidate_evaluations` 是两者乘积，不包含单一冻结策略的留出实体评分和最终确认后的评价。

任务开发收据新增 `statistical_evidence`、`rankings_by_strategy`、`strategy_comparison`（高级特征模式）；含滚动/实体设置时新增 `rolling_validation`（逐折成员摘要、预处理、排名和验证分数，以及策略加权 MAE）及 `entity_validation`（独立选模与留出实体分数、成员摘要）。跨折仅在所有折均成功的候选参与汇总。主模型仍从主训练截止前的成熟标签拟合结果冻结；最终 API 和数值 JSON 格式不变。报告包含上述摘要，完整证据仍在签名开发收据。实体诊断不改变主模型且并非完全冷启动；已准备特征的已知历史和关系可能包含跨实体信息。

## 分区冻结预测及预算规划

以下路径相对 `/api/v1/projects/{pid}/data-foundation`。全部使用项目/所有者权限；正式写入需显式确认。

| 方法及路径 | 请求/结果 |
|---|---|
| GET `/partition-forecast-models` | 当前所有者已完成并有冻结数值资产的模型列表；模型及特征摘要、原组合、目标时钟 |
| POST `/partition-forecast-models/{job_id}/review-source` | `RawSourceReview`（asset_id, version_id, review_note, confirm）；复用语义审核/无标签标准资产并发布兼容组合 |
| POST `/partition-forecasts/preflight` | `ForecastRequest`；只读核验原模型与来源、计数所选成员；不提交预测 |
| GET/POST `/partition-forecasts` | 列出/提交持久化任务，提交返回202；同一确认请求幂等 |
| GET `/partition-forecasts/{job_id}` | 阶段、行数、状态及错误 |
| POST `/partition-forecasts/{job_id}/retry` 或 `/cancel` | 失败重试（最多3次尝试）/排队取消 |
| GET `/partition-forecasts/{job_id}/manifest` | 全量文件摘要核验及结果清单 |
| GET `/partition-forecasts/{job_id}/query?offset=0&limit=50` | 分页1–200行，完整已回填成员监测指标 |
| GET `/partition-forecasts/{job_id}/parts/{number}/{kind}` | data CSV 或 lineage JSON，核验对应文件摘要 |
| POST `/partition-forecasts/{job_id}/actuals` | `ActualBatch`：最多5000条 sample_id/actual/available_at，manifest_sha256、evaluation_as_of、source_reference、confirm；原子追加，重复一致记录幂等 |
| POST `/partitioned-task-views/{asset_id}/training-agent-plan` | `PartitionAgentPlan`：原训练请求、max_candidate_evaluations(1–110)、use_llm、max_llm_calls(1–3)；返回只读计划、证据及摘要 |

正式 `ForecastRequest` 见 `contracts/data_foundation/partition_forecast_request.schema.json`：model_job_id/model_sha256、bundle_id、decision_from（含）/decision_before（不含）、as_of、可选 run_at、replacement_reviews、partition_rows、confirm。时钟必须含时区，decision_from < decision_before <= as_of，定时不早于 as_of。实际值合同见 `partition_forecast_actuals.schema.json`，需 target_at <= available_at <= evaluation_as_of <= 当前时间。缺失目标时钟的模型允许预测但不能回填。无重复周期、未发布部分续算或自动修订标签。模型版本不可变，暂无生产激活指针。

训练请求新增可选 `max_candidate_evaluations`：限制候选策略与验证折对数（实体独立诊断另计一轮开发，冻结后最终评分不计）。旧 training-plan 保留原 `max_candidate_evaluations` 绝对容量字段，新增 `configured_candidate_evaluation_upper_bound` 按配置计算。新 agent 返回的计划无训练授权，用户确认后走原训练接口。

## 统一预测工作台和监测扩展

下列接口仍位于 `/api/v1/projects/{pid}/data-foundation`，按既有所有者/项目授权执行。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/task-index?offset=0&limit=50` | 七类任务状态（含标准化和分区计算），保留原进度、引用及权限 |
| GET | `/partition-forecast-models/{job_id}` | 按精确ID核验已冻结模型及摘要，供历史选择及深链接 |
| GET/POST | `/forecast-model-use` | 所有者命名选择版本的目录/修订，写入需确认、理由与expected_revision |
| GET | `/forecast-model-use/{name}/history?offset=0&limit=50` | 倒序修订历史，选择旧版本后提交新修订回退 |
| POST | `/partition-forecasts/{job_id}/business-actuals/preflight` | 业务键匹配，零写入，返回总匹配/歧义/缺失及前100行预览 |
| POST | `/partition-forecasts/{job_id}/business-actuals` | 同合同、确认并重新匹配，原子追加，冲突拒绝 |
| GET | `/partition-forecasts/{job_id}/trend` | 完整监测时桶，支持entity/start/end/axis/bucket |
| GET | `/partition-training/{job_id}/prediction-asset/trend` | 完整已冻结最终评价时桶 |
| GET | 上述两个 `/trend/arrow` | 增加expected_sha256，重新计算并核验聚合后DuckDB/Arrow IPC，8 MiB上限 |
| GET | `/result-directory`、`/result-options` | 新增partition_forecast目录及专用结果reader，核验manifest_sha256 |

趋势axis=decision/target，bucket=day/week/month，时间UTC，start含、end不含，缺省目标时点用于预测，缺省决策时点用于最终评价。返回全部范围统计、missing_clock_rows、最多2000个items及trend_sha256。匹配实际值变化后旧摘要失效（409），原生依赖缺失422；Arrow凭据`X-Trend-SHA256`。聚合在已校验SQLite索引完成，真实DuckDB注册、排序并验证时桶Arrow表，原生BI加载的仅为时桶汇总。版本并发冲突409，旧请求不重写，生产资格始终false。请求合同见`contracts/data_foundation/forecast_model_use.schema.json`和`contracts/data_foundation/forecast_business_actuals.schema.json`。

## v0.42.29 业务身份、序列基线及汇总

智能导入 TransformRecipe 和语义审批新增 `canonical_entity_identity`（默认 false）。启用须明确映射 `series_id`，排除汇总行，确认编码与统计范围；默认 false 时原配方及历史摘要不变。序列模型新增 `croston_sba`（非负目标，alpha=0.1，零值保留，输出常数率）。序列结果新增 `panel_totals`，按模型、起点、决策时点、跨度、目标时点核验完整实体成员后计算合计，禁止作为价格或温度合计解释。

原两个分区趋势及 Arrow 接口支持 `aggregation=mean|sum`。默认 mean 保持原合同；sum 仅接受 axis=target，要求显式实体/目标时间及筛选后唯一实体目标键；返回 `sum_prediction`、`sum_paired_prediction`、`sum_actual`，未匹配时实际值合计为空。sum 参与摘要核验，误差指标仍按匹配行。仅调用者确认可加数量时使用。详见业务专项指南。

## 持续预测

以下路径均在项目 data-foundation 路由下，沿用所有者与项目权限。`GET/POST /forecast-cycles` 查询/创建周期计划（`forecast_cycle_request.schema.json`）；`GET /forecast-cycles/{cycle_id}/history` 查看最近版本和执行记录；`POST /forecast-cycles/{cycle_id}/bundles` 登记已审核输入（`forecast_cycle_bundle.schema.json`）；`POST /forecast-cycles/{cycle_id}/state` 以修订号暂停或恢复（`forecast_cycle_state.schema.json`）；`POST /forecast-cycles/{cycle_id}/monitor` 按对齐周期评价（`forecast_cycle_monitor_request.schema.json`）；`POST /partition-forecasts/{job_id}/monitor` 按固定预测清单摘要评价（`forecast_monitor_request.schema.json`）。新预测清单携带训练参照的 `feature_drift`，旧清单兼容。接口返回描述性漂移和人工审阅建议，参见 [持续预测指南](CONTINUOUS_FORECASTS.md)。

## 业务模板与未来分组留出接口

项目路径前缀 `/api/v1/projects/{project_id}/data-foundation`。GET `/business-templates` 读取五种配置建议目录；POST `/assets/{asset_id}/versions/{version_id}/business-template` 接收 `template_id`、`semantic_sha256`、可选 `target_column`，返回匹配字段、缺项、默认序列参数、审核事项和 `suggestion_sha256`，不执行训练。

已有 `/task-views/{view_id}/feature-study/preview` 的请求增加可选 `domain_holdout`，示例：`{"kind":"entity","entities":["D04","D05"]}` 或 `{"kind":"condition","condition_feature":"condition_code","condition_values":[2]}`。需要已审核时间 TaskView，工况仅支持有限离散直接锚点编码，且不允许作为本次模型 X。提交与最终确认沿用原接口。最终分类结果追加 `classification_evidence` 和 `classification_baseline_evidence`，保留旧版主要指标字段。未提供 `domain_holdout` 时计划摘要维持原默认合同。


## v0.42.32 数据接入与模型维护接口

周期版本登记 `POST /forecast-cycles/{cycle_id}/bundles` 增加可选 `capture_receipts`，按已审核源别名提供接入凭证与SHA256。核验精确源文件摘要及行数后登记，既有登记不重写。详见 [持续预测与监测](CONTINUOUS_FORECASTS.md)。

`POST /forecast-comparison` 接受 `reference_job_id`、`reference_manifest_sha256`、`candidate_job_id`、`candidate_manifest_sha256`、`evaluation_as_of`，可选 `min_matched`（30）、`min_coverage`（0.8）。返回配对误差、覆盖率、比较证据摘要、逐样本胜负及只读建议。项目路径与现有数据基础路由相同。模型、来源、成员或实际值冲突时拒绝。

表格特征实验请求增加可选 `operating_point`：`false_negative_cost`、`false_positive_cost`（大于0、至多1000）、`calibrate`。仅二分类适用。开发及最终结果分别包含 `classification_operating_point`；原 `classification_evidence` 和原始预测保持不变。参数在开发集样本外分数上选定，最终留出不调参；v0.42.32校准和阈值仅用于独立评价；v0.42.33增加显式冻结策略推理。

## v0.42.33 维护及分类推理

`POST /forecast-maintenance/reviews` 接受 name、expected_revision、comparison（原比较请求）、comparison_sha256、decision（retain/switch）、note及confirm。服务器重新计算比较，验证项目、模型合同、修订和证据摘要；切换要求至少30条共同实际值、覆盖率至少80%、MAE改善及双方发布早于登记的实际值可用时刻。相同请求幂等，冲突拒绝。`GET /forecast-maintenance/{name}/history` 返回已核验维护记录。该指针用于人工命名模型选择，非生产审批，已提交周期与任务保持固定。

冻结模型元数据返回可用的 classification_policy；既有预计算及原始源推理请求可显式提供 expected_policy_sha256。核验策略、开发及最终证据后返回原分数，并附校准分数及类别。未提供摘要时沿用原行为。`GET /frozen-source-results/{result_id}/classification.csv?expected_policy_sha256=...` 导出经核验的分类结果与策略、结果摘要。无标签预测不产生评价指标。


## v0.42.34 预测可靠性与数据修订接口

以下路径相对现有项目 data-foundation API 前缀，继承项目/所有者权限。

| 方法及路径 | 功能 |
| --- | --- |
| GET `/forecast-runtime-status` | 当前所有者周期、到期积压、容量等待及预测任务状态计数 |
| GET `/partition-forecasts/{job_id}/actuals/{sample_id}/history` | 当前实际值、`current_sha256`、修订号与核验后的历史 |
| POST `/partition-forecasts/{job_id}/actual-revisions` | 明确确认后追加修订，返回修订收据 |

修订请求见 `contracts/data_foundation/forecast_actual_revision.schema.json`：`manifest_sha256`、`sample_id`、`expected_record_sha256`、`actual`、`available_at`、`evaluation_as_of`、`source_reference`、`reason`、`confirm`。实际值为有限数值；可用时间严格晚于上一版本且不晚于评价截止与当前时刻。旧的 `/actuals` 追加接口继续保留冲突拒绝规则。监测与比较按截止重建版本；最新列表和趋势采用当前值。维护切换遇到晚于比较截止的实际值登记/修订返回409；必须重新查询比较证据。周期版本登记中的 `capture_receipts` 支持精确原物理文件或单步正式标准化发布血缘。

### 系统资源诊断（v0.42.39）

`GET /api/v1/system/workers` 保持原管理员诊断权限及队列状态合同，新增 `resources`：`as_of`、`scope`、`process`、`host_memory`、`data_volume`、`unavailable`。`process.cpu_percent` 以单逻辑核为 100%，首个或不足 0.25 秒的采样返回 null；RSS 为字节，线程为 API 进程线程数。主机内存和数据卷可用空间为即时统计，不包含外部 Worker 的逐进程资源计量。队列新增 `df_partition_forecasts`、`df_cycle_slots`、`model_task_runs`，其中周期记录为历史状态计数。未获得的指标保持 null 或列入 unavailable，不视为零。


## Model Hub CPU-first 数据绑定（v0.42.46）

以下路径相对于 `/api/v1/projects/{pid}/data-foundation`。绑定创建与任务提交的请求结构分别见 `contracts/data_foundation/model_data_binding.schema.json` 和 `contracts/data_foundation/model_binding_job.schema.json`。

| 方法与路径 | 用途 |
|---|---|
| GET `/model-hub/data-sources` | 列出已验证的 TaskView 数据源 |
| GET `/model-hub/binding-template?model_id=...&version=...&source_view_id=...` | 根据字段名生成不含语义猜测的自动映射建议 |
| GET `/model-hub/bindings` | 列出项目模型数据绑定 |
| POST `/model-hub/bindings` | 将模型版本与 TaskView、字段映射绑定 |
| GET `/model-hub/bindings/{binding_id}` | 读取并重新校验绑定的源数据、DataContract 血缘及模型输入合同 |
| POST `/model-hub/bindings/{binding_id}/preview?offset=0&limit=10` | 预览 ModelBatch 输入 |
| POST `/model-hub/bindings/{binding_id}/jobs` | 提交分块 CPU 异步推理 |
| GET `/model-hub/binding-runs` | 查询批量推理批次 |
| GET `/model-hub/binding-runs/{binding_run_id}` | 查询批次及子任务状态 |
| POST `/model-hub/binding-runs/{binding_run_id}/cancel` | 取消尚未开始的子任务 |
| POST `/model-hub/binding-runs/{binding_run_id}/retry` | 重新提交失败或取消的分块；已成功分块不重复执行 |

当前绑定数据源为已物化 TaskView。平台会复核实际 CSV SHA256，并将分块请求持久化；每个批次最多 8 个在途分块，支持失败/取消分块重试。模型推理输出需包含与输入样本数一致的数值 `predictions` 数组，成功批次可在 Result Workbench 中通过 `model_hub_batch` 读取。数据绑定推理固定使用 CPU；GPU、Kubernetes、图结构/多模态输入及分类输出适配尚未纳入本版本。
