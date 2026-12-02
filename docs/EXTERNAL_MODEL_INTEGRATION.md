# 外部模型接入与发布设计

## 1. 建设目标

TimePilot 需要形成统一的模型资产管理和推理服务层，使 BrandCast 汽车销量预测模型以及其他项目独立训练的模型，可以经过标准化登记、验证、发布、调用和监测，在项目工作台中持续使用。

模型接入覆盖两种运行方式：

- **本地模型包**：将训练产物、预处理参数、输入输出合同和评价凭证打包，导入 TimePilot，由受控运行时执行推理。
- **外部模型服务**：模型继续运行在独立服务器、容器或 GPU 集群，TimePilot 登记其服务地址和接口合同，通过受控 HTTP 适配器调用。

两种方式共用模型注册、版本、评价、部署、路由、结果和监测体系。训练平台可以继续独立演进，TimePilot 负责统一接入与服务治理。

## 2. v0.42.41 现有能力与缺口

### 2.1 已有能力

| 现有模块 | 当前职责 | 可复用内容 |
|---|---|---|
| `model_adapters/` | 内置模型适配器和能力目录 | 模型接口抽象、能力声明 |
| `model_task_*` | 项目级表格模型任务 | Y/X、数据版本、训练与验证流程 |
| `data_foundation/model_assets.py` | 冻结序列 Ridge 模型资产 | 模型摘要、来源绑定、不可变凭证 |
| `data_foundation/deployments.py` | 冻结序列模型内部试运行 | 验证、人工批准、部署槽位、版本回滚、批量预测和实际值监测 |
| `partition_model_results.py` | 大规模预测结果落盘与分页读取 | 文件校验、分区结果、行级血缘和指标查询 |
| `prepared_partition_inference.py` | 大规模冻结数值模型离线推理 | 模型和输入摘要校验、分批推理 |
| `forecast_cycles.py`、`forecast_monitoring.py` | 周期预测和实际值监测 | 预测批次、迟到真实值、误差与覆盖率 |
| `worker_runtime.py`、`worker_supervisor.py` | 后台任务执行和进程租约 | 独立进程、心跳、任务隔离 |

### 2.2 当前限制

1. `ModelAssets` 当前只接受 `frozen-sequence-ridge-v1`，通过系统内的序列预测流程拟合并保存 Ridge 状态，没有通用外部模型包导入入口。
2. `Deployments` 的兼容性检查依赖序列模型的 `configuration`、`source` 和 `future` 字段，不能直接管理 LightGBM、车型专属模型或远程推理服务。
3. 当前内部试运行明确返回 `production_eligible=false`，不能将内部批准解释为生产发布。
4. 分区冻结模型已有离线推理脚本，但尚未形成在线 API、后台推理队列和服务级模型路由。
5. `PluginRegistry` 主要服务于 TimePilot 内部训练，不具备外部模型版本登记、模型包校验、部署和运行时隔离能力。
6. 现有模型结果目录能够统一展示部分结果，但外部模型还没有完整的输入合同、模型版本和部署凭证贯通。

因此，应在现有项目模型任务、数据合同和结果工作台之上增加通用 Model Hub，不应把外部模型伪装成当前的冻结 Ridge 格式。

## 3. 总体架构

```mermaid
flowchart TD
    A[BrandCast / 外部训练平台] --> B[模型导出 SDK / CLI]
    B --> C[模型包或远程服务登记]
    C --> D[模型包校验与版本注册]
    D --> E[Model Registry]
    E --> F[模型评价与审批]
    F --> G[部署管理与路由策略]
    H[TimePilot 项目数据] --> I[DataContract / TaskView]
    I --> J[时点特征编译与输入校验]
    J --> K[Model Serving Gateway]
    G --> K
    K --> L[本地适配器运行时]
    K --> M[外部 HTTP / GPU 服务]
    L --> N[统一预测结果与血缘]
    M --> N
    N --> O[结果工作台 / BI / 报告]
    N --> P[实际值回填与漂移监测]
```

核心职责分为六层：

1. **Model Package**：模型文件、预处理状态、输入输出合同、路由配置、评价证据。
2. **Model Registry**：模型身份、不可变版本、文件摘要、来源和权限。
3. **Model Evaluation**：统一回测、独立留出、覆盖率、基线比较和发布门槛。
4. **Model Runtime**：Ridge、LightGBM、ONNX、PyTorch 隔离运行时及远程 HTTP 适配器。
5. **Model Serving**：同步推理、批量推理、后台任务、车型路由、版本切换和回滚。
6. **Model Monitoring**：请求量、延迟、错误率、特征漂移、真实值覆盖率和分跨度误差。

## 4. 统一模型包规范

模型包建议采用 ZIP 文件，根目录至少包含：

```text
model-package/
  manifest.json
  contracts/
    input.schema.json
    output.schema.json
    feature.schema.json
  preprocessing/
    preprocessing.json
  routing/
    routing.json
  artifacts/
    ...
  evaluation/
    metrics.json
    evaluation_manifest.json
  examples/
    request.json
    response.json
  README.md
  LICENSE
```

### 4.1 manifest.json

统一登记以下字段：

| 字段 | 说明 |
|---|---|
| `format` | 固定为 `timepilot-model-package/v1` |
| `model_id` | 稳定模型标识，例如 `brandcast_vehicle_sales` |
| `revision` | 不可变模型版本，关联训练运行 ID 或 Git commit |
| `display_name` | 用户可读名称 |
| `domain` | 业务领域，例如 `vehicle_sales` |
| `task_kind` | `panel_forecast`、`tabular_regression`、`classification` 等 |
| `model_family` | `ridge`、`lightgbm`、`onnx`、`torch`、`remote_http` 等 |
| `input_contract` | 输入合同 ID、版本及 SHA256 |
| `output_contract` | 输出合同 ID、版本及 SHA256 |
| `preprocessing` | 预处理文件、格式及 SHA256 |
| `components` | 子模型及其权重文件清单 |
| `routing` | 路由配置文件及 SHA256 |
| `evaluation` | 评价报告、数据切分和指标证据 |
| `runtime` | Python、依赖、设备和适配器版本 |
| `provenance` | 训练代码提交、训练运行 ID、数据版本摘要和训练截止时点 |
| `license` | 模型和第三方组件许可信息 |

每个模型文件必须声明相对路径、文件格式、字节数和 SHA256。导入时检查 ZIP 路径穿越、符号链接、重复路径、文件数量、总大小和摘要。模型包只能进入隔离暂存目录，完整校验后原子发布。

SHA256 用于完整性核验，不等同于发布者身份认证。正式环境还应增加受信任发布密钥签名及签名者权限管理。

### 4.2 运行格式策略

| 格式 | 接入方式 | 安全策略 |
|---|---|---|
| Ridge 参数 JSON | TimePilot 内置适配器 | 只读取明确的数值参数 |
| LightGBM 原生模型文件 | LightGBM 适配器 | 固定依赖版本，禁止加载任意 Python 对象 |
| ONNX | ONNX Runtime 适配器 | 固定算子集合和运行时版本 |
| PyTorch safetensors | 专用模型适配器 | 固定模型结构代码和依赖，隔离进程 |
| `.pt`、pickle、joblib | 默认拒绝 | 只有经审查的可信执行环境才可单独启用 |
| 外部 HTTPS API | Remote HTTP 适配器 | HTTPS、服务白名单、超时、身份认证和合同校验 |

导入模型时不自动执行包内 Python 文件，不自动安装包内依赖，不启用 `trust_remote_code`。GPU 模型应由独立推理进程或独立服务承载，不在 FastAPI 主进程中直接加载 CUDA 权重。

## 5. 汽车销量业务输入输出合同

### 5.1 输入数据

建议将汽车销量预测统一为月度面板预测：

| 标准字段 | 含义 | 要求 |
|---|---|---|
| `entity_id` | 车型或品牌的标准实体 ID | 必须稳定、可映射 |
| `brand_id` | 品牌 ID | 按实际预测层级提供 |
| `vehicle_model_id` | 车型 ID | 车型级预测必需 |
| `event_time` | 销量所属月份 | 月初日期，统一 `MS` |
| `target` | 月销量 | 单位为辆 |
| `available_at` | 数据实际可获得时间 | 用于防止未来信息泄漏 |
| `decision_time` | 本次预测决策时点 | 明确预测起点 |
| `future_features` | 已知未来计划或外生变量 | 必须具备发布时点和可用时点 |
| `vehicle_attributes` | 车型属性 | 字段、类别字典及版本必须冻结 |

具体字段映射由项目数据语义审核完成。模型包声明必需字段、类型、单位、缺失处理、类别字典、输入顺序、历史窗口和支持跨度。

模型预处理应保存训练时的数值缩放参数、类别编码、缺失值处理、车型身份映射及特征顺序。TimePilot 不得自行重新拟合这些参数。

### 5.2 输出数据

统一输出至少包括：

- `entity_id`、`decision_time`、`target_time`、`horizon`
- `prediction`、`unit`
- 可选 `lower`、`upper`、`quantiles`
- `model_id`、`model_revision`、`deployment_revision`
- `route_id`、`route_reason`
- `input_contract_sha256`、`feature_snapshot_sha256`
- `prediction_status`、`fallback_reason`

输出值需经过有限数值、单位、预测跨度、实体范围和非负约束检查。截断负值、归一化份额和整数取整等处理都必须写入模型合同，不能静默修改预测结果。

### 5.3 时点约束

输入必须通过 TimePilot 已有的 DataContract、语义审核和 TaskView 时点编译。预测决策时点只能使用当时已经可获得的数据；未来计划或外生预测必须保留真实签发时间和可用时间。训练截止时间、验证时间、最终留出时间和预测决策时间均需写入模型版本凭证。

## 6. 模型注册、运行时与服务模块

### 6.1 Model Registry

新增模块建议：

- `src/timepilot/model_hub/package_import.py`
- `src/timepilot/model_hub/registry.py`
- `src/timepilot/model_hub/contracts.py`
- `src/timepilot/model_hub/provenance.py`

注册信息分为模型主体和模型版本。模型主体表示一个长期模型产品；版本表示一次不可变训练产物。版本不得覆盖，只允许新增版本、停用或退役。大型模型文件存放在 `TIMEPILOT_HOME/models/`，数据库只保存元数据、文件清单和索引。

建议表：

| 表 | 核心字段 | 用途 |
|---|---|---|
| `model_registry` | project_id, model_id, name, domain, owner | 模型主体 |
| `model_revisions` | model_id, revision, manifest, manifest_sha256, status | 不可变模型版本 |
| `model_artifacts` | revision, path, format, size, sha256 | 模型文件索引 |
| `model_evaluations` | revision, protocol, metrics, evidence_sha256 | 评价与审批依据 |
| `model_deployments` | slot, revision, state, deployment_revision | 部署状态及版本历史 |
| `model_routes` | slot, scope, entity_key, horizon, model_component | 子模型路由 |
| `model_prediction_jobs` | job_id, deployment_revision, status, progress | 后台推理任务 |
| `model_service_metrics` | revision, timestamp, latency, errors, requests | 服务运行指标 |

### 6.2 Model Adapter

新增统一接口：

```python
class ExternalModelAdapter:
    def validate_package(self, package_dir, manifest): ...
    def load(self, artifact_dir, runtime_config): ...
    def predict(self, model, inputs, context): ...
    def health(self, model): ...
    def close(self, model): ...
```

适配器由 TimePilot 代码注册，模型包只能选择已经审核的 `adapter_id`。每个适配器声明支持的任务、输入结构、设备、批量规模、预测跨度及依赖版本。

第一批建议实现：

1. `ridge_json_adapter`
2. `lightgbm_adapter`
3. `onnx_adapter`
4. `remote_http_adapter`

PyTorch 适配器放到独立 GPU 推理运行时，后续再接入。

### 6.3 Model Runtime Manager

负责模型加载、缓存、卸载、设备分配和并发控制。

- 同一模型版本只加载一次，按 revision 缓存。
- CPU 模型和 GPU 模型分开管理。
- 推理请求设定超时、最大批量、最大并发和内存限制。
- 模型加载失败时标记为 `unavailable`，不能自动切换到其他未经批准的模型。
- 运行时升级必须重新执行兼容性和数值一致性验收。

模型运行状态至少包括 `registered`、`verified`、`loaded`、`unavailable` 和 `retired`。

### 6.4 Model Serving Gateway

新增服务门面，统一完成：

1. 校验项目权限及部署槽位。
2. 获取当前有效部署版本。
3. 校验输入合同和数据快照。
4. 按路由规则选择子模型。
5. 调用本地适配器或外部服务。
6. 校验输出合同。
7. 写入统一预测结果和推理凭证。
8. 记录耗时、错误、模型版本和路由依据。

小批量 CPU 推理可同步返回；大批量或 GPU 推理进入后台队列，返回 `job_id`，通过任务状态和结果接口读取。

## 7. 车型模型组合与路由

汽车销量模型通常由多个层级和多个预测跨度组成。建议一个模型版本可以包含多个子模型，避免将几十个车型模型拆成几十个互相独立的模型产品。

路由键建议为：

```text
业务领域 + 目标变量 + 预测层级 + 实体标识 + 预测跨度
```

例如：

```text
vehicle_sales / monthly_sales / national / all / H1
vehicle_sales / monthly_sales / brand / BRAND_A / H3
vehicle_sales / monthly_sales / vehicle_model / MODEL_A01 / H6
```

路由规则必须版本化，明确每个键对应的模型组件、支持跨度和回退策略。预测记录应保留实际选中的组件及原因。

对于车型属性共享表示、车型专属小模型，可以将模型包设计为：

- 共享属性编码器或共享特征转换模块；
- 品牌级或车型级预测头；
- 车型身份与属性版本；
- 路由表；
- 必要的层级约束及后处理配置。

如果采用“全国总量—品牌份额—车型份额”的分层预测，应分别保存总量与份额预测证据，验证各层份额非负、和为 1，以及汇总销量的一致性。份额归一化必须在合同中明确。

没有通过评价的车型不能静默调用其他车型模型。可以回退到同层级、同目标口径的已审核基线，并在结果中标记 `fallback_reason`；无法保证口径一致时直接拒绝预测。

## 8. 评价、发布和回滚

建议采用统一生命周期：

```text
registered
  -> verified
  -> evaluated
  -> approved
  -> staged
  -> active
  -> degraded / suspended
  -> retired
```

模型发布必须经过以下步骤：

1. 模型包完整性、依赖和输入输出合同检查。
2. 训练数据、特征版本和预测截止时间核验。
3. 使用冻结验证集或独立测试集进行模型评价。
4. 按预测层级和 H1/H3/H6/H12 分别比较 WAPE、MAE、Bias 和覆盖率。
5. 与现行模型、季节性朴素模型及业务基线比较。
6. 人工确认模型版本、路由规则、服务资源和发布范围。
7. 发布到 staging，完成真实请求验收后再激活。
8. 每次切换形成不可变部署修订；支持一键回滚至上一有效版本。

WAPE 超过 40% 的模型不应进入正常业务路由。覆盖率必须作为独立门槛，不能通过只统计成功预测的样本来掩盖车型缺失。具体分层阈值由业务负责人确认，并在评价开始前冻结。

## 9. API 与外部发布接口

建议新增项目级路由前缀：

`/api/v1/projects/{pid}/model-hub`

| API | 方法 | 用途 |
|---|---|---|
| `/packages` | POST | 导入模型包 |
| `/models` | GET | 模型主体列表 |
| `/models/{model_id}` | GET | 模型详情 |
| `/models/{model_id}/revisions/{revision}` | GET | 读取不可变版本 |
| `/models/{model_id}/revisions/{revision}/verify` | POST | 校验文件、合同和运行时 |
| `/models/{model_id}/revisions/{revision}/evaluate` | POST | 执行冻结评价 |
| `/models/{model_id}/revisions/{revision}/approve` | POST | 人工审批 |
| `/deployments` | GET | 部署槽位列表 |
| `/deployments/{slot}` | GET/POST | 查询或修订部署 |
| `/deployments/{slot}/predict` | POST | 同步批量预测 |
| `/deployments/{slot}/predict-jobs` | POST | 提交后台推理 |
| `/predict-jobs/{job_id}` | GET | 查询推理进度 |
| `/deployments/{slot}/monitor` | POST | 真实值回填及监测 |

外部训练项目通过 SDK 或 CLI 发布：

```bash
timepilot models package --source ./brandcast_export
timepilot models publish --package ./brandcast_model.zip --project sales
timepilot models verify --model brandcast_vehicle_sales
timepilot models evaluate --model brandcast_vehicle_sales --revision 0.9.9
timepilot models deploy --model brandcast_vehicle_sales --revision 0.9.9 --slot vehicle-sales
```

外部发布流程只负责传输、登记、验证和部署，不允许外部项目绕过 TimePilot 的审批门禁直接修改线上 active revision。

对于远程模型服务，注册 HTTPS endpoint、服务身份引用、健康检查路径、请求/响应合同摘要和超时。密钥保存在 TimePilot 私有配置中，manifest 不保存明文密钥。

## 10. 与现有 TimePilot 的衔接

| 现有模块 | 新增衔接 |
|---|---|
| 项目数据管理 | 复用原始数据资产和版本 |
| DataContract / TaskView | 统一模型输入和时点约束 |
| FeatureLab | 复用已发布特征资产及特征语义 |
| Model Tasks | 保留系统内训练任务 |
| Model Hub | 管理外部模型、版本、文件和运行时 |
| Model Results | 外部预测归一化为统一结果记录 |
| Result Workbench | 统一误差分析、预测明细、血缘和报告 |
| Forecast Cycles | 复用固定周期预测调度 |
| Forecast Monitoring | 复用实际值回填、WAPE、覆盖率和偏差监测 |
| Native BI | 展示车型、品牌、预测跨度和误差分布 |
| Agent | 通过白名单工具查询模型状态、提交预测和读取结果 |

前端建议在项目“模型与实验”中增加三个工作区：

- **模型资产**：模型列表、版本、训练来源、文件完整性、运行环境和评价证据。
- **模型服务**：部署槽位、当前版本、路由规则、调用地址、健康状态、切换和回滚。
- **预测服务记录**：请求历史、预测任务、模型选择依据、推理耗时、预测结果和实际值监测。

现有模型结果工作台继续承担结果分析，不另建第二套 BI。

## 11. 安全与运行隔离

1. 模型包导入只允许普通文件和受支持格式；禁止 ZIP Slip、符号链接和路径逃逸。
2. 不加载任意 pickle、joblib、远程 Python 代码或未经审核的 `.pt`。
3. 模型运行时使用固定依赖版本，禁止导入模型时自动安装依赖。
4. PyTorch/GPU 推理与 API 主进程隔离；模型服务需要独立的资源配额和健康检查。
5. 远程推理仅允许 HTTPS 和管理员登记的服务地址；限制超时、并发、请求体大小和重试次数。
6. 模型文件、预测数据、业务凭证按项目隔离；模型发布和部署切换均需权限检查。
7. 预测结果记录模型版本、部署版本、数据版本、特征摘要、路由依据和推理时间。
8. 模型版本和部署修订不可覆盖；回滚通过创建新修订指向旧模型完成。

## 12. 分阶段实施方案

### P0：模型资产标准与导入

- 定义模型包、输入输出合同和模型版本结构。
- 从 BrandCast 导出 Ridge、LightGBM 的模型文件、预处理参数、车型路由和评价凭证。
- 实现包校验、摘要核验、版本登记及命令行导入。
- 用合成数据和真实脱敏样例完成单模型推理一致性验证。

验收：模型文件、预处理和特征顺序完整；导入前后同一批输入的预测结果满足预先冻结的数值误差要求；模型版本不可覆盖。

### P1：统一推理服务

- 实现 Ridge JSON 和 LightGBM 适配器。
- 实现 Model Runtime Manager 和 Model Serving Gateway。
- 接入 TimePilot DataContract / TaskView。
- 支持同步预测、批量预测和后台预测任务。
- 预测结果写入现有结果目录并可追溯来源。

验收：全国、品牌和车型层级输入均能按合同推理；缺字段、错单位、错误跨度和未知实体能明确拒绝；结果工作台可读取真实预测结果。

### P2：部署发布与车型路由

- 实现模型评价、审批、staging、active、回滚和停用。
- 支持按层级、车型、预测跨度路由。
- 支持模型组合、显式回退策略及路由审计。
- 接入预测周期调度、实际值回填和分层监测。
- 增加模型资产、服务和调用记录页面。

验收：切换模型后请求使用正确版本；旧请求和历史结果保持原版本；回滚可恢复上一有效版本；监测按层级和跨度展示 WAPE、覆盖率和偏差。

### P3：外部服务与深度模型

- 实现 Remote HTTP 适配器、外部发布 SDK 和 CI 发布流程。
- 增加独立 GPU 推理 Worker 或远程推理服务连接。
- 支持 ONNX 和经过审查的 PyTorch safetensors 模型。
- 接入共享车型属性表示、车型专属预测头及多模型组合。
- 开展压力、故障恢复、灰度和生产环境验收。

验收：外部训练项目可自动发布新版本；GPU 服务异常不会拖垮 API；灰度和回滚可审计；运行时和模型版本完全可复现。

## 13. 第一批实施范围

建议第一轮严格控制在以下范围：

1. 先盘点 BrandCast 当前最终实验包，确定真正通过独立评价的模型版本。
2. 将一个全国销量模型、一个品牌模型和一组车型模型导出为一个组合模型包。
3. 优先支持 Ridge JSON 和 LightGBM 原生权重。
4. 通过 TimePilot 项目数据合同读取输入，完成 H1/H3/H6/H12 预测。
5. 在现有结果工作台查看预测、误差、覆盖率和模型版本。
6. 验证模型切换、停用、回滚和实际值回填。
7. 之后再接入远程 GPU 模型和共享属性预训练模型。

首轮不将 WAPE 较差的实验模型自动发布，不将内部试运行审批视为生产审批，也不在模型包中携带原始业务销量明细。


模型推理后台任务建议新增 `model` Worker 角色，复用现有 `worker_runtime.py`、`worker_supervisor.py` 和 `worker_pool.py` 的任务租约、心跳与退出机制，并纳入统一启动器的 readiness 检查。

## v0.42.44 实施状态

已完成模型包登记、Python Adapter SDK、纯 Python/PyTorch 样例、代码与权重登记、输入输出合同校验、长驻 JSON-lines Runner、专用 `model` Worker、异步推理队列、模型实例复用、实例状态记录和任务幂等恢复。LocalDev CPU 长驻推理已通过真实测试；Worker 角色、异步任务 API 和项目隔离专项已通过定向回归。

OCI 长驻容器 Provider 已实现，但当前研发环境没有 Docker/Podman CLI 或 daemon，尚未完成真实容器构建、长驻运行、GPU 分配或多租户隔离验收。LocalDev 仍是主机子进程，不构成安全边界。当前 Model Worker 每次只串行处理一个任务，缓存实例不等于并行推理服务。

Model Hub 预测凭证仍保存在独立运行记录中；DataContract/TaskView 直接数据绑定、统一 Result Workbench 资产、外部 HTTP 服务注册、模型部署槽位、灰度和回滚仍待后续版本完成。
