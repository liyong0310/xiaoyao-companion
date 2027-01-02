# hardware/ 目录规划（占位说明）

本目录归「外观与版权」bot 负责，用于存放陪伴机器人「小药」的**硬件搭建方案、BOM、低压接线规划、3D 模型/打印文件与样机验证记录**。

> 当前阶段（阶段 3~5 + 阶段 6 前置 3D）已交付：概念外观（`docs/design/concept.md`，**2027-01-02 主人最终决定：原创拟人化「大猩猩」形象**）、内部结构（`docs/design/mechanical.md`）、BOM（`hardware/bom.md`）、低压接线（`hardware/wiring.md`）与 OpenSCAD 参数化源文件（`hardware/3d/`）。**未放入 STL/STEP 等大二进制**，也不包含任何危险接线/高压操作步骤。实物采购、焊接、组装、打印与通电测试由主人或具备资质/外部加工方按器件规格书与正式文档执行。
>
> 安全红线：动力电（电机/舵机）与逻辑电（MCU/Jetson/ESP32）隔离、分开布线、单点共地；**严禁**将动力电/电池高压接入 Jetson 引脚/GPIO；继电器与 Jetson 电源键必须电气隔离（光耦或干接点，不共地直连）；电池须带保护板 + 保险；急停为独立锁存式（右肩顶部）硬切断 + MCU 状态信号双路冗余。详见 `docs/design/architecture.md`、`hardware/wiring.md`、`docs/design/mechanical.md` §3.13。
>
> 版权规则：自行建模/绘制的原始文件归本项目；任何第三方模型、图纸、字体、图片或开源硬件设计须先登记到 `docs/ip/third-party.md` 并确认许可证后再使用，发现风险立即停用并报告主人。本项目外观为原创拟人化「大猩猩」形象，不模仿任何既有影视/动漫/潮玩/商标角色；大猩猩题材对外/量产前须做商标/版权/外观专利检索并咨询专业代理（不构成法律意见）。

## 1. 目录结构（当前实际交付）

```
hardware/
├── README.md               # 本文件：目录规划、命名约定与变更记录
├── bom.md                  # 阶段 5：物料清单 BOM（三档候选、数量、来源类别、状态；不写死价格）
├── wiring.md               # 阶段 5：供电树落地方案 + 低压接线表 + 安全红线/核查清单
├── 3d/                     # 阶段 6 前置：OpenSCAD 参数化源文件（大猩猩造型主要结构件）
│   ├── README.md           # 打印参数/材料/装配说明/缩放/验证状态
│   ├── common/params.scad  # 共享参数
│   ├── xiaoyao-*.scad      # 底座/躯干/头部/面罩/面部云台/药仓/电池托盘/ESP32 仓/急停座/长臂/小件
│   └── tools/check_scad_geometry.py # 几何/坐标/跨文档一致性自检脚本（不依赖 OpenSCAD）
├── prints.md               # 阶段 6（规划）：打印参数与分件说明（当前先在 3d/README.md 与 mechanical.md §4）
├── validation.md           # 阶段 6（规划）：样机验证记录模板
├── cad/                    # 阶段 6（规划）：如需 STEP/FCStd 等可编辑源
├── stl/                    # 阶段 6（规划）：打印用 STL/3MF（不提交大二进制）
├── drawings/               # 阶段 3~4（规划）：结构/装配示意图、尺寸图（原创或已登记素材）
└── assets/                 # 阶段 3~4（规划）：参考素材（仅放已登记来源与许可证的素材）
```

> 目录按阶段逐步创建；未到阶段的目录可以暂缺，不提前放空占位大文件。当前仅实际创建 `bom.md`、`wiring.md`、`3d/`；其余为后续阶段规划。

## 2. 命名约定

| 类型 | 约定 | 示例 |
|---|---|---|
| BOM/接线/打印/验证文档 | 小写英文短横线或固定文件名 | `bom.md`、`wiring.md`、`prints.md`、`validation.md` |
| CAD / STL 结构件 | `<项目>-<部位>-<变体>-v<主>.<次>.<修订>` | `xiaoyao-shell-lower-v0.1.0.step`、`xiaoyao-gimbal-mount-v0.1.0.stl` |
| 部位词表（建议） | `torso-shell`（躯干外壳）、`head-shell`（头部外壳）、`visor-band`（面罩带）、`face-gimbal`（面部云台/支架）、`arm`（长臂）、`pelvis-cuff`（胯部过渡罩）、`chassis-lower`（底座下壳/底板）、`battery-tray`（电池托盘）、`esp32-bay`（ESP32+继电器仓）、`estop-bezel`（右肩急停底座）、`accessory-button`（胸前配饰键/石扣）、`belly-dock`（腹部药仓托盘+翻盖）、`fan-duct`（导风罩）、`debug-hatch`（背部维护/调试盖）等 | `xiaoyao-belly-dock-v0.1.0.scad` |
| 版本规则 | `v0.1.x` 打样/草案；`v1.0.0` 定稿；不覆盖旧版本文件内容，修改即升版本并记录 | `v0.1.0` → `v0.1.1` |
| 配套说明 | 每个模型/结构件在 `prints.md` 或 `validation.md` 中记录材料、打印参数、装配关系与修改原因 | — |
| BOM 编号 | `BOM-001` 递增；可标注阶段/状态（待确认/已选型/已采购/已有） | `BOM-012 底盘 MCU（待选型）` |
| 接线表编号 | `W-01` 递增，对应 `docs/design/architecture.md` 接口编号 `IF-xx` | `W-01（IF-06）MCU ↔ 电机驱动` |
| 对齐项 | 引用 `architecture.md` 的 `AL-01`~`AL-07`，不重复定义固件协议 | — |

## 3. 各文档内容约定

- **`bom.md`**（阶段 5）：字段包含编号、部件、规格/型号、数量、用途、采购来源（价格敏感信息可不写）、状态（已有/待采购/待选型）、备注/替代方案。优先复用现有硬件：Jetson 主控、M260C 麦克风阵列、USB 喇叭、USB 摄像头 TTQ_4K。
- **`wiring.md`**（阶段 5）：只写**低压与信号级**接线表（连接器、线色、信号名、电压等级、注意事项）与安全检查清单；不写危险接线/高压操作步骤；所有接线须符合 `architecture.md` 第 3.3 节红线，并由主人/硬件嵌入式复核。
- **`prints.md` / `3d/README.md`**（阶段 6）：分件清单、3D 打印材料（PETG 优先耐热，PLA 仅打样）、层高/填充/支撑/摆放方向、配合间隙（约 0.3~0.5mm）、后处理与装配顺序；当前参数化源说明与打印参数先写入 `hardware/3d/README.md` 与 `docs/design/mechanical.md` §4（本环境未安装 OpenSCAD，脚本未经渲染验证）。
- **`validation.md`**（阶段 6）：记录实物验证项，至少覆盖：结构件装配与孔位、面罩后摄像头视场无遮挡与云台全行程、散热（温升/降频）、电池充放电与保护、急停（右肩顶部硬切断 + 状态信号）、断联刹车（约 300ms）、限速（0.2~0.5 m/s）、堵转保护、避障、远程关机与远程开机流程、连续运行稳定性；每项记录日期、执行人、结果与问题。验证由主人/外部加工方执行，「外观与版权」只维护文档模板与结论记录。

## 4. 大文件与版本管理

- 本期不放 CAD/STL 大文件；阶段 6 再根据文件体积决定直接入库、Git LFS 或附加到 Release（由主人确认）。
- 大文件不提交到 `.gitignore` 已忽略的路径（如 `models/`），避免误忽略；新增文件前用 `git check-ignore -v <path>` 校验。
- 模型文件只放本项目原创或已登记许可证的版本，溯源信息写入 `docs/ip/third-party.md`。

## 5. 责任边界

- 「外观与版权」：BOM、接线规划、结构与 3D 打印文档、外观原创性、版权台账、验证记录模板。
- 「硬件嵌入式」：底盘 MCU/ESP32 固件、协议与引脚分配、云台/电机控制、安全逻辑实现；接口以对方 `firmware/docs/interfaces.md` 为准。
- 「终端开发」：Jetson 端 `companion/` 与 `robot-control` 服务、HTTP/MQTT 接口。
- 「手机端开发」：`mobile/` Flutter APP。
- 主人：确认待确认项、采购、打印/组装/实测、合并 PR；涉及跨目录或共享文档修改须主人明确同意。

## 6. 相关文档

- `docs/design/requirements.md`：需求、约束、阶段计划、主人确认结果与待确认项（v0.4）。
- `docs/design/architecture.md`：系统框图、供电树、接口表、结构布局、与硬件嵌入式对齐点。
- `docs/design/concept.md`：阶段 3 概念外观（原创大猩猩形象）。
- `docs/design/mechanical.md`：阶段 4 内部结构与布局、3D 打印件与标准件清单、EM-01~EM-10 对齐。
- `hardware/bom.md`：阶段 5 BOM（基础/推荐/更好三档候选）。
- `hardware/wiring.md`：阶段 5 供电树落地方案与低压接线表、急停安全回路、安全核查清单。
- `hardware/3d/`：阶段 6 前置 OpenSCAD 参数化源文件与打印/装配说明。
- `docs/ip/third-party.md`：版权与第三方素材台账。

## 7. 变更记录

| 版本 | 日期 | 变更内容 | 作者 |
|---|---|---|---|
| v0.1 | 2027-01-02 | 初始化目录规划与命名约定（占位） | 外观与版权 |
| v0.2 | 2027-01-02 | 阶段 3~5 + 3D 前置：按主人最终决定采用原创大猩猩形象；新增 `bom.md`、`wiring.md`、`3d/`（OpenSCAD 参数化源）并更新目录结构、命名词表、验证项与相关文档索引 | 外观与版权 |
| v0.3 | 2027-01-02 | 按 PR #20 审核修订 H1~H3/M1~M4/L1~L3；新增 `3d/tools/check_scad_geometry.py` 自检脚本；bom/wiring 同步 PR #21 MCU 候选与 CAN/UART 口径 | 外观与版权 |
