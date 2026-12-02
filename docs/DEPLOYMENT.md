# 部署、升级与运行

目标环境 Python 3.12.12、Node 24；Python 使用已有环境。源码启动不自行创建 conda/venv，也不在正常启动时安装 Python 或 npm 包。安装依赖和构建原生 BI 是显式操作；目标机有本地 Chrome/Chromium 时复用，不额外下载浏览器。

```bash
python scripts/verify_installation.py --source-only --strict-extra
python scripts/target_runtime_preflight.py
./TIMEPILOT.sh start
```

时序分析新增直接依赖 `statsmodels>=0.14.4,<0.15`；已有环境升级时需显式按当前 `requirements.txt` 更新依赖，正常启动不会代为安装。缺少该依赖时，时序诊断页面提示不可用，不能以旧结果替代。

Windows 使用 `TIMEPILOT.bat start`。默认本地服务；配置参见 `.env.example`。源码包不包含原生 BI JS/WASM 和离线 Python wheelhouse；完整离线发行需在相应 OS/CPU 及目标解释器验证依赖、锁文件、native bundle 和完整离线归档。`scripts/package_timepilot.py --help` 列出三种打包模式。

## 升级

先备份项目数据库、数据目录及用户配置，建议将统一源码包解压至干净目录，再按原配置使用既有数据。避免覆盖安装导致旧版文档或源码混入。若必须原位修复，使用新包中的 `scripts/repair_installation.py --help`，先 dry-run；保留用户文件、`.env` 和运行数据。删除过时的发布文档只针对可核实的原发行文件，个人编辑内容应保留。完成后重新执行源码严格检查。不要通过删除项目数据库解决依赖或版本问题。

历史测试和兼容性脚本的内部名称暂保留，以免破坏既有自动化。源码发布文件默认使用稳定名称，内部归档根目录仍兼容现有版本校验和修复工具。

## 可选基础模型的本地实际权重验收

在单独的目标算力环境中，安装已审核的精确 `chronos-forecasting` 或 `tirex-2` 及其 PyTorch 依赖；主服务不自动安装。准备来自可信上游固定提交的本地目录，至少包含 `config.json` 和 `model.safetensors`，允许的元数据为 README、LICENSE/NOTICE、.gitattributes、generation_config.json。要求普通文件，不能含 Python 源码、pickle、ckpt、符号链接、子目录或未审核文件。将预先可信核对的所有文件 SHA256 保存为 JSON `{ "config.json": "...", "model.safetensors": "..." }`，若有其他允许文件也逐一记录。不要将从同一未知来源计算的哈希误当成上游真实性证据；保存原始固定提交和审阅记录。

```bash
python scripts/accept_foundation_model.py --model chronos2 --checkpoint /path/to/reviewed/chronos2 --revision <40位提交> --hashes /path/to/reviewed_hashes.json --package-version <已审核精确版本> --device cuda --license-approved --out foundation_acceptance.json
# TiRex-2 用 --model tirex2、对应目录、提交、哈希及包版本。CPU 可用 --device cpu。
```

脚本不下载权重、不加载任意远程模型代码，只调用明确的本地推理适配器；实际计算两个合成实体、两个起点、三个跨度的分位预测，提供真实 MAE、季节基线 MAE、经验区间覆盖率、耗时及 CUDA 峰值已分配显存（CPU为空）。量化/多目标/协变量及正式项目输入尚待接入；此验收即使通过也不自动开放生产预测。脚本退出码0=实测通过、2=缺失依赖/本地文件、1=配置或执行失败。

## 原生预测结果及完整浏览器验收

在具备合法软件包源的目标机上激活已有 Python 3.12.12 环境，确认 Node 24 与既有 Chrome/Chromium 已安装。当前源码候选包不含 npm 锁、JS/WASM；首次构建使用现有显式锁引导，干净目录生成真实锁并实际运行 `npm ci` 验证，不允许伪造锁或覆盖已纳入发行清单的锁。Windows 使用对应 `TIMEPILOT.bat bi-setup --bootstrap-lock`。先验证解压源码，构建后新增锁和 native bundle 属于本机构建内容；正式发行须重新签入审核后的锁及构建产物，不将未经核验的本地增量文件视作原始发行内容。

```bash
python scripts/verify_installation.py --source-only --strict-extra
python -m pip install -r requirements.txt
bash TIMEPILOT.sh bi-setup --bootstrap-lock
python scripts/target_runtime_preflight.py --out runtime_preflight.json
python scripts/accept_prediction_native.py --out native_acceptance.json
```

验收使用隔离临时数据目录和真实 HTTP 服务，不改变现有项目。输出状态0为全部通过、2为阻断、1为失败；应保留 JSON。脚本独立记录 115行项目全流程、2万行物理、预测快照及真实浏览器30次切换。若企业策略禁止本地 HTTP 导航，请由环境管理员在合规目标机提供允许的测试环境，不能绕开策略；局部组件通过不关闭完整浏览器门禁。

## 模型内部试运行验收

在已配置环境和已授权的本机临时目录执行：

```bash
python scripts/accept_model_deployment.py --out deployment_acceptance.json
```

脚本通过真实 Uvicorn HTTP 创建临时项目、导入合成数据、拟合两份序列岭回归，执行冻结验证与内部批准、切换、实际进程关闭和重新启动、批量预测及迟到真实值回填，再回滚、停用。输出独立 JSON，不修改已有业务项目。验收不替代原生 BI、外部独立测试、目标运行时及生产审批门禁。

## 独立评价安全边界

外部评价要求启用真实企业身份，分别配置模型所有者（编辑权限）、标签保管者及证据审批者（独立管理员身份）。安全目录新增私有 SQLite；限制主机文件权限、系统管理员访问和备份范围。库未加密，不能对主机管理员作盲测保证。不要把秘密标签导入普通项目目录。已开启或失败的评价不自动重放；须保留封存证据。当前仅完成应用层聚合外部评价，生产审批与实际外部数据独立性验收仍阻断。

### 合成规模与业务验收

在独立数据目录运行 `python scripts/accept_industrial_scale.py --out scale_acceptance.json`，默认测量2万、10万和100万行；可用 `--sizes 100` 做冒烟测试，缩减规模不得报告完整通过。每阶段独立进程，默认300秒上限，50ms采样进程树RSS（非硬内存上限）。`python scripts/accept_business_cases.py --out business_acceptance.json --fixtures synthetic_cases` 生成并实测三类HTTP业务；追加 `--generate-only` 仅生成数据。设备合成数据供 `tests/test_standard_inference_scale.py` 的专项场景使用。原生物理、完整浏览器及离线平台门禁必须独立执行，参考本目录验收文档。预构造的百万行预测数据查询不代表百万行模型拟合或生产吞吐。

## v0.42.35 原生 BI 与交互门禁

使用现有 CPython 3.12.12、Node 24 和已安装 Google Chrome，Windows/macOS 分别执行。先在有网络的构建机按前述安装流程安装项目依赖；不要在工作数据目录中运行验收。项目 `requirements.txt` 是依赖范围，尚无跨平台通用传递依赖锁。npm 锁必须通过真实 npm 安装生成并校验，禁止手造。首次本地构建可执行：

```bash
python scripts/setup_native_bi.py --bootstrap-lock
python scripts/target_runtime_preflight.py --out reports/runtime.json
python scripts/accept_interaction_release.py --out reports/interaction/receipt.json
```

Windows 用户选择已安装的 Node 24（或使用现有启动器的 `bi-setup --auto-node` 流程）；设置 `TIMEPILOT_CHROME_PATH` 时指向实际已安装 Google Chrome。交互门禁不下载浏览器、不安装包、不修改已有业务数据；子测试使用独立合成数据与临时项目。它会分别尝试真实应用浏览器、Excel ZIP 导入浏览器、分区浏览器、自动建模浏览器、预测监测浏览器（CSV回填、实际值修订及满足依赖时的原生趋势三次开关）、预测结果原生 BI、原生趋势 Arrow，以及满足目标依赖时的原生远程工作区。各阶段结果和日志保存在独立运行目录，失败不被其他阶段的环境阻断掩盖。报告 `passed` 仅表示这些门禁在当前机器通过；`blocked` 代表明确的外部运行条件缺失；`failed` 代表测试未达到预期或证据不完整。退出码分别为 0、2、1。目标环境不满足时依然尝试独立 HTTP/浏览器测试，原生远程门禁注明未执行。构建后本地生成的唯一 npm 锁允许单独作为附加证据，但不替代签名源码；正式构建发行须将真实锁纳入重新签名的包。

完整代码回归继续使用 `python scripts/qa_release.py --scope all --physical`（在重新签名并完整解压的正式构建包中执行）。近期 focused 范围增加 v0.42 发行测试，续跑绑定依赖环境；物理及 Chromium 门禁不复用旧 PASS。完整跨平台发行仍需独立 Windows/macOS 证据及真实业务测试。

## v0.42.36 目标机综合发行检查

首次安装仍需要真实 CPython 3.12.12、Node 24、已安装 Chrome 及项目依赖。`requirements.txt` 为直接依赖范围，目标平台的完整离线依赖通过 `scripts/offline_wheels.py prepare/verify` 在匹配平台上生成，不能用其他平台的冻结结果替代。

首次构建产生的合法本地 `package-lock.json` 可以作为附加证据进入目标机检查；其他额外源码、损坏签名锁或无效锁仍拒绝。源码包本身继续使用严格检查。新原生构建统一进行 `npm ci`；离线重建只允许 npm 缓存（`--offline`），不再根据顶层包版本直接复用任意 `node_modules`。完整的已校验原生构建可直接复用。

```bash
python scripts/verify_installation.py --source-only --strict-extra --allow-local-npm-lock
python scripts/target_runtime_preflight.py --out reports/runtime.json
python scripts/accept_service_lifecycle.py --out reports/service/receipt.json --require-target
python scripts/accept_interaction_release.py --out reports/interaction/receipt.json
python scripts/qa_release.py --scope all --physical --out reports/qa/receipt.json
```

服务验收使用独立临时项目和本机端口，进行正常退出、强制中断和重启，核验项目持久化和端口释放。未满足目标环境时去掉 `--require-target` 可执行直接服务 CLI 专项，报告仍为 blocked。正式启动器与跨平台验收保持独立。Windows/macOS 使用各自环境执行上述命令；不下载浏览器。

完整回归按文件分批，单批失败不阻断其他独立阶段，源码完整性失败时停止实际执行。每次新运行创建独立证据目录；同一报告路径的 `--resume` 只复用同源码、同环境、同计划且日志/JUnit 摘要和计数一致的通过阶段，物理与浏览器门禁重新执行。报告区分当前主机和生产审批，禁止将 Linux 结果推导为 Windows/macOS 通过。

## v0.42.37 回归成员凭证及隔离

全量回归不再在单批内因达到固定失败数量停止。每个 Python 批次额外生成 `*.cases.json`，保存真实收集成员、取消选择、收集异常及各成员 setup/call/teardown 结果。成功批次须核验成员完整、退出码、JUnit 与摘要；跳过项单独统计，不能认证完整执行。续跑保留尚未轮到的成功批次，避免二次中断丢失证据；同一报告路径拒绝并发运行。物理与浏览器阶段始终重新执行。

验收子进程清理继承的 TimePilot 业务环境（保留明确的本机浏览器路径及 headless 选择），独立临时数据目录、SQLite 默认库及本机服务，不继承生产数据库 URL；pytest 不继承外部筛选参数或自动第三方插件。目标依赖、真实构建与跨平台门禁不变。

### v0.42.39 业务与运行监测验收

统一交互验收新增 `business_http` 和 `model_maintenance_http` 两个独立真实 HTTP 阶段，使用隔离合成数据及临时目录。即使目标原生依赖不全也会执行；失败不得被原生环境阻断掩盖。系统日志的后台任务状态提供 API 进程资源采样、主机内存和数据卷剩余容量。正式发行仍需要全部物理和浏览器门禁及目标机测试。

### v0.42.40 全量回归闭环

在目标环境使用 `python scripts/qa_release.py --scope all --physical --batch-size 12 --workers 2 --out reports/qa/receipt.json`。默认单批串行，可按机器内存选择 1–4 个独立 Python 批次；原生及浏览器阶段保持串行。中断后使用相同参数追加 `--resume`，已验证批次保留，失败或未完成批次重新执行。更改源码、环境、批次大小或并行数需重新验收。进度字段只统计已落盘证据；完整收集及执行不等同于全部通过。


## 一键启动与后台任务

Windows 执行 `TIMEPILOT.bat start`，macOS/Linux 执行 `./TIMEPILOT.sh start`。两个系统入口共用 `scripts/launcher.py`，不需要分别启动前端、API 或后台任务。启动器按顺序完成现有 Python 环境检查、项目数据目录识别、数据库目录与结构检查、BI 资源检查及首次构建，然后启动 API，并等待 `/api/v1/ready` 返回完整就绪状态。

项目根目录可以复制 `.env.example` 为 `.env`。启动器自动读取其中的 `TIMEPILOT_*` 配置；当前进程环境变量优先级更高，空值不覆盖系统默认值。配置文件只按普通 `KEY=VALUE` 读取，不执行 Shell 命令，不做变量展开。首次启动默认使用 API 内置的六类 Worker，其中新增 `model` Worker 负责异步模型推理与长驻模型实例管理。

需要独立进程隔离时，仍使用同一个入口：

```bash
./TIMEPILOT.sh start --external-workers
# Windows: TIMEPILOT.bat start --external-workers
```

该模式自动启动 API 和六类独立 Worker，等待数据库、BI、API 与全部 Worker 心跳就绪。可用 `--startup-timeout 180` 调整等待时间，`--poll-seconds 0.75` 和 `--max-rss-mib 2048` 设置 Worker 参数。按 Ctrl+C 会统一停止 API 和 Worker Pool。正常使用无需另行执行 `workers-start` 或单独启动 npm 前端。



## Model Hub CPU-first 资源配置（v0.42.46）

模型服务实例按 Manifest `spec.resources.cpu` 声明 CPU 需求。`TIMEPILOT_MODEL_MAX_CPU_CORES` 可设置全局模型实例 CPU 预算；未配置时使用主机逻辑 CPU 数。Supervisor 在启动实例前计算已预留 CPU，优先回收空闲实例；若预算被正在运行的推理实例占满，则拒绝新实例启动并返回可重试错误。实例运行期间记录 `cpu_request` 和 `active_requests`，Model Hub 页面展示当前项目预留、全局预留及全局预算。

`TIMEPILOT_MODEL_MAX_INSTANCES` 和 `TIMEPILOT_MODEL_IDLE_SECONDS` 分别控制实例数量和空闲回收。CPU 预算是模型运行时的声明式调度预算；OCI 生产运行时通过容器 `--cpus` 施加 CPU quota。local-dev 通过 OMP/MKL/OpenBLAS/NumExpr/Numba/TensorFlow 线程变量控制数值库线程，不提供 OS 级 CPU 隔离，仅用于可信开发代码。

当前 Model Hub 数据绑定和同步推理接口固定使用 CPU。CUDA 请求会被拒绝；Manifest GPU 资源字段只为后续兼容保留，不代表当前分配 GPU。


### CPU 模型性能基准（v0.42.46）

在模型已登记、输入 JSON 合同可用的前提下，可以通过正式 Model Hub 推理队列测量 CPU 性能。`--model-id` 使用模型导入接口返回的内部 ID，不是展示名称：

```bash
python scripts/benchmark_model_cpu.py \
  --home ./runtime --project-id demo \
  --model-id YOUR_MODEL_ID --version 1.0.0 \
  --input examples/model_package_torch/benchmark-request.json --warmup 2 --iterations 10 \
  --output reports/vehicle-sales-cpu-benchmark.json
```

开发机可信代码可使用 `TIMEPILOT_MODEL_RUNTIME=local-dev` 和 `TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=1`；生产环境应使用已审核的 OCI Runtime。基准脚本不启动嵌入式 Worker 线程，会通过 Model Worker 任务接口执行请求；若已有独立 Model Worker 正在运行，脚本会等待其处理任务。
