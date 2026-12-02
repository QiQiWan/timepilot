# 系统文档索引

| 文档 | 阅读对象 | 主要内容 |
|---|---|---|
| [CURRENT_USER_GUIDE.md](CURRENT_USER_GUIDE.md) | 业务、算法人员 | 从项目数据到模型结果的操作流程 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 开发人员 | 模块职责、数据流、边界及扩展 |
| [DATA_CONTRACT.md](DATA_CONTRACT.md) | 数据负责人 | 标准资产、字段合同、时点及质量 |
| [FEATURE_ENGINEERING.md](FEATURE_ENGINEERING.md) | 算法、审阅人员 | 完整工程方案、算子与分析方法、验证协议 |
| [FEATURE_METHODS.json](FEATURE_METHODS.json) | 程序、自动校验 | 从可执行注册表导出的机器可读方法清单 |
| [API.md](API.md) | 开发、系统集成 | 统一接口及合同 |
| [BI_USER_GUIDE_CN.md](BI_USER_GUIDE_CN.md) | 分析人员 | BI 操作与数据使用边界 |
| [DEPLOYMENT.md](DEPLOYMENT.md) | 部署人员 | 环境、升级、离线发布 |
| [MODEL_HUB.md](MODEL_HUB.md) | 算法、平台开发人员 | 自定义代码模型包、运行时、推理 API 和运行记录 |
| [MODEL_HUB_CPU_FIRST.md](MODEL_HUB_CPU_FIRST.md) | 算法、平台开发人员 | TaskView 数据绑定、CPU 分块推理、结果工作台和当前边界 |
| [EXTERNAL_MODEL_INTEGRATION.md](EXTERNAL_MODEL_INTEGRATION.md) | 算法、平台开发人员 | 外部模型包、注册、推理服务、发布和监测路线 |
| [ACCEPTANCE.md](ACCEPTANCE.md) | 测试、负责人 | 测试结果、复现命令及发布门禁 |
| [FILE_TREE.md](FILE_TREE.md) | 维护人员 | 主要功能模块所在目录 |
| [THIRD_PARTY_COMPONENTS.md](THIRD_PARTY_COMPONENTS.md) | 发行负责人 | 依赖与许可证审核 |

上述文档只描述当前系统。功能代码的兼容性测试及迁移脚本继续保留；历史版本号仅用于程序兼容、发行标识和测试溯源。新增能力直接修改对应功能文档，更新机器清单与验收证据。不得将规划中的算法列为已通过生产验收的能力。

- [工业预测业务专项使用指南](BUSINESS_PREDICTION_CASES.md)：销量、物料价格、需求、设备多变量温度与故障分类样例、模板、操作、验收与适用条件。

- [持续预测与监测](CONTINUOUS_FORECASTS.md)：增量准备、周期调度、漂移、实际值覆盖率与重训审阅。
