# Comment Ranking and LLM-Anchoring Algorithm

> A formal description of the algorithm that selects representative comments and steers LLM-generated summaries via importance weights.
> For implementation details, see [`RANKING_ALGORITHM.md`](./RANKING_ALGORITHM.md).

---

## 1. Problem Statement

Given a set of $N$ comments $\mathcal{C} = \{c_1, c_2, \dots, c_N\}$ scraped from a web page, the system must:

1. **Select** a small subset $\mathcal{G} \subset \mathcal{C}$ (with $|\mathcal{G}| = 2$, the *Golden Comments*) that maximises representativeness — i.e., the two comments together should reflect the dominant opinion **and** a meaningful minority view.
2. **Anchor** an LLM-generated summary on the most informative comments, so that the natural-language synthesis reflects high-signal voices rather than being averaged across noise.

Naïve approaches (e.g., picking the two most up-voted comments) fail because:

- High-vote comments tend to be homogeneous (mostly positive on positive pages, mostly negative on negative pages), starving the user of contrasting perspectives.
- Marketing copy, UI fragments, and duplicate paraphrases pollute the candidate pool.
- The LLM, given an unweighted comment list, cannot distinguish a well-argued long-form review from a one-line emoji reaction; both contribute equally to the summary.

Our algorithm addresses these issues with a five-stage pipeline whose computed weights are then **fed into the LLM** to influence the summary it generates, not merely used for ranked display.

---

## 2. Algorithm Pipeline

The pipeline runs across two layers:

$$
\underbrace{\mathcal{C} \xrightarrow{\text{filter}} \xrightarrow{\text{dedup}} \xrightarrow{\text{score}} \mathcal{S}}_{\text{Backend}}
\xrightarrow{\text{LLM with } \mathcal{S}}
\underbrace{\xrightarrow{\text{rank}} \xrightarrow{\text{select}} \mathcal{G}}_{\text{Frontend}}
$$

| Stage | Layer | Purpose |
|---|---|---|
| ① Filtering | both | Remove blacklisted patterns (marketing, UI text, very short comments) |
| ② Deduplication | both | Merge near-identical comments, keeping the highest-information variant |
| ③ Site classification + temporal-confidence assessment | frontend | Determine the temporal-confidence weight $\alpha \in [0,1]$ that scales the time-aware factors; for whitelisted sites $\alpha$ is fixed binary, for `generic` sites it is computed from the observed timestamp distribution |
| ④ Scoring | both | Assign each comment a scalar importance |
| ⑤ Diverse selection | frontend | Choose 2 final comments enforcing tone opposition + text diversity |
| ⑥ LLM anchoring | backend | Feed top-K scored comments to the summary / aggregator agents |

Stages ① ② ④ are computed twice (once on backend before LLM invocation, once on frontend after the LLM response), with the backend version omitting time-dependent factors.

---

## 3. Stage ①: Pattern Filtering

Each comment $c_i$ is rejected if its text matches any of the following patterns:

| Pattern | Description |
|---|---|
| `len(text) < 8` | Below information threshold |
| Marketing keywords | e.g., "download now", "official editor", "available now" |
| Announcement openers | "introducing X", "announcing Y", "our new product" |
| Social UI fragments | "translated from", "show original", "Promoted" |
| Engagement count rows | trailing numeric tokens that look like "5 12 47" |
| Price tags | "$X/mo" subscription patterns |

Filtering is implemented as a disjunction: $\text{reject}(c_i) = \bigvee_k \text{pattern}_k(c_i)$.

---

## 4. Stage ②: Near-Duplicate Deduplication

Two comments $c_a, c_b$ are considered duplicates if any of the following hold:

1. $\text{normalize}(c_a) = \text{normalize}(c_b)$ (exact match after whitespace and quote stripping)
2. $\min(\text{len}(c_a), \text{len}(c_b)) \geq 48$ and one is a substring of the other
3. $\min(\text{len}(c_a), \text{len}(c_b)) \geq 30$ and $J(c_a, c_b) \geq 0.9$

where $J$ is the asymmetric Jaccard similarity defined on token sets:

$$
J(A, B) = \frac{|T(A) \cap T(B)|}{\min(|T(A)|, |T(B)|)}
$$

The use of $\min$ rather than $|T(A) \cup T(B)|$ in the denominator allows the algorithm to detect a short comment "embedded" in a longer one. The 30-character floor prevents short comments from being unfairly absorbed.

When duplicates are found, the retained comment is selected by the priority $(\text{likes}, \text{richness}, -\text{length})$, where richness is:

$$
R(c) = 3 \cdot \mathbb{1}_{\text{has author}} + 2 \cdot \mathbb{1}_{\text{has timestamp}} + \mathbb{1}_{\text{likes} > 0} + \min(2, \lfloor \text{len}/120 \rfloor)
$$

---

## 5. Stage ③: Site Classification & Temporal Confidence

The page URL is classified into one of three types, which determines how the **temporal-confidence weight** $\alpha \in [0, 1]$ in stage ④ is set:

| Type | Hosts matched | $\alpha$ source | Justification |
|---|---|---|---|
| `discussion` | Video: `youtube.com`, `bilibili.com`, `tiktok.com`, `vimeo.com` · News comment sections: `cnn.com`, `bbc.com`, `nytimes.com`, `theguardian.com`, `abc.net.au` · Forums/social: `reddit.com`, `twitter.com`, `x.com`, `news.ycombinator.com`, `lobste.rs`, `mastodon.social` | Binary: $\alpha = 1$ if $N \geq 30$ else $0$ | Time-streamed discussions; comments have reliable timestamps; recency and burst patterns are meaningful. Legacy binary heuristic is preserved on whitelisted hosts to avoid perturbing known-good behavior. |
| `reviews` | E-commerce: `amazon.*` (any TLD), `booking.com`, `bestbuy.com`, `jbhifi.com.au` · Aggregators: `yelp.com`, `tripadvisor.*`, `trustpilot.com` · Path-matched: `google.*` under `/maps` | Forced to $\alpha = 0$ | Evergreen content; a 3-year-old review carries the same value as a recent one. |
| `generic` | Any unmatched site | **Computed from observed timestamps** (see §6.2) | Capability is detected at runtime so unknown sites with rich timestamps no longer have their time signal silently discarded. |

Classification is performed by `detectSiteType` using both hostname and URL path matching. Path matching is used for sites where reviews live under specific routes (e.g., Google Reviews under `/maps`).

The classification determines the value of $\alpha$ used by the unified scoring formula in stage ④.

---

## 6. Stage ④: Comment Scoring

The score $S(c)$ is given by a single unified formula whose time-aware terms are scaled by a temporal-confidence weight $\alpha$.

### 6.1 Unified Formula

$$
\boxed{\;S(c) = Q(c)\,\big(1 + L(c)\big)\,\big[1 + \alpha\,D(c)\big]\,\big(\Delta(c) + 2\big)^{-\alpha\gamma}\;}
\tag{1}
$$

Two limiting cases recover the previous two-formula system:

| $\alpha$ | Reduces to | Equivalent to |
|---|---|---|
| $1$ | $Q(c)(1+L(c))(1+D(c))\,T(c)$ | Legacy burst formula |
| $0$ | $Q(c)(1+L(c)) \cdot 1 \cdot 1 = Q(c)(1+L(c))$ | Legacy non-burst formula |
| $\in(0,1)$ | Smoothly attenuates the density bonus and the decay exponent | Used on `generic` sites whose timestamp signal is partially trustworthy |

This reformulation removes the previous limitation that **"`generic` sites are forced to non-burst regardless of timestamp quality"** (former §12, now resolved): when a `generic` site exposes well-spread, well-covered timestamps, $\alpha \to 1$ and burst-style scoring is enabled automatically without requiring a hostname whitelist update.

### 6.2 Temporal Confidence $\alpha$

For `discussion` and `reviews` sites $\alpha$ is fixed (see §5). For `generic` sites it is computed from the observed timestamp distribution as a product of three sub-factors:

$$
\alpha = \alpha_{\text{cov}}^{\,\text{gated}} \cdot \alpha_{\text{spread}} \cdot \alpha_{\text{size}}
\tag{2}
$$

| Sub-factor | Definition | Intuition |
|---|---|---|
| $\alpha_{\text{cov}}^{\,\text{gated}}$ | $\dfrac{\lvert\{c : t(c) \neq \emptyset\}\rvert}{N}$ if $\geq 0.6$, else $0$ | Coverage: a sparse-time page never hijacks the time term. The hard gate at $0.6$ prevents a tiny set of timestamped comments from driving the entire ranking. |
| $\alpha_{\text{spread}}$ | $\min\!\left(1,\; \dfrac{\mathrm{IQR}_{\text{days}}(\{t(c)\})}{7}\right)$, with $\mathrm{IQR}_{\text{days}} = 0$ when fewer than 4 timestamps parsed | Spread: when comments cluster within a window narrower than a week, every comment sees the same density and decay value, so the time term cannot differentiate. Saturates at $\geq 7$ days IQR. The minimum-4 sample guard avoids computing a quartile spread from one or two points (which would produce a noise-driven $\alpha$). |
| $\alpha_{\text{size}}$ | $\sigma\!\big((N - 30) / 8\big)$ where $\sigma$ is the logistic sigmoid | Size: soft replacement for the legacy $N \geq 30$ hard threshold. $N=30 \Rightarrow 0.5$; $N=22 \Rightarrow 0.27$; $N=38 \Rightarrow 0.73$. |

Empirical $\alpha$ values on production fixtures (verified post-implementation):

| Page | $N$ | cov | IQR (days) | spread | size | $\alpha$ | Mode |
|---|---|---|---|---|---|---|---|
| YouTube discussion | 80 | 1.00 | 90.0 | 1.00 | 1.00 | $1.00$ | full burst |
| Bilibili tight thread | 200 | 1.00 | 0.4 | 0.05 | 1.00 | $0.05$ | effectively off |
| Generic blog (rich time) | 100 | 1.00 | 2189.7 | 1.00 | 1.00 | $1.00$ | full burst (NEW) |
| Generic + 50% time coverage | 50 | 0.50 | 123.0 | 1.00 | 0.08 | $0.00$ | off (cov gate) |
| Reviews / no timestamps | 9 | 0.00 | 0.0 | 0.00 | 0.07 | $0.00$ | off |

### 6.3 Factor Definitions

#### 6.3.1 Quality Base $Q$

$$
Q(c) = \max\!\left(0.03,\;\; 0.50 \cdot \ell(c) + 0.15 \cdot s + 0.20 + B(c) - P(c)\right)
\tag{3}
$$

where:
- $\ell(c) = \min(1, |c| / 260)$ is the length saturation, with $|c|$ in characters;
- $s \in [0, 1]$ is a **page-level** positivity score from the LLM's aggregate sentiment, defaulting to $0.5$ when unavailable;
- $B(c) \in [-0.20, +0.25]$ is the authenticity boost (Section 6.4);
- $P(c) \in [0, 0.95]$ is the text quality penalty (Section 6.5);
- $0.03$ is a hard lower bound preventing the score from being driven to zero.

#### 6.3.2 Likes Weight $L$

$$
L(c) = \log_{10}(\text{likes}(c) + 1)
\tag{4}
$$

The logarithmic transformation prevents heavy-tailed engagement distributions from being dominated by a single super-popular comment.

#### 6.3.3 Density Weight $D$

$$
D(c) = \begin{cases}
\log_{10}(N_{\pm 24h}(c) + 1) & \alpha > 0 \text{ and } t(c) \neq \emptyset \\
0 & \text{otherwise}
\end{cases}
\tag{5}
$$

where $N_{\pm 24h}(c)$ is the number of comments whose timestamps fall within $\pm 24$ hours of $t(c)$. The density is gated by $\alpha > 0$ at the call site and **further attenuated by multiplying with $\alpha$** in equation (1). When $\alpha = 0$ the term $(1 + \alpha\,D(c)) = 1$ regardless of $D$, making the gate functionally equivalent.

#### 6.3.4 Time Decay $T_\alpha$

The legacy $T(c) = (\Delta + 2)^{-\gamma}$ is replaced by an $\alpha$-weighted form folded directly into equation (1):

$$
T_\alpha(c) = (\Delta(c) + 2)^{-\alpha\gamma}
\tag{6}
$$

with $\gamma = 1.2$ (the "gravity" exponent, following the HackerNews ranking formula). When $\alpha = 0$ the exponent is $0$, so $T_\alpha \equiv 1$ and decay is disabled smoothly. When $\alpha = 1$ this is identical to the legacy decay factor.

### 6.4 Authenticity Boost $B$

A handcrafted heuristic that detects features of human-written prose:

$$
B(c) = \mathrm{clamp}_{[-0.20, +0.25]}\!\left(\sum_k b_k \cdot \mathbb{1}_{f_k(c)}\right)
$$

| Feature $f_k$ | Boost $b_k$ |
|---|---|
| Word count $\geq 8$ | $+0.08$ |
| Word count $\geq 15$ | $+0.06$ (additional) |
| Contains sentence punctuation `[.!?。！？]` | $+0.08$ |
| Contains comma-like punctuation `[,，:：;；]` | $+0.04$ |
| Begins with first-person/colloquial token (`I`, `we`, `personally`, etc.) | $+0.08$ |
| Matches marketing/social/announcement pattern | $-0.20$ |

### 6.5 Text Quality Penalty $P$

A handcrafted penalty for non-natural-prose patterns:

$$
P(c) = \min\!\left(0.95,\; \sum_k p_k \cdot \mathbb{1}_{g_k(c)}\right)
$$

| Feature $g_k$ | Penalty $p_k$ |
|---|---|
| $\text{len}(c) > 320$ | $+0.08$ |
| $\text{len}(c) > 500$ | $+0.12$ |
| $\text{len}(c) > 700$ | $+0.15$ |
| Per matched promotional word (20+ in dictionary) | $+0.12$ each |
| Per matched UI fragment (e.g., "translated from") | $+0.18$ each |
| Matches marketing copy pattern | $+0.55$ |
| Matches social card pattern | $+0.55$ |
| Matches announcement pattern | $+0.65$ |
| Contains "from/via DOMAIN" pattern | $+0.20$ |
| Trailing engagement-count row | $+0.20$ |

---

## 7. Stage ⑤: Diverse Top-2 Selection

After all comments are scored and sorted, the algorithm selects two final comments using a three-pass procedure.

### 7.1 Pass 1: Tone-Aware Diverse Selection

Let $c_1$ be the highest-scored comment. The second comment $c_2$ is chosen to maximise the lexicographic key:

$$
(\text{Opp}(c_2, c_1),\; S(c_2))
$$

subject to constraints:
- $S(c_2) \geq \rho(N) \cdot S(c_1)$ (quality floor)
- $\text{tone}(c_2) \neq \text{tone}(c_1)$
- $c_2$ is not a near-duplicate of $c_1$

The opposition function $\text{Opp}(\text{target}, \text{base})$ assigns higher values to more "opposite" tone pairs. Rows are the **base** tone (the tone of the already-selected $c_1$); columns are the **candidate target** tone:

| base ↓ \ target → | positive | negative | mixed | neutral |
|---|---|---|---|---|
| **positive** | 0 | **3** (polar) | 2 | 1 |
| **negative** | **3** (polar) | 0 | 2 | 1 |
| **mixed** | **3** | **3** | 0 | 1 |
| **neutral** | **3** | **3** | 2 | 0 |

Two edge cases handled outside the matrix: if either tone is missing (`null`), opposition is treated as 1 (not blocking but not preferred); identical tones return 0 (and are filtered out before the matrix is consulted).

### 7.2 Adaptive Quality Floor $\rho(N)$

$$
\rho(N) = \begin{cases}
0.40 & N \leq 10 \\
0.40 - 0.25 \cdot \dfrac{N - 10}{20} & 10 < N < 30 \\
0.15 & N \geq 30
\end{cases}
\tag{7}
$$

The piecewise-linear schedule trades off two pressures: small comment pools demand a strict quality floor (to prevent one low-quality minority comment from being elevated), while large pools with heavy-tailed engagement need a permissive floor (otherwise no minority-tone comment can pass).

### 7.3 Pass 2 / Pass 3 Fallbacks

If Pass 1 finds no candidate satisfying all constraints, Pass 2 drops the tone constraint while keeping text diversity. Pass 3 fills any remaining slots arbitrarily by score order, guaranteeing that exactly two comments are returned.

---

## 8. LLM Anchoring (How Weights Affect the Summary)

This is the critical novelty of the present design: **comment importance scores influence the natural-language summary generated by the LLM**, not just the visible ranking.

### 8.1 Backend Pre-Scoring

Before invoking any LLM agent, the backend computes:

$$
S^{\text{pre}}(c) = Q(c) \cdot (1 + L(c)) \quad \forall c \in \mathcal{C}
$$

This is equation (1) with $\alpha = 0$ (so the time terms collapse to $1$) and $s = 0.5$ (since LLM sentiment is not yet available). Time-dependent factors are omitted because (a) the relative ranking is preserved and (b) consistent timestamps cannot be guaranteed across all platforms at this stage.

### 8.2 Adaptive Top-K Selection

A subset $\mathcal{K} \subset \mathcal{C}$ of size $K$ is selected:

$$
K = \min\left(10,\; \left\lceil \frac{N}{3} \right\rceil\right), \qquad K \geq 1
\tag{8}
$$

The cap of 10 prevents prompt bloat; the $\lceil N/3 \rceil$ rule ensures small pools still receive enough representative samples.

| $N$ | $K$ | Empirical example |
|---|---|---|
| 12 | 4 | Amazon product page |
| 30 | 10 | Mid-traffic discussion |
| 49 | 10 | Reddit help thread (capped) |
| 100 | 10 | High-engagement YouTube video |

### 8.3 Prompt Restructuring

For the basic-mode summary agent, comments are partitioned into two groups in the prompt. The schematic structure is:

```
HIGH-IMPORTANCE COMMENTS (top K most representative — anchor your summary on these):
- <comment text>
- <comment text>

OTHER COMMENTS (additional context — use sparingly):
- <comment text>
- <comment text>
```

The system prompt explicitly instructs:

> Anchor your summary on the HIGH-IMPORTANCE group. Use the OTHER group only to confirm patterns or fill in nuance — do not let a low-importance comment drive the headline.

For the deep-mode aggregator, a parallel mechanism injects $\mathcal{K}$ as `KEY_COMMENTS`, used as anchor points alongside the structured outputs of the topic / sentiment / context agents.

#### 8.3.1 Concrete Example

To make the structure concrete, the following is the actual prompt body sent to the LLM for the Amazon UGREEN charger page ($N=12$, $K=4$). Comment texts are reproduced verbatim from the scraper output:

```
Platform: amazon_reviews
Page title: https://www.amazon.com.au/UGREEN-Magnetic-Compatible-...
Comment count: 12

HIGH-IMPORTANCE COMMENTS (top 4 most representative — anchor your summary on these):
- Works, but note that you do need a 45W power source. Without reading the instructions
  I plugged it into a 25W power source and only the phone charger worked. Once I plugged
  into a power source of at least 45W then phone and ear pod charger worked, as well as
  an Apple Watch charger that I purchased that plugged into the side USB 3 port. I like
  uGreen products - reliable, good quality, and reasonably priced. Not had anything I've
  purchased from them be a flop.
- Works well and looks great. Keep in mind you'll need to purchase a 45W charger
  separately, but it does come with a USBC cable. No issues with a Pixel 10
- This foldable magnetic charger is small and compact, perfect for the office or when
  travelling. The magnetic feature is quite secure and due to the Qi2 feature it charges
  my phone in no time. It comes in a beautiful blue colour and you can charge your air
  pods on it as well. The only reason why I took off one star is because you can'y
  charge an Apple watch on it. I would have really appreciated that addition.
- I'm giving this 5 stars because Amazon's return policy is fantastic. The actual
  product broke after 2 months of use. The Qi2 charger failed and wouldn't charge but
  I could still utilise the airpods charger.

OTHER COMMENTS (additional context — use sparingly):
- The UGREEN 25W MagFlow MagSafe Charger is a fantastic accessory. It delivers fast,
  consistent charging with a strong magnetic hold...
- It worked well for 3 weeks but then one day it completely stopped working so returned
  it. It's also difficult to charge...
- I've been using the Samsung Galaxy S25 for a week now, and I am thoroughly impressed...
- Coming from a Galaxy S23, I'm quite disappointed in the cameras...
- (4 additional comments omitted for brevity)

Return only the detail summary text with no label/prefix/header of any kind.
```

The `<comment text>` placeholders in §8.3 correspond to the literal verbatim comment bodies shown above; the `...` ellipses appearing in the doc are documentation conventions only and are **not** transmitted to the LLM. Each entry is a single dash followed by the unmodified comment text from the scraping pipeline (after deduplication and sanitisation).

##### Resulting LLM Output

Given the prompt above, the LLM (basic_summary_agent backed by Qwen-via-DashScope) produced:

> "The UGREEN Qi2 charger is praised for its fast charging speed, strong magnetic hold, and compact travel design. However, users note that a separate 45W power adapter is required for full performance, and some report reliability issues where the device fails after short-term use."

Note that the summary's substantive content — the **45W adapter requirement**, the **reliability concern**, the **strong magnetic hold** — corresponds to claims found primarily in the four HIGH-IMPORTANCE comments. The OTHER comments serve as background corroboration but do not introduce new themes into the synthesis. This is the intended behaviour: the LLM is anchored on the algorithmically-elevated voices.

#### 8.3.2 Deep-Mode Equivalent

For deep mode, the aggregator prompt receives top-$K$ as a separate `KEY_COMMENTS` field rather than as a partition of the comment list, because the aggregator does not directly see the raw comments (it operates on the structured outputs of upstream agents). The injected segment looks like:

```
KEY_COMMENTS (top representative voices to anchor your synthesis on):
- <comment 1 verbatim>
- <comment 2 verbatim>
- ...
```

with the system prompt instructing:

> Use them as concrete anchors so your synthesis reflects what real high-signal voices in the discussion actually said. Do not quote them verbatim; do not list them; instead let their substance shape which themes you emphasise.

### 8.4 Scope of Influence

| Agent | Receives weighted input? | Reason |
|---|---|---|
| `basic_summary_agent` | ✅ Yes | Generates the summary directly |
| `aggregator` (deep mode) | ✅ Yes | Generates the final synthesis |
| `topic_sentiment_agent` | ❌ No | Must report **objective** distribution |
| `context_profile_agent` | ❌ No | Independent inference |

The sentiment agent is deliberately excluded: weighting its input would distort the distribution, replacing "30% of comments are negative" with "5% of *weighted* opinion is negative", which misrepresents reality to the user.

### 8.5 Empirical Effect

Below are observed differences before and after introducing the score-anchoring mechanism, on the same input data:

#### Example 1: Reddit help thread ($N=49$, $K=10$)

| Version | Generated Summary |
|---|---|
| Without anchoring | Generic boilerplate about discussions and recommendations |
| **With anchoring** | "Windows 11 is a significant memory hog, making 8GB insufficient for modern gaming and heavy multitasking. Most users recommend upgrading to at least 16GB or **switching to Linux** to reduce resource consumption." |

The phrase "switching to Linux" originates from a single comment (`likes=112`, "sign a blood pact with the penguin") that ranks within the top-10 by $S^{\text{pre}}$ but would be statistically dominated by the dozens of unrelated short comments without weighting. Anchoring elevates this minority but high-information voice into the synthesis.

#### Example 2: Amazon product page ($N=12$, $K=4$)

| Version | Generated Summary |
|---|---|
| Without anchoring | Generic praise of the product |
| **With anchoring** | "The UGREEN Qi2 charger is praised for its fast charging speed, strong magnetic hold, and compact travel design. However, users note that **a separate 45W power adapter is required** for full performance, and some report **reliability issues where the device fails after short-term use**." |

The summary now reflects two specific and actionable warnings ("45W adapter required", "fails after short-term use") that appear in the top-K comments but are only present in $\sim 2$ of 12 comments overall. Without anchoring, these specifics are smoothed away.

#### Example 3: Booking high-rating hotel ($N=10$, $K=4$)

The single negative comment ("Noise from upstairs in evening") is included in $\mathcal{K}$ thanks to its substantial length and detail, despite low likes. The summary therefore acknowledges the noise issue rather than producing the unqualified "everyone loved it" tone that the 89% positive distribution would otherwise suggest.

### 8.6 Weighted Headline Sentiment

`rankAndExtractGoldenComments` returns an auxiliary scalar `weightedSentimentScore` on the 1–5 scale, computed by aggregating per-comment tones using the same $S(c)$ from equation (1) as weights. This is **separate** from §8.4's input-side anchoring: the sentiment agent itself still receives an unweighted comment list (so the agent's per-comment tone labels remain objective), and the displayed distribution bars are computed from those raw labels. Only the single headline number on the popup gauge is weighted.

Let $v(\text{tone})$ map an LLM tone label to a 5-point scale:

| tone | $v$ | Rationale |
|---|---|---|
| `positive` | 5 | Polar positive |
| `neutral` | 3 | Pivot |
| `mixed` | 3 | Pivot (mixed = ambivalent, sits at the neutral midpoint rather than skewing either way) |
| `negative` | 1 | Polar negative |

Then, restricting to comments with both a labelled tone and a usable weight $S(c) > 0$:

$$
\widehat{V} = \frac{\sum_{c \in \mathcal{C}^*} S(c) \cdot v(\text{tone}(c))}{\sum_{c \in \mathcal{C}^*} S(c)}, \qquad \mathcal{C}^* = \{c : \text{tone}(c) \in \text{TONE\_VALUES} \land S(c) > 0\}
\tag{9}
$$

If $\mathcal{C}^*$ is empty, $\widehat{V}$ is `null` and the popup falls back to deriving the headline number from the raw distribution (the same way the bars are computed).

**Why weight only this number?** The distribution ("30% positive · 60% neutral · 10% negative") is a population-level statistic that the user reads as a proxy for "what fraction of people felt X". Weighting it would replace that interpretation with "what fraction of *high-signal opinion* felt X", which is harder to reason about and easier to misread. The single headline gauge, by contrast, is meant to communicate "what's the overall takeaway?" — and that's exactly where amplifying high-signal voices (a well-argued long-form review over a one-word "meh") is the right behaviour. Splitting the two surfaces lets each carry the interpretation that matches its job.

This also follows the same principle as §8.4: weighting flows in only at points where it produces an answer the user wants ("anchor the summary on representative voices"; "let the headline reflect substantive opinion"), and never at points where it would distort an objective statistic.

---

## 9. Display-Layer Normalization

The raw score $S(c)$ varies by orders of magnitude between pages because of the time decay factor $T(c)$. To preserve cross-page interpretability, the displayed *Impact Score* is normalized:

$$
\text{Impact}_{\text{display}}(c) = \mathrm{round}\!\left(100 \cdot \frac{S(c)}{\max_{c' \in \mathcal{G}} S(c')}\right)
\tag{10}
$$

This guarantees that the top-ranked Golden Comment always shows 100, with the second's value indicating its relative strength.

---

## 10. Parameter Reference

| Symbol | Default | Meaning |
|---|---|---|
| $\ell_{\max}$ | 260 | Length saturation threshold (characters) |
| $w_\ell$ | 0.50 | Coefficient of $\ell$ in $Q$ |
| $w_s$ | 0.15 | Coefficient of $s$ in $Q$ |
| $w_0$ | 0.20 | Constant baseline in $Q$ |
| $Q_{\min}$ | 0.03 | Lower bound of $Q$ |
| $\gamma$ | 1.2 | Decay exponent for $T_\alpha$ |
| Window | 24 h | Density computation window |
| $N_{\text{burst}}$ | 30 | Threshold $N$ on `discussion` sites (binary $\alpha$); also the sigmoid centre for `generic` $\alpha_{\text{size}}$ |
| $\alpha_{\text{cov}}^{\text{floor}}$ | 0.60 | Coverage gate: below this fraction of timestamped comments, $\alpha_{\text{cov}}^{\,\text{gated}}$ is forced to $0$ |
| $\text{IQR}_{\text{ref}}$ | 7 days | Reference IQR at which $\alpha_{\text{spread}}$ saturates to $1$ |
| $\beta_{\text{size}}$ | 8 | Steepness of the $\alpha_{\text{size}}$ sigmoid (lower → sharper transition near $N_{\text{burst}}$) |
| $\alpha_{\text{enable}}$ | 0.50 | Threshold above which a `generic` page is reported as `burst enabled` (purely for telemetry; the formula itself is continuous) |
| Tiebreak length | 140 | Preferred comment length for tie-breaking |
| $\rho_{\max}$ | 0.40 | Upper bound of quality floor ratio |
| $\rho_{\min}$ | 0.15 | Lower bound of quality floor ratio |
| $K_{\max}$ | 10 | Cap on top-K size |
| $J_{\text{thr}}$ | 0.9 | Jaccard similarity threshold |
| `TONE_VALUES` | $\{$positive$:5,\,$neutral$:3,\,$mixed$:3,\,$negative$:1\}$ | 5-point scale used to compute weighted headline sentiment $\widehat{V}$ (§8.6). `mixed` shares the neutral pivot; comments whose tone falls outside this set are excluded from $\widehat{V}$. |

---

## 11. Design Principles

1. **Separation of scoring and selection.** Per-comment scoring uses a continuous, single formula. Final pair selection uses discrete rules. Mixing both into one objective harms interpretability.
2. **Site-type-aware time factors with data-driven fallback.** Time decay is meaningful only where comments are time-streamed; for evergreen reviews, including time would actively distort selection. For unknown (`generic`) sites, capability is detected at runtime via the temporal-confidence weight $\alpha$ instead of relying on a hostname whitelist, so a well-timestamped unknown site is no longer silently downgraded.
3. **Adaptive thresholds.** Quality floor and top-K size scale with $N$ to handle both small samples and heavy-tailed distributions.
4. **Display normalization for interpretability.** Absolute score magnitude is platform-dependent; the user-facing scale is normalized to enable cross-page comparison.
5. **Algorithm-to-LLM influence, not the reverse.** The algorithm's importance scoring is precomputed and fed to the LLM as anchor points; this guarantees that the LLM's natural-language output is consistent with the algorithm's quantitative judgements.
6. **Objective sentiment preservation — surfaces matter.** Weighting flows in only at surfaces where it produces an answer the user wants: the LLM summary anchors on representative voices (§8.3), and the **headline 5-point sentiment gauge** $\widehat{V}$ (§8.6) is also weighted by $S(c)$ so a substantive long-form complaint pulls harder than a one-word reaction. The **distribution bars** ("30% positive · …") remain a faithful population-level proxy by reading directly from the unweighted per-comment tones produced by `topic_sentiment_agent`. Splitting the two surfaces is what lets each carry the interpretation that matches its job.

---

## 12. Limitations

- **`generic`-site $\alpha$ is bounded by upstream timestamp parsing quality.** The temporal-confidence weight $\alpha$ reflects the timestamp signal as observed *after* the scraper's normalisation pass. If a future platform path forgets to invoke `normalize_timestamp` on the backend, the frontend `toSafeTimestampMs` provides a defensive fallback (parsing `"X ago"` strings inline), but coverage on truly novel platforms still depends on the scraper exposing *some* timestamp string per comment.
- **Per-comment sentiment does not enter the score formula.** Single-comment tone is currently used only at selection time. Incorporating it into $Q$ could amplify minority voices but would couple the formula to LLM output reliability.
- **English-centric pattern matching.** The marketing / announcement / social-card detectors are largely English. Chinese marketing copy ("立即下载", "限时优惠") is not yet filtered.
- **No reply-tree feature.** A high-quality comment that triggers extended discussion is more representative than an isolated one of the same score, but reply structure is not currently a feature.
- **LLM tone-classification is sometimes too conservative on implicit critique.** A 5-star review whose body criticises a product (e.g., "5 stars because Amazon's return policy is great, but the product broke in 2 months") may be tagged positive, so the diversity-aware selection may not surface it. Mitigation requires improvements at the LLM-prompt layer rather than the ranking layer.
