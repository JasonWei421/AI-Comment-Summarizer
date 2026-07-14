# 评论排序与 Golden Comments 算法

> **前端入口**：`rankAndExtractGoldenComments(comments, llmPositivity, pageUrl)` —— [`commentRanking.js`](./commentRanking.js)
> **后端镜像**：`score_comments(comments)` —— [`Backend Development/Model/agents/comment_scorer.py`](../../../../Backend%20Development/Model/agents/comment_scorer.py)
> **调用链**：后端打分 → LLM 写 summary → 前端 ranking → 显示 golden comments
> **双重输出**：
> - 后端：top-K 分数最高的评论喂给 summary / aggregator agent，让 LLM 围绕代表性评论展开分析
> - 前端：从 N 条中挑 2 条 **Golden Comments**（情感对立 + 文本互补），附带页面级指标 `avgDensity`、`avgDecay`

---

## 1. 总览：双端流水线

完整流程跨越后端和前端两层。**后端打分用于影响 LLM**，**前端 ranking 用于挑选展示**。

```
[ 后端 (Python) ]
原始评论数组
   │
   ├─ [后端阶段 A] score_comments()  →  每条 score = Q × (1+L)
   │       │
   │       ├─ split_high_other()    →  HIGH-IMPORTANCE (top-K) + OTHER 两组
   │       │
   │       ▼
   │   [LLM agent]
   │       ├─ basic_summary_agent (basic 模式)
   │       │     ↳ prompt 里 HIGH/OTHER 分组，summary 围绕 high 展开
   │       │
   │       └─ aggregator (deep 模式)
   │             ↳ prompt 里 KEY_COMMENTS 段，synthesis 锚定在 top-K 上
   │
   └─ topic_sentiment_agent  →  per-comment sentiment（不受 score 加权）
        │
        ▼
   后端响应（含 summary + sentiment + per_comment）
        │
        ▼
[ 前端 (JS) ]  rankAndExtractGoldenComments()
   │
   ├─ [前端阶段 ①] 黑名单过滤        →  剔除营销 / 广告 / UI 文本
   ├─ [前端阶段 ②] 近似去重           →  合并相似评论
   ├─ [前端阶段 ③] 站点分类 + Burst   →  决定是否启用时间维度
   ├─ [前端阶段 ④] 逐条打分           →  Q × (1+L) [× (1+D) × T]
   └─ [前端阶段 ⑤] 排序 + 多样化挑选  →  pass 1/2/3，输出 2 条 golden
        │
        ▼
   显示层归一化（analysisHelpers.js）
        │
        ▼
   UI: Top Valuable Comments (Impact Score 100 = 页内最高)
```

> **后端阶段 A 与前端阶段 ④ 用同一打分公式 Q × (1+L)**（后端不参与时间因子，因为 LLM 阶段还不需要分清"老评论 vs 新评论"）。
> **前端阶段 ④ 在有 burst 启用时多加 (1+D) × T 两项**，用于最终的 ranking 排序。

---

## 2. 阶段 ①：黑名单过滤

`looksLikeBadGoldenComment(text)` —— 整条评论被丢弃（不参与后续打分），只要命中以下任一条件：

| 类别 | 检测方法 |
|---|---|
| 营销词汇黑名单 | `try it now` / `download now` / `official editor` / `available now` 等 |
| 公告体 | `introducing` / `announcing` / `our latest model` 等 |
| 社交平台 UI 文本 | `translated from` / `show original` / `@用户·时间` 模式 |
| 计数行 | 末尾连续数字（点赞-评论-转发计数行） |
| 过短 | `len < 8` 字符 |
| UI 动词开头 | `show` / `view` / `translate` / `reply` / `follow` |
| 价格行 | `$X/mo` 订阅价格文案 |

---

## 3. 阶段 ②：近似去重

`dedupeByText` 调用 `areNearDuplicateComments(a, b)`，任一规则命中即视为重复：

1. **完全相等**（规范化后）
2. **子串包含**：双方都 ≥ 48 字符 + 一方是另一方的子串
3. **Token Jaccard ≥ 0.9**：双方都 ≥ 30 字符（防止短评被长评不公平地误判）

$$
\text{Jaccard}(A, B) = \frac{|A \cap B|}{\min(|A|, |B|)}
$$

> ⚠️ 用 `min` 做分母（不是标准 union），是为了识别"长评论里嵌入短评论"。30 字符门槛保护短评。

冲突时**保留哪条**（`commentRichness` 决策）：

1. 点赞数高的赢
2. 同点赞，**richness** 高的赢：`(有作者 ? 3 : 0) + (有时间戳 ? 2 : 0) + (likes>0 ? 1 : 0) + min(2, ⌊len/120⌋)`
3. 同 richness，**短的赢**（避免被尾随作者名 / 广告污染的长文本）

---

## 4. 阶段 ③：站点分类 + Burst 判定（关键）

### 4.1 站点三分类（`detectSiteType`）

每个 URL 被归到三类之一，决定打分公式形态：

| 类型 | 含义 | 包含的站点 |
|---|---|---|
| **`discussion`** | 流式讨论：评论按时间序到达、有可靠时间戳、价值随时间衰减或在热议时刻爆发 | YouTube, Bilibili, TikTok, Vimeo, CNN, BBC, NYT, Guardian, ABC News, Reddit, X (Twitter), HackerNews, Lobsters, Mastodon |
| **`reviews`** | Evergreen 评测：评论价值跟时间无关（3 年前的 1 星差评和昨天的同样有效） | Amazon (任何 TLD), Booking, Google Reviews (Maps), BestBuy, Yelp, TripAdvisor, Trustpilot, JBHiFi |
| **`generic`** | 未知站点 | 其他所有站点 |

匹配方式：
- **`reviews`**：`hostname.includes(rule.host)` + 可选的 `path.includes(rule.path)`（用于精确匹配，如 Google Reviews 在 `google.*/maps/*`）
- **`discussion`**：`hostname.includes(pattern)`
- **`generic`**：以上都不匹配

> 顺序：先匹配 `reviews`（精确，包含 path），再匹配 `discussion`（仅 host），最后 fallback 到 `generic`。

### 4.2 Burst 启用规则（`shouldUseBurstRanking`）

| 站点类型 | 评论数条件 | Burst 启用 |
|---|---|---|
| `reviews` | 任意 | ❌ **永不启用** |
| `discussion` | ≥ 30 | ✅ **启用** |
| `discussion` | < 30 | ❌ |
| `generic` | 任意 | ❌ |

启用后阶段 ④ 走完整四因子公式，否则退化到双因子。

---

## 5. 阶段 ④：逐条打分（两套公式）

### 5.1 主公式（Burst 模式）

$$
\boxed{\;\text{Score}_{\text{burst}} = Q \times (1 + L) \times (1 + D) \times T\;}
$$

仅当阶段 ③ 判定 burst 启用时使用。**所有四个因子都参与**。

### 5.2 简化公式（非 Burst 模式）

$$
\boxed{\;\text{Score}_{\text{normal}} = Q \times (1 + L)\;}
$$

阶段 ③ 判定不启用 burst 时使用（即 `reviews`、`generic`、或评论数不足的 `discussion`）。$D = 0$ 让 $(1+D) = 1$，$T = 1$，时间维度退化。

### 5.3 因子展开

#### 因子 1：质量基线 $Q$

$$
Q = \max\!\left(0.03,\;\; 0.50 \cdot \ell \;+\; 0.15 \cdot s \;+\; 0.20 \;+\; B \;-\; P\right)
$$

| 符号 | 含义 | 计算方式 | 范围 |
|---|---|---|---|
| $\ell$ | 长度饱和度 | $\min(1,\;\text{len}/260)$ | $[0, 1]$ |
| $s$ | **页面级**全局正面情感分 | 来自后端 `tone_distribution.positive`，缺省 0.5 | $[0, 1]$ |
| $0.20$ | 常数底分 | — | — |
| $B$ | 真实性加成 | 详见下表 | $[-0.2,\, +0.25]$ |
| $P$ | 文本质量惩罚 | 详见下表 | $[0,\, 0.95]$ |
| `0.03` | 下限 | 防止极端 P 把分数归零 | — |

> **重要**：$s$ 是**全局页面级**值，所有评论共用。它不区分单条评论的情感（这一职责由阶段 ⑤ 的 `sentimentTone` 承担）。$s$ 主要作为跨页基线偏移。

##### 真实性加成 $B$（`computeAuthenticityBoost`）

逐项叠加，最后 clamp 到 $[-0.2, +0.25]$：

| 条件 | 加成 |
|---|---|
| 词数 ≥ 8 | +0.08 |
| 词数 ≥ 15 | 再 +0.06 |
| 含句末标点 `.!?。！？` | +0.08 |
| 含逗号类 `,，:：;；` | +0.04 |
| 以 `I/we/this/that/honestly/personally` 等开头 | +0.08 |
| 命中营销 / 社交卡片 / 公告 | -0.20 |

##### 文本质量惩罚 $P$（`computeTextQualityPenalty`）

逐项叠加，最后 clamp 到 $[0, 0.95]$：

| 条件 | 惩罚 |
|---|---|
| `len > 320` | +0.08 |
| `len > 500` | +0.12 |
| `len > 700` | +0.15 |
| 每命中一个促销词（`sign up` / `sponsored` / 等 20+ 词） | +0.12 / 词 |
| 每命中一个 UI 词（`translated from` 等） | +0.18 / 词 |
| 命中营销文案模式 | +0.55 |
| 命中社交卡片文本 | +0.55 |
| 命中公告体 | +0.65 |
| `from\|via 域名` 模式 | +0.20 |
| 末尾连续数字（计数行） | +0.20 |

---

#### 因子 2：点赞权重 $L$

$$
L = \log_{10}(\text{likes} + 1)
$$

对数衰减压制「百万赞」一家独大：

| likes | $L$ | $1+L$ |
|---|---|---|
| 0 | 0.00 | 1.00 |
| 10 | 1.00 | 2.00 |
| 100 | 2.00 | 3.00 |
| 1,000 | 3.00 | 4.00 |
| 10,000 | 4.00 | 5.00 |

---

#### 因子 3：密度权重 $D$（仅 Burst 模式）

$$
D = \begin{cases}
\log_{10}(N_{\pm 24h} + 1) & \text{burst 启用 且 timeMs 有效} \\
0 & \text{否则}
\end{cases}
$$

$N_{\pm 24h}$ = 该评论时间戳前后 24 小时内的评论总数（双向窗口）。

**P0 修复**：时间戳缺失或解析失败时，`toSafeTimestampMs` 返回 `null`，该评论不参与密度计算（避免随机伪聚集）。

---

#### 因子 4：时间衰减 $T$（仅 Burst 模式）

$$
T = \begin{cases}
(\text{ageDays} + 2)^{-1.2} & \text{burst 启用 且 timeMs 有效} \\
1 & \text{否则}
\end{cases}
$$

`GRAVITY = 1.2`（HackerNews 风格）。具体衰减：

| ageDays | $T$ |
|---|---|
| 0（当天） | 0.435 |
| 1 | 0.305 |
| 7 | 0.072 |
| 30 | 0.016 |
| 90 | 0.0050 |

---

### 5.4 完整对照：实际生效的公式

| 站点 | 评论数 | 站点类型 | Burst | 实际公式 |
|---|---|---|---|---|
| YouTube | 100 | discussion | ✅ | $Q \times (1+L) \times (1+D) \times T$ |
| YouTube | 25 | discussion | ❌（< 30）| $Q \times (1+L)$ |
| Bilibili | 200 | discussion | ✅ | $Q \times (1+L) \times (1+D) \times T$ |
| Reddit | 49 | discussion | ✅ | $Q \times (1+L) \times (1+D) \times T$ |
| X (Twitter) | 80 | discussion | ✅ | $Q \times (1+L) \times (1+D) \times T$ |
| HackerNews | 50 | discussion | ✅ | $Q \times (1+L) \times (1+D) \times T$ |
| Amazon | 12 | reviews | ❌ | $Q \times (1+L)$ |
| Amazon | 200 | reviews | ❌ | $Q \times (1+L)$ |
| Booking | 10 | reviews | ❌ | $Q \times (1+L)$ |
| Google Reviews (Maps) | 任意 | reviews | ❌ | $Q \times (1+L)$ |
| Google 搜索 | 任意 | generic | ❌ | $Q \times (1+L)$ |
| 任何陌生站点 | 任意 | generic | ❌ | $Q \times (1+L)$ |

---

## 6. 阶段 ⑤：排序 + 多样化挑选

### 6.1 全局排序

按以下键降序：

1. `Score`
2. tiebreak：`likes`
3. tiebreak：长度越接近 140 字符越靠前（`-|len - 140|`）

排序后输入 `selectDiverseTopComments(processedComments, maxCount = 2)`。

### 6.2 多样化挑选（3 层 fallback）

#### Pass 1：tone-aware diversity（核心）

```
selected[0] ← comments[0]                                  # 全局第一名强制选中
baseTone    ← selected[0].sentimentTone
baseScore   ← selected[0].finalScore
floorRatio  ← computePass1ScoreFloorRatio(N)               # 自适应分数下限
scoreFloor  ← baseScore × floorRatio

while selected.length < maxCount:
    candidates = []
    for c in comments:
        if c ∈ selected:                  continue
        if not text-diverse vs selected:  continue
        if c.finalScore < scoreFloor:     continue          # 质量下限保护
        if c.sentimentTone ∈ selected.tones:  continue       # tone 不重复

        opposition = getToneOpposition(c.tone, baseTone)
        candidates.append({c, opposition, score})

    if candidates.empty: break

    sort candidates by (opposition desc, score desc)
    selected.push(candidates[0])
```

#### Pass 2：仅文本多样（放弃 tone 约束 + 放弃 score 下限）

#### Pass 3：任意填充（保证最终一定有 2 条）

### 6.3 自适应分数下限 `computePass1ScoreFloorRatio(N)`

$$
\text{floorRatio}(N) = \begin{cases}
0.40 & N \leq 10 \\
0.40 - 0.25 \cdot \dfrac{N - 10}{20} & 10 < N < 30 \\
0.15 & N \geq 30
\end{cases}
$$

**$N$ = 去重后的评论池大小**。

| $N$ | floorRatio | 直觉 |
|---|---|---|
| 10 | 0.40 | 池小，必须严防低质评论上位 |
| 12（Amazon）| 0.375 | 几乎不变 |
| 20 | 0.275 | 中等放松 |
| 30+（Reddit）| 0.15 | 池大，长尾点赞分布需放宽 |

> 注意：这个阈值跟 burst 启用阈值（30）数值一致是巧合，**两个开关相互独立**：
> - `discussion` 站点 N=49 → burst 启用 ∧ floorRatio=0.15
> - `reviews` 站点 N=49 → burst 不启用 ∧ floorRatio=0.15
> - `discussion` 站点 N=20 → burst 不启用 ∧ floorRatio=0.275

### 6.4 Tone 对立度 `getToneOpposition(target, base)`

| `base` ↓ \ `target` → | positive | negative | mixed | neutral |
|---|---|---|---|---|
| **positive** | 0 | **3**（极性对立）| 2 | 1 |
| **negative** | **3** | 0 | 2 | 1 |
| **mixed** | **3** | **3** | 0 | 1 |
| **neutral** | **3** | **3** | 2 | 0 |

特殊情况：
- 任一 tone 缺失（null）→ `opposition = 1`（不阻塞，但不偏好）
- `target == base` → `opposition = 0`（同 tone 不允许进 pass 1）

---

## 7. Score → LLM 集成（后端）

这是算法对 LLM 输出（summary）的**正向影响**通道。

### 7.1 后端打分模块 `comment_scorer.py`

入口：`score_comments(comments) -> list[float]`

公式（不含时间因子，与前端阶段 ④ 共享）：

$$
\text{score}(c) = \max(0.03,\;\; 0.50 \cdot \ell + 0.15 \cdot 0.5 + 0.20 + B - P) \times (1 + \log_{10}(\text{likes}+1))
$$

注意：$s$ 在后端阶段固定为 $0.5$（因为 LLM sentiment 还没算出来），实际上贡献一个常数 $0.075$。这个简化不影响**相对排序**，只影响绝对数值，对 top-K 选择没有不利。

### 7.2 自适应 K 值（`compute_top_k`）

$$
K = \min\left(10,\;\; \max\left(1,\;\; \left\lceil \frac{N}{3} \right\rceil\right)\right)
$$

| $N$ | $\lceil N/3 \rceil$ | $K$ | 案例 |
|---|---|---|---|
| 12 | 4 | **4** | Amazon 商品页 |
| 30 | 10 | **10** | 中等讨论页 |
| 49 | 17 | **10**（封顶）| Reddit 求助贴 |
| 100 | 34 | **10**（封顶）| 高活跃 YouTube 视频 |

设计意图：
- $\lceil N/3 \rceil$ 让小池能给 LLM 足够多代表样本
- 上限 10 防止 prompt 过长 / token 浪费

### 7.3 Basic 模式：分组 prompt（`basic_summary_agent`）

`split_high_other(comments, scores)` 把评论分成两组送给 LLM：

```
HIGH-IMPORTANCE COMMENTS (top K most representative — anchor your summary on these):
- "..."
- "..."

OTHER COMMENTS (additional context — use sparingly):
- "..."
- "..."
```

prompt system 中明确指示：
> Anchor your summary on the HIGH-IMPORTANCE group. Use the OTHER group only to confirm patterns or fill in nuance — do not let a low-importance comment drive the headline.

### 7.4 Deep 模式：KEY_COMMENTS 锚点（`aggregator`）

deep 模式 aggregator 不直接看 comments（它只看 sentiment / context / topic 的结构化输出）。我们在 prompt 里新增 `KEY_COMMENTS` 段，把 top-K 评论原文喂给 LLM 作为锚点：

```
KEY_COMMENTS (top representative voices to anchor your synthesis on):
- "comment 1 verbatim..."
- "comment 2 verbatim..."
```

prompt system 中：
> Use them as concrete anchors so your synthesis reflects what real high-signal voices in the discussion actually said. Do not quote them verbatim; do not list them; instead let their substance shape which themes you emphasise.

### 7.5 不影响 sentiment agent

按设计选择 1A，**`topic_sentiment_agent` 不接受加权**。它仍然平等看每条评论。
理由：sentiment 应该反映**真实情感分布**，不应被「高赞评论的情感」主导。否则 gauge 显示的 30% negative 会变成「按权重 5% negative」，失去客观性。

### 7.6 经验观测

实测三个平台的 summary 改进：

| 平台 | summary 改善点 |
|---|---|
| Amazon (12 条, K=4) | 直接捕捉到 "45W power adapter required" 和 "device fails after short-term use" 两条具体的高赞警告 |
| Reddit (49 条, K=10) | 准确反映 "Windows 11 is a memory hog" 和 "switching to Linux" 等高赞观点（包括小众但 likes=112 的 Linux 建议）|
| Booking (10 条, K=4) | "Noise from upstairs" 这条少数派抱怨被 summary 包含，而不是被淹没在好评里 |

**关键证据**：top-K 里那条 likes=112 的 polishatomek 评论（"sign a blood pact with the penguin"）—— 不分组时 LLM 大概率忽略，分组后被纳入 summary。

---

## 8. Sentiment 数据流

阶段 ⑤ 的 `sentimentTone` 来自后端 LLM：

```
后端 topic_sentiment_agent
   │
   ├── tone_distribution: {positive: 0.55, negative: 0.30, neutral: 0.15}    ← 用作阶段 ④ 的 s
   └── per_comment: [{index: 0, tone: "positive"}, {index: 1, tone: "negative"}, ...]
        │
        ▼ background.js 按 index 挂到 normalizedComments
   normalizedComments[0].sentimentTone = "positive"
   normalizedComments[1].sentimentTone = "negative"
        │
        ▼ rankAndExtractGoldenComments
   阶段 ④：sentimentTone 不参与 Score 计算（仅 s 用于全局基线）
   阶段 ⑤：sentimentTone 用于 tone diversity + opposition 排序
```

**重要分层**：
- **打分层（阶段 ④）**：只用页面级 $s$，不看单条 sentimentTone —— 「这条评论本身有多好」是单一公式问题
- **挑选层（阶段 ⑤）**：单条 sentimentTone 决定多样化偏好 —— 「两条 golden 合在一起多有代表性」是多约束规则问题

---

## 9. 显示层归一化（在 `analysisHelpers.js`）

阶段 ⑤ 输出的 `topComments` 各自带原始 `finalScore`。在 `buildStorageSafeInsights` 里转换成显示分：

```js
const topRef = golden[0].finalScore;
displayScore = topRef > 0 ? Math.round((rawScore / topRef) * 100) : 0;
```

**Top 1 永远是 100，Top 2 是相对百分比**。

设计目的：让跨页面 score 可比。Burst 模式下，老帖（如 7 天前的 Reddit 帖）的原始 score 会因 $T \approx 0.07$ 整体压缩到非 burst 帖的 1/5，但相对排序不变。归一化后用户看到的都是 0~100 的相对值。

---

## 10. 关键参数总表

| 参数 | 值 | 位置 | 调节意义 |
|---|---|---|---|
| 长度饱和阈值 | 260 字符 | `lengthScore` | 越大越偏好长评论 |
| $\ell$ 系数 | 0.50 | `qualityBase` | 长度对质量的影响力 |
| $s$ 系数 | 0.15 | `qualityBase` | 全局情感对基线的影响 |
| 常数底分 | 0.20 | `qualityBase` | 所有评论的最低基线 |
| $Q$ 下限 | 0.03 | `qualityBase` | 防止 P 过强归零 |
| `GRAVITY` | 1.2 | `decayWeight` | 时间衰减强度 |
| 时间窗口 | 24 小时 | `densityWeight` | 突发判定的时间尺度 |
| `BURST_DISCUSSION_MIN_COMMENTS` | 30 | `shouldUseBurstRanking` | discussion 站点 burst 启用门槛 |
| 长度 tiebreak 锚点 | 140 字符 | 排序 tiebreak | 同分时偏好的长度 |
| Pass 1 floor 上限 | 0.40 | `computePass1ScoreFloorRatio` | 小池时的最严格比例 |
| Pass 1 floor 下限 | 0.15 | `computePass1ScoreFloorRatio` | 大池时的最宽松比例 |
| Floor 过渡区间 | $N \in [10, 30]$ | `computePass1ScoreFloorRatio` | 自适应过渡范围 |
| Jaccard 阈值 | 0.9 | `areNearDuplicateComments` | 相似度判定 |
| Jaccard 长度门槛 | 30 字符 | `areNearDuplicateComments` | 防止短评被误判 |
| 子串包含门槛 | 48 字符 | `areNearDuplicateComments` | 防止短评被吞 |

---

## 11. 公式速查（一图概括）

### 10.1 完整 Score 公式

$$
\boxed{
\begin{aligned}
\text{Score} \;&=\; \underbrace{\max(0.03,\; 0.50\ell + 0.15s + 0.20 + B - P)}_{Q \;:\; \text{质量基线}} \\
&\quad\times\; \underbrace{(1 + \log_{10}(\text{likes}+1))}_{1+L \;:\; \text{点赞}} \\
&\quad\times\; \underbrace{(1 + \log_{10}(N_{\pm 24h}+1))}_{1+D \;:\; \text{密度（仅 burst）}} \\
&\quad\times\; \underbrace{(\text{ageDays} + 2)^{-1.2}}_{T \;:\; \text{衰减（仅 burst）}}
\end{aligned}
}
$$

### 10.2 两种形态对照

| 模式 | 触发条件 | 公式 |
|---|---|---|
| **Burst** | `siteType == "discussion"` ∧ `commentCount ≥ 30` | $\text{Score} = Q \times (1+L) \times (1+D) \times T$ |
| **Normal** | 其他所有情况（包括 `reviews`、`generic`、discussion 不足 30 条）| $\text{Score} = Q \times (1+L)$ |

### 10.3 Golden Comments 选择

```
Pass 1: 全局第一名
      + score ≥ floorRatio(N) × 第一名分
      + tone 与第一名最对立的非同 tone 评论

Pass 2: 退化为仅文本多样

Pass 3: 退化为任意填满
```

### 10.4 显示归一化

```
displayScore[i] = Math.round(100 × finalScore[i] / finalScore[top])
```

---

## 12. 设计哲学

1. **打分阶段**回答「这条评论本身有多好」 —— 由 $Q \times (1+L) \times (1+D) \times T$ 单一公式决定，可解释、可测试、跨平台稳定。
2. **挑选阶段**回答「这两条评论合在一起代表性如何」 —— 由多 pass + tone opposition + 自适应 floor 决定，是规则而非公式。
3. **两阶段分离**：避免把"质量"和"代表性"两个不同语义混在一个公式里。前者是连续的偏好排序，后者是离散的硬约束。
4. **站点分类显式化**：把"哪些站点适合 burst"用三类标注（discussion / reviews / generic）显式声明，而不是凭"video / news"等近似猜测。
5. **数据驱动的自适应**：分数下限根据评论池大小自动调节，避免单一阈值在不同分布下都不合适。
6. **显示与计算解耦**：UI 上的 Impact Score 是页内归一化值（Top = 100），但底层 ranking 用绝对分。两层互不影响。
7. **算法影响 LLM 而非反过来**：打分逻辑预先在后端跑出 top-K，喂给 LLM 作为锚点；LLM 写 summary / synthesis 时围绕代表性评论展开。这样算法权重不仅用于显示，**还体现在 LLM 输出的内容里**。但只影响 summary，不影响 sentiment（保持情感分布客观）。

---

## 13. 已知限制 / 未来工作

- **Generic 站点不启用 burst**：目前未做基于数据特征的能力检测（如时间戳覆盖率、时间跨度）。未来可加 capability detection 让 generic 站点在数据足够好时也启用 burst。
- **per-comment sentiment 不进入 Score 公式**：单条情感只用于阶段 ⑤ 的多样化挑选。Score 公式里的 $s$ 仍是页面级。如果要让"少数派情感"在打分时就被加权，需要把 `sentimentTone` 接入 $Q$（但会让公式复杂化，需权衡）。
- **黑名单中文支持薄弱**：`looksLikeMarketingCopy` 等过滤函数主要识别英文营销词。中文营销评论（"立即下载"/"限时优惠"）目前过不掉。
- **没有「作者信誉 / 回复树」维度**：高质量评论通常引发更多讨论。当前算法只看自身 `likes` + 文本，忽略了讨论结构。
