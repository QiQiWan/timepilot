# Model Hub CPU-first 数据绑定与批量推理

## 1. 当前能力范围

v0.42.46 在 v0.42.45 的数据绑定基础上，增加持久化分块派发、批次级恢复和 CPU 基准测试。已登记模型版本仍与 Data Foundation 的冻结 TaskView 绑定。TaskView 由 DatasetBundle 编译产生，平台在绑定时复核 TaskView 数据文件、行数、字段清单、DatasetBundle 身份、编译器版本、血缘摘要、标准化转换凭证、映射集及可用性审查合同。绑定保存这些合同的 SHA256，模型输入合同和字段映射也分别固定摘要。

当前数据源入口为 TaskView。原始文件、未标准化资产或任意路径不能直接作为模型输入；需要先在 Data Foundation 中完成数据登记、语义确认、必要的标准化和 TaskView 编译。后续可扩展为直接选择已审核资产版本，但当前版本不绕过 TaskView。

当前绑定适配器面向数值预测模型：模型输入合同需定义 `features` 对象，其各字段为按样本排列的数组。字段值支持标量 number、integer、string、boolean，以及 JSON 编码的 array/object 单元格。序列模型可将每个样本的历史窗口作为 JSON 数组单元格映射到特征字段。图结构、多模态及多输入张量组合尚未纳入此适配器。

## 2. 数据绑定流程

1. 选择已物化 TaskView。
2. 选择已登记并完成运行时构建的模型版本。
3. 可先使用“自动匹配字段”生成字段映射建议。系统只按规范化字段名精确匹配，不进行语义猜测；未匹配字段由用户确认后填写到 `feature_map`。
4. 指定样本 ID、实体 ID、决策时点、目标时点、实际值、源行号、预测跨度和单位映射。
5. 执行预览，检查生成的 `ModelBatch` 输入和样本元数据。
6. 提交批量推理。平台按模型 Manifest 的 `inference.max_batch_size` 分块，并通过 Model Worker 队列执行。
7. 所有分块成功后生成一个 binding run 凭证，可在 Result Workbench 中按 `model_hub_batch` 打开。

示例映射：

```json
{
  "feature_map": {
    "sales_history": "sales_history_json",
    "vehicle_age": "vehicle_age_months"
  },
  "sample_id_column": "sample_id",
  "entity_column": "vehicle_model_id",
  "decision_time_column": "decision_at",
  "target_time_column": "target_at",
  "actual_column": "target_sales",
  "source_row_column": "source_row",
  "horizon": 12,
  "unit": "vehicles"
}
```

字段名必须与 TaskView 的实际列名及模型输入合同一致。`sales_history_json` 需要是 JSON 数组文本，模型输入 schema 中对应字段的 `items` 应声明为 array。若模型只接收逐月滞后列，可分别映射多个数值列。

## 3. 标签隔离与防泄漏

`target_column` 和 `actual_column` 不允许映射为模型特征。历史销量应使用 TaskView 已明确构造的滞后特征列，例如 `sales_lag_1`、`sales_lag_12` 或历史窗口数组。

实际值、源行号及样本血缘只保存在平台生成的 `_timepilot` 运行凭证中，不进入 `input`、`ModelBatch.features` 或 `PredictionContext`。Model Hub 调用推理 Runner 时只传递 `input`、`parameters`、`device` 和 request ID，不把平台血缘凭证传给用户模型代码。实际值仅供预测结果评价使用。

## 4. CPU-first 执行策略

本版本的数据绑定推理固定使用 `device=cpu`。模型 Manifest 的 `resources.cpu` 决定数值库线程预算，平台为 OMP、MKL、OpenBLAS、NumExpr、Numba 和 TensorFlow 设置线程环境变量；PyTorch 模型在 Runner 加载用户模型前设置 intra-op 线程数和 inter-op 单线程。模型服务保持长驻，批量任务复用已加载实例。

OCI 运行时使用容器 CPU quota、内存限制、进程数限制和网络隔离。local-dev 仅供明确授权的可信代码开发测试，线程环境变量可以限制数值库线程，但 local-dev 不提供操作系统级 CPU/内存强隔离。生产自定义代码应使用 OCI。当前构建环境未包含 Docker/Podman 的真实运行验收，因此 OCI CPU quota 与容器故障恢复仍需在目标主机验收。

GPU 和 Kubernetes 本版本不作为交付范围。旧运行时中保留的 GPU 参数不代表 GPU 调度已通过验收；数据绑定入口始终提交 CPU 请求。

## 5. 分块、队列与限制

- TaskView 单次绑定最多 50,000 行。
- 每个分块不超过模型 Manifest 的 `max_batch_size`。
- 单个绑定批次最多 50 个分块。
- 项目级 Model Hub 活跃推理任务总量上限为 50，提交前检查剩余队列容量。
- 单个推理请求输入凭证最大 8 MiB，输出最大 32 MiB。
- 当分块超过限制时，平台拒绝提交并给出缩小 `max_rows` 或降低模型批量配置的提示。
- 批量任务可取消尚未开始的子任务；已经运行的推理块不会被强制杀进程。若部分块已完成、其余块取消，批次状态为 `partially_cancelled`，不能进入完整 Result Workbench。
- 当前模型 Worker 按任务租约顺序执行，不提供同一实例多请求并发或自动动态批处理。

## 6. API

以下路径相对于 `/api/v1/projects/{pid}/data-foundation`：

| 方法与路径 | 用途 |
|---|---|
| GET `/model-hub/data-sources` | 列出可绑定的 TaskView 及不可用原因 |
| GET `/model-hub/binding-template?model_id=...&version=...&source_view_id=...` | 根据模型合同和 TaskView 列名生成精确字段匹配建议 |
| GET `/model-hub/bindings` | 查询模型数据绑定 |
| POST `/model-hub/bindings` | 创建绑定，使用 `model_data_binding.schema.json` |
| GET `/model-hub/bindings/{binding_id}` | 读取并重新验证绑定 |
| POST `/model-hub/bindings/{binding_id}/preview?offset=0&limit=10` | 预览 ModelBatch，limit 最大 20 |
| POST `/model-hub/bindings/{binding_id}/jobs` | 提交批量 CPU 推理，body 可包含 `parameters`、`max_rows` |
| GET `/model-hub/binding-runs` | 查询批量推理批次 |
| GET `/model-hub/binding-runs/{binding_run_id}` | 查看批次和子任务状态 |
| POST `/model-hub/binding-runs/{binding_run_id}/cancel` | 取消尚未开始的子任务 |

## 7. 结果工作台

只有全部分块成功且每个输出均符合数值预测合同的批次可以进入 Result Workbench。适配器要求每个子模型输出 `predictions` 数组，长度与输入样本数一致，且所有值均为有限数值。平台核对推理任务请求与预测回执一致、输出 SHA256、所有分块的 offset、chunk index、chunk count、行数、样本 ID 唯一性及源快照摘要，防止缺块、重叠、回执篡改或结果错配。

Result Workbench 的 `model_hub_batch` 结果类型复用现有 `model-results-v1` 结果字段、误差统计、切片、报告、CSV 和样本血缘接口。实际值缺失时保留预测记录，但不计算需要标签的误差指标。

## 8. 当前边界

当前只支持 TaskView 到一维批次特征数组的通用映射和数值预测结果适配。尚未支持直接读取原始 DataContract 多表 Join、自动特征工程、分类概率结果适配、图张量/多模态输入、分布式推理、GPU 资源调度、模型自动扩缩容和 K8s。模型自定义代码仍必须在隔离运行时执行；本地开发运行时不作为生产安全边界。


## 8. v0.42.46 数据完整性与分块调度

绑定读取 TaskView 时会重新计算 `data.csv` 的 SHA256，并与 TaskView 登记摘要比较；提交任务时再次核对文件摘要，完成分块暂存后再复核一次，降低数据在读取过程中被替换的风险。

批量推理的分块输入以 JSON 文件持久化在 `TIMEPILOT_HOME/model_hub/binding_runs/`，数据库保存相对路径、SHA256、行偏移、行数、分块状态和子任务 ID。每个 binding run 最多同时派发 8 个 queued/running 子任务；Model Worker 每次轮询会补充派发待处理分块。项目推理队列达到 50 个活跃任务时，分块保持 pending，不记为失败，待后续 Worker 轮询释放容量后自动继续。当前单个绑定最多 50,000 行、500 个分块、512 MiB 暂存输入；每个推理请求仍受 8 MiB 输入上限约束。

批次状态包括 queued、running、succeeded、failed、cancelled 和 partially_cancelled。失败或取消的分块可通过 `POST /model-hub/binding-runs/{binding_run_id}/retry` 重新提交；每个分块最多派发 3 次。已成功分块保留原有结果，不会重复推理。运行中的子任务不支持强制终止。

Model Worker 重启后会扫描 queued/running binding run，按持久化分块状态继续派发；运行中的子任务由原有任务租约恢复机制处理。v0.42.45 已完成或仍在执行的旧 binding run 没有分块暂存表，平台继续依据其 `child_jobs_json` 读取旧任务状态和已完成结果；新的批次级分块重试只适用于 v0.42.46 创建的持久化分块运行。

## 9. CPU 性能基准

新增 `scripts/benchmark_model_cpu.py`，通过正式 Model Hub 构建、提交和 Worker 推理路径测量 CPU 模型。`--model-id` 使用模型导入接口返回的内部 ID，不是展示名称。示例：

```bash
python scripts/benchmark_model_cpu.py \
  --home ./runtime --project-id demo \
  --model-id YOUR_MODEL_ID --version 1.0.0 \
  --input examples/model_package_torch/benchmark-request.json --warmup 2 --iterations 10 \
  --output reports/vehicle-sales-cpu-benchmark.json
```

报告记录模型包摘要、运行时、CPU 逻辑核数、构建耗时、冷启动端到端耗时、预热次数、推理往返延迟 P50/P95/P99、端到端延迟、推理吞吐量和可读取时的本地运行进程 RSS/CPU 时间。`inference_latency_ms` 是长驻 Runtime 的请求往返耗时；`end_to_end_wall_ms` 包含任务队列与 Worker 执行开销。不同机器、Python/BLAS 版本和运行时 Provider 的结果应分别比较。

当前版本只接受 `device=cpu`。Manifest 中 GPU 资源字段为兼容后续版本而保留，但 CPU-first 推理接口拒绝 CUDA 请求；LocalDev 也不会分配 GPU。

## 10. 真实业务模型验收边界

本轮以确定性合成 TaskView 和自定义回归模型验证 65 个分块的动态派发、Worker 重启恢复、失败分块重试、预测结果汇总和源文件篡改拦截。该测试验证平台通用能力，不代表 BrandCast 的真实模型精度或推理速度。接入 BrandCast 仍需完整模型包、真实输入合同、车型路由、预处理状态及独立回测数据。
