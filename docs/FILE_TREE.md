# 功能目录

| 位置 | 职责 |
|---|---|
| `TIMEPILOT.bat` / `TIMEPILOT.sh` | 启动入口 |
| `pyproject.toml`, `requirements*.txt` | 包版本、运行与可选依赖 |
| `src/timepilot/` | API、项目、数据目录、模型及任务服务 |
| `src/timepilot/data_foundation/` | 语义、标准化、质量、映射、关系、TaskView、预测桥接及 Model Hub 注册/API |
| `src/timepilot/model_runtime/` | Python Adapter 子进程运行器、OCI 构建和隔离推理 Provider |
| `src/timepilot_model_sdk/` | 自定义模型 load/predict/health/close 数据合同 |
| `src/timepilot/static/model-hub-ui.*` | 项目模型与实验页的自定义模型代码、权重、构建及推理界面 |
| `src/timepilot/enterprise_contract/` | SCDC 模板、审阅、校验、时点、兼容性 |
| `src/timepilot/distribution_profile.py` | 统一统计画像、分位数、分布与尾部集中度 |
| `src/timepilot/statistical_analysis.py` | 统计检验注册表、计算与适用性 |
| `src/timepilot/temporal_statistics.py` | 时序统计方法注册、ACF/PACF、平稳性及频谱/STL |
| `src/timepilot/data_foundation/temporal_analysis.py` | 已审核实体、时点、周期及签名诊断服务 |
| `src/timepilot/spectral_features.py` | Welch 频域诊断与规则网格因果频域特征 |
| `src/timepilot/data_foundation/sequence_planning.py` | 预起点校准、候选计划签名及实际开发比较 |
| `src/timepilot/model_adapters/` | 序列及表格数值适配、模型能力、冻结 Ridge 状态、本地基础模型验收 |
| `scripts/accept_foundation_model.py` | 固定本地 safetensors 的实际权重与合成回测验收 |
| `src/timepilot/data_foundation/sequence_forecast.py` | 多跨度序列开发回测、未来推理及时点证据 |
| `src/timepilot/static/sequence-forecast-ui.js` | 序列预测页面、语义和未来数据选择 |
| `src/timepilot/data_foundation/feature_studies.py` | 签名自动实验、开发集选择、冻结留出评价及后台任务 |
| `src/timepilot/feature_selection.py` | 训练折质量与统计关联筛选、冗余检查 |
| `src/timepilot/statistical_features.py` | 历史统计特征和统一总体矩 |
| `src/timepilot/data_foundation/statistics.py` | 项目级语义、签名来源和批次统计服务 |
| `src/timepilot/feature_*.py` | FeatureLab 算子、表达式、DAG、候选、验证及报告 |
| `src/timepilot/static/` | Web 界面和工作台 |
| `frontend/native-bi/` | Perspective 工作区及前端回归 |
| `contracts/` | API 与数据合同 Schema |
| `scripts/` | 发布、修复、规模数据、运行和验收工具 |
| `tests/` | 自动化回归及功能验收 |
| `examples/`, `benchmarks/`, `configs/`, `skills/` | 示例、评测、配置与工作流 |
| `docs/` | 当前功能文档、方法清单和发行签名 |

历史版本命名的测试、迁移与兼容脚本继续保留，避免破坏自动回归和外部调用。新的功能模块、主文档及对外源码包采用稳定名称。

- `src/timepilot/data_foundation/model_assets.py`：冻结 Ridge、结果登记、统一结果行适配及导出；`tests/test_model_assets.py` 为相应专项测试。

- `src/timepilot/data_foundation/sequence_jobs.py`：后台序列任务与一次最终留出。`sequence_execution.py`：数值子进程资源监督。`tests/test_sequence_jobs.py`：真实计算、取消、恢复、权限和页面组件回归。


- `src/timepilot/data_foundation/result_workbench.py`：结果目录、签名切片、分组诊断、报告/CSV、原生快照及来源。
- `src/timepilot/static/result-workbench-ui.js`：项目结果工作台。
- `contracts/data_foundation/result_selection.schema.json`：选择与预期签名合同。
- `tests/test_result_workbench.py`：实际预测、导出、浏览器与原生依赖专项。

- `scripts/accept_prediction_native.py`：独立临时项目、真实 HTTP 导入至预测结果、2万行原生物理、Arrow/Parquet/DuckDB 和完整浏览器30次切换验收。
- `scripts/target_runtime_preflight.py`：实际依赖操作、npm锁、JS/WASM清单与本机浏览器门禁；`scripts/qa_release.py --physical` 纳入完整预测原生门禁。

## 模型状态与内部试运行

| 文件 | 职责 |
|---|---|
| `model_adapters/frozen_tabular.py` | 真实拟合数值状态、输入校验及无拟合计算 |
| `data_foundation/frozen_study.py` | 已完成最终实验的状态核验、预计算 X 预览 |
| `data_foundation/deployments.py` | 内部冻结验证、批准、版本、批次、实际值记录 |
| `scripts/accept_model_deployment.py` | 真实 HTTP 应用重启与试运行验收 |
| `tests/test_frozen_deployment.py` | 数值对照、版本并发、来源及页面专项 |

| 模块 | 功能 |
|---|---|
| `data_foundation/raw_frozen.py` | 无标签业务数据编译、冻结模型及预测证据 |
| `data_foundation/external_evaluation.py` | 企业标签独立保管、一次性评价及第三人证据审阅 |
| `data_foundation/auto_study.py` | 确定性统计建议及拟合次数预算规划 |
| `tests/test_external_frozen_evaluation.py` | 真实模型、跨资产、权限、外部评价及Schema反例 |

- `scripts/accept_industrial_scale.py`：分级合成数据与独立阶段资源实测凭证。
- `scripts/accept_business_cases.py`：合成业务生成及真实应用 HTTP 回测和无标签预测验收。
- `tests/test_standard_inference_scale.py`：规模预检、逐行验证、SCDC 专用推理发布及实际模型冻结预测专项。
- `contracts/data_foundation/standardization_plan.schema.json` / `standardization_publish.schema.json`：标准化及专用推理请求合同。


新增：`src/timepilot/data_foundation/audit_index.py`（磁盘键索引），`src/timepilot/data_foundation/partitioned_views.py`（分区特征导出），`tests/test_release_v04220.py`（新增能力专项）。

分区后台与建模衔接：`data_foundation/partition_jobs.py`（持久化任务、取消与重放）、`partition_source_index.py`（全源历史及多源候选磁盘索引）、`partitioned_views.py`（资产目录、操作历史与规范模型输入）、`scripts/accept_partition_relations.py`（独立多源oracle）、`tests/test_release_v04222.py`（本轮专项）。

大规模建模与恢复：`data_foundation/partition_training.py`（分区Ridge求解、时间隔离和持久化开发/最终任务），`partition_auto_training.py`（训练集统计、特征筛选、Ridge/SGD/限深树比较及冻结数值评价），`relation_audit.py`（磁盘结构审核），`tests/test_release_v04223.py`（大规模回归、检查点真实进程重启及审核），`scripts/accept_partition_training.py`（百万行Ridge链路及独立整批数值oracle），`tests/test_release_v04224.py`（自动训练、隔离、冻结评价、LLM建议白名单与旧请求兼容），`scripts/accept_partition_auto_training.py`（百万行非线性合成数据自动建模及独立批量复核）。

- `data_foundation/partition_model_results.py`（冻结模型、逐样本结果、查询、血缘、报告）、`prepared_partition_inference.py`（已准备无标签特征离线预测）、`scripts/predict_partition_model.py`（命令入口）、`tests/test_release_v04225.py`（结果合同和推理回归）。

- `data_foundation/partition_statistics.py`：训练样本探索性检验、Holm、互信息和置换贡献。
- `data_foundation/partition_validation.py`：独立时间折、候选加权选择和留出实体诊断。
- `scripts/accept_partition_validation.py`：合成非线性面板、逐折独立数值复核及最终预测复核。
- `tests/test_release_v04226.py`：高级统计、训练隔离、成员预检、滚动及实体评价、HTTP最终确认。

- `scripts/accept_partition_validation_browser.py`：使用已安装浏览器和真实HTTP路由验收高级配置、成员预检、滚动证据及最终确认；目标机执行。

- `src/timepilot/data_foundation/forecast_workbench.py`：模型使用修订、业务键实际值预检及全范围时桶统计/Arrow；`tests/test_release_v04228.py` 为HTTP专项。
- `scripts/accept_forecast_workbench.py`：10万/百万行预测、5000实际值及独立CSV聚合复核；`scripts/accept_forecast_workbench_browser.py` 为真实HTTP浏览器验收入口。

## 持续预测新增模块

- `src/timepilot/data_foundation/forecast_cycles.py`：持久化周期调度、版本登记、执行绑定与重放。
- `src/timepilot/data_foundation/forecast_monitoring.py`：训练漂移参照、相邻窗及跨周期误差评价。
- `scripts/prepare_incremental_csv.py`：本地追加快照准备；`scripts/accept_incremental_updates.py`：规模复核。
- `tests/test_release_v04230.py`：增量、漂移、周期 HTTP 及合同回归。

## 业务接入与模型维护

- `scripts/prepare_source_snapshot.py`：管理员本地CSV目录、HTTP游标及SQLite增量采集。
- `scripts/accept_source_capture.py`：可复现只读采集规模与逐行核验。
- `src/timepilot/data_foundation/source_capture.py`：接入凭证与周期登记物理来源绑定。
- `src/timepilot/data_foundation/forecast_comparison.py`：两个冻结预测资产的同成员配对比较。
- `src/timepilot/data_foundation/classification_operating_point.py`：开发折可选校准、成本阈值及冻结评价。
- `tests/test_release_v04232.py`：接入、漂移参照、配对比较、分类校准与凭证专项。

## Model Hub

- `src/timepilot/data_foundation/model_hub.py`：模型包注册、不可变版本、代码/权重摘要、构建记录、推理及运行凭证。
- `src/timepilot/model_runtime/providers.py`：本地可信代码子进程和 OCI 容器运行时；默认不执行模型代码。
- `src/timepilot/model_runtime/runner.py`：独立 Python Adapter 加载、健康检查、推理、输出序列化和释放。
- `src/timepilot_model_sdk/__init__.py`：ModelContext、ModelBatch、PredictionContext 和 PredictionOutput。
- `examples/model_package/`、`examples/model_package_torch/`：纯 Python 与 PyTorch MLP 样例。
- `tests/test_model_hub_runtime_v04243.py`：模型运行时、PyTorch CPU、API 和凭证专项。

- `src/timepilot/data_foundation/model_bindings.py`：TaskView/DataContract 血缘固定、模型字段映射、CPU 分块推理和预测结果适配。
- `src/timepilot/static/model-hub-ui.js`：Model Hub 模型资产、数据绑定、批量推理和运行批次界面。
