# Model Hub：外部模型资产、代码和推理服务

## v0.42.44 已实现范围

v0.42.44 在不可变模型包注册和 v0.42.43 单次推理基础上，增加长驻模型运行实例、专用 `model` Worker、异步推理任务队列、实例复用、运行状态记录、空闲回收及任务恢复。同步 `/predict` 接口保留用于小规模交互测试；批量及耗时推理建议提交后台任务。

已实现能力：

- ZIP 模型包及网页自定义 Python 代码/权重登记；
- Python Adapter `load / predict / health / close` 生命周期；
- LocalDev 与 OCI 两种运行 Provider 的长驻 JSON-lines Runner；
- 模型实例按项目、模型、版本、Provider、设备和镜像摘要隔离缓存；
- 同一实例跨多个推理任务复用，模型权重在实例生命周期内只加载一次；
- 默认最多缓存 8 个实例，默认空闲 1800 秒回收，可通过 `TIMEPILOT_MODEL_MAX_INSTANCES` 和 `TIMEPILOT_MODEL_IDLE_SECONDS` 调整；
- 新增 `model` Worker，嵌入式模式和 `--external-workers` 模式均纳入统一启动、心跳和退出管理；
- 异步任务提交、查询、取消排队任务、失败任务重试和有界自动恢复；
- 运行实例 PID/容器名、状态、请求数、错误数、延迟和 Worker 标识记录；
- 运行时退出或 Worker 重启后清理可识别的孤儿进程/容器；
- 成功预测凭证幂等恢复，避免 Worker 在预测提交后、任务状态提交前崩溃造成重复执行；
- 输入输出 JSON Schema 校验、预测输入/输出 SHA256 和项目权限隔离。

运行边界：

- `local-dev` 必须设置 `TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=1`，只适用于开发者本人信任的代码；它是主机子进程，不是安全沙箱，不提供 CPU/内存硬隔离。
- `oci` 使用 Docker/Podman CLI，运行时网络关闭、只读根文件系统、非 root、能力集清空、进程/内存/CPU 限制。长驻 OCI Runner 已实现，但当前构建环境没有 Docker/Podman，未完成真实容器与 GPU 验收。
- Model Worker 每个 Worker 进程串行领取一个推理任务；运行时实例可缓存多个模型，但当前没有同一实例的并发推理、跨主机调度、GPU 显存配额或自动扩缩容。
- SQLite 队列和 Worker 租约为单主机协调，不是多节点分布式调度。
- 取消仅支持 queued 状态；运行中任务不提供强制取消承诺。
- 当前预测凭证保存在 Model Hub 运行记录中，尚未转换成 Result Workbench 的统一结果资产；DataContract/TaskView 数据集直接绑定、部署槽位、灰度发布、回滚和远程 HTTP 模型注册仍待后续版本。
- 当前执行实现为 Python Adapter；Manifest 中声明其他框架类型不代表这些适配器已可运行。

## 模型包结构

```text
model_package/
├── manifest.yaml
├── contracts/
│   ├── input.schema.json
│   └── output.schema.json
├── src/
│   └── model.py
├── artifacts/
│   └── weights.safetensors
└── requirements.lock
```

`manifest.yaml` 声明模型名称、版本、任务类型、实现入口、运行框架、合同路径、资源限制和推理超时。模型版本一经登记不可覆盖；代码、权重、合同或依赖发生变化必须创建新版本。

## Python Adapter 接口

TimePilot 提供 `timepilot_model_sdk`：

```python
from timepilot_model_sdk import ModelContext, ModelBatch, PredictionContext, PredictionOutput

class Predictor:
    def load(self, context: ModelContext):
        ...

    def predict(self, batch: ModelBatch, context: PredictionContext) -> PredictionOutput | dict:
        ...

    def health(self) -> dict:
        ...

    def close(self):
        ...
```

- `ModelContext.artifact_dir` 指向模型包的 `artifacts/` 目录；建议通过 `context.artifact("weights.pt")` 获取权重路径。
- `ModelBatch.features` 是字段到数据数组的映射；`index` 保留样本顺序和业务键；`schema`、`metadata` 保存输入合同及决策时点等上下文。
- `PredictionContext.parameters` 保存本次推理参数；`device` 为 `cpu` 或 `cuda`。
- 返回值必须能转换为 JSON，且符合 `output.schema.json`。
- Adapter 的单次 `predict` 仍为同步调用；平台层通过 Model Worker 提供异步任务提交。运行中取消、流式输出和逐批进度尚未实现。

## 运行时选择

### 默认关闭

```dotenv
TIMEPILOT_MODEL_RUNTIME=disabled
TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=0
```

默认情况下，平台只登记和检查模型包，不执行用户代码。

### 本地开发运行时

仅用于开发者本人信任的模型代码：

```dotenv
TIMEPILOT_MODEL_RUNTIME=local-dev
TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=1
```

同步测试使用一次性 Python 子进程；异步任务由 Model Worker 启动长驻 Python Runner，同一模型版本/设备的后续任务复用已加载模型。它仍与 TimePilot 主机共享操作系统用户、文件系统权限和网络能力；不强制实施 CPU/内存隔离，也不会安装 `requirements.lock` 中的依赖，要求依赖已存在于受信任主机环境。**不可用于不可信用户代码、多租户或生产部署。**

### OCI 运行时

生产环境配置：

```dotenv
TIMEPILOT_MODEL_RUNTIME=oci
TIMEPILOT_OCI_COMMAND=docker
TIMEPILOT_MODEL_BASE_IMAGE=python:3.12-slim@sha256:<approved-digest>
TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=0
```

需要预先安装并配置 Docker 或 Podman。OCI 构建使用平台生成的 Dockerfile，不执行用户提供的 Dockerfile；运行阶段默认 `--network none`、只读根文件系统、非 root、`cap-drop=ALL`、`no-new-privileges`、PID/CPU/内存限制和受控临时目录。GPU 推理通过 `gpu_count` 和 Docker `--gpus` 数量请求；管理员可用 `TIMEPILOT_MODEL_GPU_DEVICE_IDS` 固定设备 ID。异步任务由 Model Worker 通过长驻容器会话复用模型权重。该配置是单机设备选择，尚未完成跨模型 GPU 显存配额、并发调度和集群调度，不适合多租户 GPU 资源隔离。容器基础镜像必须包含匹配的 CUDA、驱动用户态组件及框架版本。

OCI Provider 的命令实现已加入源码，但当前开发执行环境没有 Docker/Podman daemon，因此本轮没有声称已完成真实容器构建或生产安全验收。正式上线前必须在目标 Linux 主机完成容器逃逸面、GPU 设备隔离、只读挂载、网络策略和资源限制验收。多租户不可信代码建议采用 VM/沙箱级隔离，不应仅依赖共享内核容器。

### 长驻实例与任务队列配置

```dotenv
TIMEPILOT_MODEL_MAX_INSTANCES=8
TIMEPILOT_MODEL_IDLE_SECONDS=1800
TIMEPILOT_MODEL_STARTUP_TIMEOUT=180
TIMEPILOT_MODEL_HEALTH_INTERVAL=60
```

`TIMEPILOT_MODEL_MAX_INSTANCES` 范围为 1–128，默认8；`TIMEPILOT_MODEL_IDLE_SECONDS` 范围为60–86400，默认1800秒；`TIMEPILOT_MODEL_STARTUP_TIMEOUT` 控制模型实例加载就绪等待，默认180秒；`TIMEPILOT_MODEL_HEALTH_INTERVAL` 控制长驻实例健康检查间隔，默认60秒。Model Worker 当前单进程串行消费任务，实例缓存用于避免重复加载，不代表同实例并发或多GPU调度。可在 `GET /runtime-instances` 查看实例状态、请求数、预热数、延迟和最近错误。

Manifest 的 `spec.inference.warmup_input` 是可选输入合同样例。配置后，长驻实例启动成功时执行一次预热推理，结果仅用于初始化/编译/显存预分配，不登记为业务预测运行；预热输出必须符合输出合同。未配置时只加载模型并执行 health 检查。

## 依赖和供应链

`requirements.lock` 中每个直接/传递依赖必须固定精确版本并带 SHA256 哈希。OCI 构建使用 `pip install --require-hashes`。不接受 editable 安装、直接 URL、未锁版本或无哈希依赖。建议使用受控 wheelhouse 或内部包镜像；生产基础镜像必须使用经过审批的不可变 digest，并保留 SBOM 和镜像摘要。

PyTorch 示例 `examples/model_package_torch/` 提供真实 `state_dict` 权重，使用 `torch.load(..., weights_only=True)`。OCI 部署时需将 `TIMEPILOT_MODEL_BASE_IMAGE` 指向已审批且包含兼容 PyTorch 的基础镜像。当前执行环境已用本机 PyTorch CPU 完成该示例的实际推理。

## API

前缀：`/api/v1/projects/{pid}/data-foundation/model-hub/`

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/models` | 列出项目模型 |
| POST | `/packages` | 上传 ZIP 模型包 |
| POST | `/custom-packages` | 表单提交代码、合同、可选权重及依赖 |
| GET | `/models/{model_id}/versions` | 列出模型版本 |
| GET | `/models/{model_id}/versions/{version}` | 读取版本及完整性 |
| POST | `/models/{model_id}/versions/{version}/build` | 构建/登记运行环境 |
| POST | `/models/{model_id}/versions/{version}/predict` | 执行同步推理 |
| GET | `/runs` | 列出当前用户推理记录 |
| GET | `/runs/{run_id}` | 读取推理凭证及结果 |

推理请求示例：

```json
{
  "request_id": "sales-forecast-001",
  "input": {
    "features": {"x": [1, 2, 3]},
    "index": ["A", "B", "C"],
    "metadata": {"decision_time": "2026-12-01"}
  },
  "parameters": {},
  "device": "cpu"
}
```

推理前校验输入合同；执行后校验输出合同。每次执行保存 request/output SHA256、模型版本、运行时 Provider、耗时、状态及错误。输入最大 8 MiB，输出最大 32 MiB，单次批量大小受 Manifest 的 `max_batch_size` 限制，超时范围 1–3600 秒。ZIP 模型包当前上限 512 MiB，尚未提供大文件分片/断点续传。

## 项目工作台

项目“模型与实验”页面增加 Model Hub 区域：

- 编辑或上传 Python 源码；
- 上传可选权重文件；
- 填写输入/输出 JSON Schema；
- 提交依赖锁文件；
- 登记模型包；
- 构建运行环境；
- 使用 JSON 样例执行推理；
- 查看最近推理记录。

当前预测结果保存在 Model Hub 的预测运行凭证中，尚未自动转成现有 Result Workbench 的通用结果资产，也尚未完成基于项目 DataContract 的数据集绑定、长驻模型实例、模型预热/复用、批量异步推理、部署槽位、灰度发布和回滚。这些能力分别进入后续版本，不在本版本范围内。

## 测试样例

- `examples/model_package/`：纯 Python 可执行回归模型。
- `examples/model_package_torch/`：PyTorch MLP + `state_dict` 权重。
- `tests/test_model_hub_v04242.py`：模型包注册、版本不可变、项目隔离和文件完整性。
- `tests/test_model_hub_runtime_v04243.py`：本地子进程执行、PyTorch CPU 推理、输入合同、API 和预测凭证。

本地可信样例测试命令：

```bash
TIMEPILOT_MODEL_RUNTIME=local-dev TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=1 \
  python -m pytest tests/test_model_hub_v04242.py tests/test_model_hub_runtime_v04243.py -q
```

生产部署不要启用 `local-dev`。

## 后续版本

1. v0.42.44：长驻模型 Runtime Supervisor、模型预热与实例复用、独立 Model Worker、异步批量推理和服务健康监测。
2. v0.42.45：TaskView/DataContract 数据绑定、CPU 分块推理及 Result Workbench 结果接入。
3. v0.42.46：TaskView 实际文件摘要复核、持久化分块派发、批次恢复/重试和 CPU 性能基准。
4. 后续版本：外部 HTTP/gRPC 服务注册、KServe V2 兼容、Python SDK/CLI 自动发布；GPU 与 Kubernetes 另行评估。
