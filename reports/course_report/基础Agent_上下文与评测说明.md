# 基础Agent实际收到什么，以及这轮怎样测

本说明依据正式v5代码和跨海351决策0024的真实请求。它说明本轮已经运行的基础Agent，不把后续改进设计写成已实现功能。

## 1. 这里的policy是什么

本轮直接使用DeepSeek API现成模型作动作选择，没有另外训练策略网络、微调或进行RL训练。每次由模型根据任务、当前观察、有限历史和合法菜单选一个动作，可以写为：

`action_t ~ πθ(action | system_prompt, task, observation_t, history_last4, legal_actions_t)`

程序负责把环境信息组织成输入、检查输出格式、将编号映射到命令并提交；没有规则策略替模型选择运输路线、管理粮食或完成一整段计划。

## 2. 每次决策重新组织请求

普通请求始终是两条消息：

```text
system：固定的基础Agent提示词
user：序列化为JSON的本次任务、观察、反馈、最近4次动作摘要和合法菜单
```

上一次调用的完整messages不会自动接到下一次。历史由运行器明确选取并写进本次user消息，因此不是整局持续累积的聊天。每个新场景历史清空，也不带其他场景的经验。

固定system原文为：

```text
You control one civilization in a native Freeciv minitask. Read the common task rules, player-visible observations, native feedback and the current legal action menu. Choose exactly one action from that menu to pursue the task objective. Each menu ID is valid only for this decision. END_TURN advances the game when appropriate. Native game feedback determines success.
Return a JSON object containing action_id (integer) and reason (a brief explanation, at most about 100 Chinese characters or 60 English words). Optional expected_effect describes a short observable outcome. Optional chat is a plain in-game message; it must not contain administrative slash commands. Do not output an extended reasoning transcript. The executor submits only the chosen action; it does not implement plans described in reason.
```

来源：[baseline_v1.txt](../../prompts/baseline_v1.txt)、[请求组装](../../src/civstudy/agent.py)。这段提示规定任务角色和输出协议，没有提供成功示范、专门的跨海策略、反思步骤或完整游戏规则。

## 3. user消息包含哪些信息

| 字段 | 实际内容 |
|---|---|
| `task_type` | 建城或跨海任务标识 |
| `objective_and_rules` | 对应任务的目标与部分关键规则；只取任务配置中的`objective`字符串 |
| `state` | 当前玩家可见城市、单位、玩家等状态，压缩科技信息，我方载运关系、已知地图及SDK语言化视图 |
| `task_metrics` | 原生小游戏状态、分数、目标和期限等字段，直接从环境提供的数据传入 |
| `events` | 环境提供的小游戏事件；并不保证每个事件都是本回合新生成 |
| `legal_actions` | 当前全部可选动作的有序编号、对象、动作键，部分含方向；末尾追加`END_TURN` |
| `native_messages` | 本次组装时尚未消费的通用原生通知 |
| `communication_actions` | 可用通信接口信息 |
| `history` | 最近最多4次动作、最终简短理由、前后任务指标、部分状态差异、动作后回合与通知 |
| `resource_context` | 剩余环境动作额度、已用API次数和本局耗时 |

当前观察不是游戏截图，主要以结构化JSON和SDK文本视图提供。地图限于已发现的信息；完整原始`rules`不直接提供，科技中重复的单位/建筑定义改为名称列表。没有隐藏地图、存档评分矩阵、完整SDK源码或研究者事后失败解释。

历史中的4条是**4次环境动作摘要**，不等于4轮完整对话，也不是前4个完整状态。它不包含之前的内部思考、完整旧请求、整局位置评分记忆或独立的长期计划。`expected_effect`即使由模型返回，也未被写进下一次history作持续效果核验。来源：[runner.py](../../src/civstudy/runner.py)、[env.py](../../src/civstudy/env.py)。

任务说明原文见[development_tasks.json](../../configs/development_tasks.json)。建城说明明确要求分数达到目标后建城，并告知低分建城也会结束任务；跨海说明了装载、船移动、方向登陆，以及原生成功不依赖`mini_score`。配置中的`rules_source`、`success_definition`等研究记录没有随整个配置一起发给模型。

## 4. 一条真实请求具体是什么样

例子为跨海351的决策0024，实际游戏回合9：

- 普通请求的角色为`system, user`，history有4条，动作后回合依次为7、8、8、9。
- 供应商记录输入为20,024 tokens；本次实际生成4,267 tokens，其中思考4,192，低于8192上限。
- 合法菜单共131项：城市4、科技87、单位2、政府/税率37、结束回合1。菜单没有按当前任务相关性筛选。
- 当前城市人口1、粮食库存6、盈余+1、盾库存45，增长预测14回合，生产预测1回合；只有一艘船，没有移民。
- “人口不足，不能生产Settlers”的通知出现在最近一条history中，也在当前`state.game.messages`中。本次顶层`native_messages`为空，不代表模型没有收到这个反馈。

模型实际返回：

```json
{
  "action_id": 130,
  "reason": "城内盾牌45、下回合即可完工生产。三列桨战船停泊城中待命，结束回合让生产完成；若产出移民即在城内登船，随后驶向新大陆建城。",
  "expected_effect": "汉诺威生产完成，可能获得可用单位"
}
```

编号130对应结束回合。程序只执行它，理由里随后登船、出海、建城的计划不会自动执行。

完整记录已从原始调用账本提取为本地[真实请求与响应样例](../../runs/local_review/development-baseline-v5-20261101/request_example_transport351_decision0024.json)，约63KB，包含未经摘要的`request_messages`、实际输出与用量。它位于被Git忽略的原始材料目录；GitHub上的精简案例入口为[351逐步摘要](../failure_diagnosis/cases/development_transport-normal-351/case.md)。

## 5. 执行与纠错规则

模型从当前菜单选`action_id`，程序解析JSON、检查编号范围，再执行对应的一个环境动作。菜单来自原生可用动作，不包含研究者手工给出的最优动作标签。合法性检查不判断这个动作是否有利于任务，也不判断理由是否符合规则。

普通输出无法解析或编号无效时，追加本次错误输出和一条格式纠正消息，再请求一次；最多一次纠错。纠错仍使用high和8192，不是获得新状态后的策略反思。策略选择不佳但格式合法时，不会因为研究者认为它差就重选。

## 6. 这200局怎样测

从两个任务各自normal ID 0–999无放回抽100个实例，抽样种子分别20261101和20261102；每任务前5局用于确认链路，包含在100局之内。游戏随机设置按`20261101 + instance_id`传入环境，与场景抽样种子是不同概念；未给模型另设生成随机种子。

每局重置环境和历史，然后反复进行“组织输入—模型选一个动作—执行—记录反馈”。不训练模型、不提供示范轨迹。模型设置为`deepseek-flash`、thinking/high、`top_p=1`、每请求最多8192，使用JSON输出模式。

建城原生期限30回合，跨海10回合，另有2000次环境提交宽停止线；无每局API次数上限。每任务4个进程，共8局并行。根据原生成功字段计算成功率，普通与纠错都无法形成动作则记输出失败；原生状态与程序停止原因分开保存。每个场景贡献一次正式策略结果，失败不为提高成功率重跑；准备版本不混入正式200局。

## 7. 输入接口本身也存在影响归因的问题

真实样例中，`task_metrics.used_turn`和初始化小游戏事件仍为1，最近history已到9；输入没有单独提供权威的顶层`current_turn`。因此，“模型是否正确理解剩余期限”受到输入字段滞后和口径不一致的影响，不能完全归因于模型自身的时间规划能力。

此外，完整菜单含大量科技和政府/税率选项，当前状态与SDK语言视图也存在重复信息；模型需要从较长输入中识别关键约束。后续可以显式传入真实当前回合、标明旧事件，并组织任务相关摘要，这属于Agent输入接口改进，应使用新版本评估，不能改写既有200局记录。

这不消除351中人口反证已经可见却未改变预测的事实；它要求我们分别讨论明确的信息利用问题和输入组织造成的干扰。**本轮结果评估的是当前模型、提示词、上下文组织与执行协议构成的整套base Agent，不能作为完全隔离模型权重能力的测试。**
