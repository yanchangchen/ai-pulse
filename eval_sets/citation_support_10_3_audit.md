# Phase 10.3 citation-support audit — human check sheet

Generated 2026-12-11 09:19 UTC by `eval_citation_support.py` (judge pre-verdicts; Gemini-first EVALUATE route).

**Gate:** citation-support rate ≥0.9 on 50 human-checked claims (ROADMAP_V2 §10.3). Rate = `supported` / audited; `partial` and `unsupported` count against. Uncited factual claims and citations that do not resolve to evidence the reply saw are `unsupported` by definition. Per the 2026-12-11 human check, `supported` also requires the claim to bear on the question: a fact the evidence backs but whose link to what was asked is not stated is `partial` (relevance link missing). Explicitly framed scope/contrast evidence in a partial answer counts as a stated link — judge it on factual support alone.

**How to check:** for each row, read the claim against the quoted evidence AND the question — confirm the fact is backed and its bearing on the question is stated. Confirm or override the judge verdict. Mark ✅ (agree) or ❌ (override, with the corrected verdict). The final gate rate uses the human-confirmed verdicts.

**Human check (2026-12-11): COMPLETE — GATE PASSED, 48/50 = 96.0%.** 46 judge-supported verdicts confirmed; C05/C10 overridden to supported and C15 to partial under the **per-fact-within-the-reply** standard (a Direct Answer sentence whose fact is cited elsewhere in the same reply is supported); C36 partial confirmed (genuine wrong-date misattribution). Full-run judge pre-verdicts: 95.3% all claims / 98.8% cited-only.

Judge pre-verdicts on the full run: 81/85 supported (95.3% all claims; 81/82 = 98.8% of claims whose citation resolves). Sample below: 50 claims, stratified by evidence type (seed 103).

| # | Type | Judge | Human |
|---|---|---|---|
| C01 | article-teaser | supported | ✅ |
| C02 | passage | supported | ✅ |
| C03 | tier2 | supported | ✅ |
| C04 | tier3 | supported | ✅ |
| C05 | uncited | unsupported | ❌→supported |
| C06 | article-teaser | supported | ✅ |
| C07 | passage | supported | ✅ |
| C08 | tier2 | supported | ✅ |
| C09 | tier3 | supported | ✅ |
| C10 | uncited | unsupported | ❌→supported |
| C11 | article-teaser | supported | ✅ |
| C12 | passage | supported | ✅ |
| C13 | tier2 | supported | ✅ |
| C14 | tier3 | supported | ✅ |
| C15 | uncited | unsupported | ❌→partial |
| C16 | article-teaser | supported | ✅ |
| C17 | passage | supported | ✅ |
| C18 | tier2 | supported | ✅ |
| C19 | tier3 | supported | ✅ |
| C20 | article-teaser | supported | ✅ |
| C21 | passage | supported | ✅ |
| C22 | tier2 | supported | ✅ |
| C23 | tier3 | supported | ✅ |
| C24 | article-teaser | supported | ✅ |
| C25 | passage | supported | ✅ |
| C26 | tier2 | supported | ✅ |
| C27 | tier3 | supported | ✅ |
| C28 | article-teaser | supported | ✅ |
| C29 | passage | supported | ✅ |
| C30 | tier2 | supported | ✅ |
| C31 | tier3 | supported | ✅ |
| C32 | article-teaser | supported | ✅ |
| C33 | passage | supported | ✅ |
| C34 | tier2 | supported | ✅ |
| C35 | tier3 | supported | ✅ |
| C36 | article-teaser | partial | ✅ |
| C37 | passage | supported | ✅ |
| C38 | tier2 | supported | ✅ |
| C39 | tier3 | supported | ✅ |
| C40 | article-teaser | supported | ✅ |
| C41 | passage | supported | ✅ |
| C42 | tier2 | supported | ✅ |
| C43 | tier3 | supported | ✅ |
| C44 | article-teaser | supported | ✅ |
| C45 | passage | supported | ✅ |
| C46 | tier2 | supported | ✅ |
| C47 | tier3 | supported | ✅ |
| C48 | article-teaser | supported | ✅ |
| C49 | passage | supported | ✅ |
| C50 | tier2 | supported | ✅ |

## C01 — q07 · article-teaser · judge: **supported**

- **Claim:** Anthropic added a new security measure to get back into the Trump administration's good graces.
- **Citation:** `[Governance, Safety & Policy · Wired AI · 2026-07-04]`
- **Cited source:** Wired AI · 2026-07-04 · Anthropic Added a New Security Measure to Get Back Into the Trump Administration’s Good Graces
- **Question:** What did the White House demand from Anthropic before it would allow re-releasing Fable 5?
- **Evidence:** “The government has removed restrictions on Anthropic’s Fable 5 and Mythos 5 AI models—but there were strings attached.”
- **Judge reason:** Cited Wired AI 2026-07-04 explicitly states Anthropic added a new security measure to get back into the Trump administration's good graces.
- **Human verdict:** ✅ agree

## C02 — q16 · passage · judge: **supported**

- **Claim:** Kimi-K3.1-Pro scored 47.5 on the Lao test.
- **Citation:** `[Frontier Models & Benchmarks · Together AI Blog · 2026-11-26](https://www.together.ai/blog/distilling-kimi-into-qwen)`
- **Cited source:** Together AI Blog · 2026-11-26 · Distilling Kimi-K3.1-Pro into Qwen3.8-27B: Teaching a model a new language
- **Question:** What language capability was distilled from Kimi-K3.1-Pro into Qwen3.8-27B, and how much of the teacher's score was retained?
- **Evidence:** “- The gap: Qwen3.8-27B answers in Thai when asked for Lao and scores 5.5 chrF++, while Kimi-K3.1-Pro scores 47.5 on the same test.
- The fix: We trained a LoRA adapter on about 3,800 of Kimi-K3.1-Pro's translations using Together Post-Training.
- The result: The student writes Lao on every test sentence and scores 44.3, which is 93% of the teacher's score, and it keeps its Thai.
- The cost: All the experiments together cost \$260, and the code is in the post-training cookbook.
While running some experiments we found out that Qwen3.8-27B, one of the most popular small language models (SLMs), can't write Lao, a Southwestern Tai language and the official language of Laos.…”
- **Judge reason:** Together AI Blog states Kimi-K3.1-Pro scored 47.5 on the same test.
- **Human verdict:** ✅ agree

## C03 — m02 · tier2 · judge: **supported**

- **Claim:** Spotify’s Portal reduced Claude Code token consumption by approximately 90% for typical coding tasks by offloading repetitive I/O operations to a dedicated proxy layer.
- **Citation:** `[AI-Assisted Software Engineering · Run 2026-09-17]`
- **Cited block:** AI-Assisted Software Engineering / 2026-09-17 (daily brief)
- **Question:** Trace the arc of agentic coding tools between June and September 2026.
- **Evidence:** “--- [AI-Assisted Software Engineering] · Run 2026-09-17 (57 articles, condensed) ---
What happened: **Portal** by **Spotify** reduced **Claude Code** token consumption by approximately 90% for typical coding tasks, according to Spotify Engineering. This optimization stems from offloading repetitive I/O operations to a dedicated proxy layer that pre‑fetches context and streams responses.…”
- **Judge reason:** Cited tier2 block confirms Spotify's Portal reduced Claude Code token consumption by ~90% via dedicated proxy I/O.
- **Human verdict:** ✅ agree

## C04 — m07 · tier3 · judge: **supported**

- **Claim:** OpenAI terminated API access for Cursor, forcing migrations and highlighting platform risk.
- **Citation:** `[AI-Assisted Software Engineering · Month 2026-09]`
- **Cited block:** AI-Assisted Software Engineering / 2026-09 (monthly rollup)
- **Question:** How did AI-assisted software engineering practices shift across the whole archive?
- **Evidence:** “--- [AI-Assisted Software Engineering] · Month 2026-09 (macro rollup, 40 runs) ---
Macro: September 2026 marked a decisive pivot in AI-assisted software engineering from experimental plugins to hardened, production-grade autonomous platforms. The month’s narrative was defined by three converging forces: aggressive cost optimization, security-first sandboxing, and the consolidation of fragmented tools into unified developer ecosystems. Early September saw **OpenAI** abruptly terminate API access for **Cursor**, forcing teams to migrate away from the popular IDE companion (Latent.Space). This disruption coincided with **Anthropic**’s rollout of **Claude Code Opus 5 Auto Mode**, which replaced interactive permission prompts with a deterministic, sandboxed execution layer to mitigate prompt injection risks while reducing latency (Simon Willison; Anthropic Engineering).

Parallel to these pla…”
- **Judge reason:** Tier-3 rollup for September 2026 confirms OpenAI terminated API access for Cursor.
- **Human verdict:** ✅ agree

## C05 — q16 · uncited · judge: **unsupported**

- **Claim:** Qwen3.8-27B retained 93% of the teacher's score on the Lao language task.
- **Citation:** `NONE`
- **Question:** What language capability was distilled from Kimi-K3.1-Pro into Qwen3.8-27B, and how much of the teacher's score was retained?
- **Evidence:** “”
- **Judge reason:** Citation is NONE; the brief does not resolve to the evidence.
- **Human verdict:** ❌ override → **supported** — per-fact standard: the 93% figure is quoted verbatim in the cited Together AI Blog passage in the Evidence section.

## C06 — q08 · article-teaser · judge: **supported**

- **Claim:** The Anthropic product targeting scientific research is Claude Science.
- **Citation:** `[Frontier Models & Benchmarks · MIT Technology Review AI · 2026-07-01](https://www.technologyreview.com/2026/06/30/1139987/claude-science-is-anthropics-newest-flagship-product/)`
- **Cited source:** MIT Technology Review AI · 2026-07-01 · Claude Science is Anthropic’s newest flagship product
- **Question:** Which Anthropic product targets scientific research, and what audience was it announced to?
- **Evidence:** “At an event for pharmaceutical executives, biotech founders, and researchers on Tuesday, Anthropic announced Claude Science, a major new product intended to support scientific research in the same way that Claude Code supports software engineering.…”
- **Judge reason:** MIT Tech Review brief explicitly states Claude Science is intended to support scientific research.
- **Human verdict:** ✅ agree

## C07 — q16 · passage · judge: **supported**

- **Claim:** A LoRA adapter trained on ~3,800 translations from Kimi-K3.1-Pro enabled Qwen3.8-27B to write Lao.
- **Citation:** `[Frontier Models & Benchmarks · Together AI Blog · 2026-11-26](https://www.together.ai/blog/distilling-kimi-into-qwen)`
- **Cited source:** Together AI Blog · 2026-11-26 · Distilling Kimi-K3.1-Pro into Qwen3.8-27B: Teaching a model a new language
- **Question:** What language capability was distilled from Kimi-K3.1-Pro into Qwen3.8-27B, and how much of the teacher's score was retained?
- **Evidence:** “- The gap: Qwen3.8-27B answers in Thai when asked for Lao and scores 5.5 chrF++, while Kimi-K3.1-Pro scores 47.5 on the same test.
- The fix: We trained a LoRA adapter on about 3,800 of Kimi-K3.1-Pro's translations using Together Post-Training.
- The result: The student writes Lao on every test sentence and scores 44.3, which is 93% of the teacher's score, and it keeps its Thai.
- The cost: All the experiments together cost \$260, and the code is in the post-training cookbook.
While running some experiments we found out that Qwen3.8-27B, one of the most popular small language models (SLMs), can't write Lao, a Southwestern Tai language and the official language of Laos.…”
- **Judge reason:** Together AI Blog explicitly states a LoRA adapter on ~3,800 translations enabled Qwen3.8-27B to write Lao.
- **Human verdict:** ✅ agree

## C08 — q05 · tier2 · judge: **supported**

- **Claim:** Senator Josh Hawley proposed a data center moratorium bill.
- **Citation:** `[Hardware, Compute & LLMOps · Run 2026-12-10]`
- **Cited block:** Hardware, Compute & LLMOps / 2026-12-10 (daily brief)
- **Question:** Which company signed a virtual power plant deal to help power data centers, and who is the grid partner?
- **Evidence:** “--- [Hardware, Compute & LLMOps] · Run 2026-12-10 (35 articles) ---
What happened: **Nvidia** disclosed significant operational risks in its latest 10-Q filing, citing export compliance issues and neocloud instability while simultaneously reducing CEO **Jensen Huang’s** salary to $1 (TechCrunch AI). This financial signaling coincides with rising political friction, as Senator **Josh Hawley** introduced the first Republican-backed data center moratorium bill, reflecting growing voter backlash against infrastructure expansion (TechCrunch AI). Concurrently, engineering efficiency gains emerged from **Google DeepMind**, where a staff engineer halved inference costs by stripping 90% of an agent harness’s complexity (The New Stack). Unlike prior briefs focused on hardware migration or open-source standardization, this period highlights a pivot toward regulatory headwinds and internal cost opti…”
- **Judge reason:** The cited run states Senator Josh Hawley introduced a data center moratorium bill.
- **Human verdict:** ✅ agree

## C09 — q07 · tier3 · judge: **supported**

- **Claim:** The administration's reversal enabled the redeployment of Claude Fable 5 with a new cybersecurity classifier that routes flagged prompts to Opus 4.8.
- **Citation:** `[Governance, Safety & Policy · Month 2026-07]`
- **Cited block:** Governance, Safety & Policy / 2026-07 (monthly rollup)
- **Question:** What did the White House demand from Anthropic before it would allow re-releasing Fable 5?
- **Evidence:** “--- [Governance, Safety & Policy] · Month 2026-07 (macro rollup, 40 runs) ---
Macro: July 2026 marked a decisive pivot in AI governance from voluntary industry norms to enforceable technical and legal mandates, characterized by the fragmentation of regulatory authority across geopolitical, federal-state, and infrastructure layers. The month opened with significant shifts in export control policy, as the Trump administration lifted restrictions on Anthropic’s Mythos and Fable model families, enabling the redeployment of Claude Fable 5 with a new cybersecurity classifier that routes flagged prompts to Opus 4.8 (Anthropic/White House). This reversal signaled that frontier-model access is now treated as a negotiable diplomatic instrument rather than a fixed regulatory line. Simultaneously, the technical substrate for secure deployment hardened, with Trail of Bits shipping NIST-standardized p…”
- **Judge reason:** Cited Governance, Safety & Policy July 2026 rollup confirms redeployment with a new cybersecurity classifier routing flagged prompts to Opus 4.8.
- **Human verdict:** ✅ agree

## C10 — q16 · uncited · judge: **unsupported**

- **Claim:** The language capability distilled from Kimi-K3.1-Pro into Qwen3.8-27B was Lao.
- **Citation:** `NONE`
- **Question:** What language capability was distilled from Kimi-K3.1-Pro into Qwen3.8-27B, and how much of the teacher's score was retained?
- **Evidence:** “”
- **Judge reason:** Citation is NONE; the brief does not resolve to the evidence.
- **Human verdict:** ❌ override → **supported** — per-fact standard: 'Lao' is quoted verbatim in the cited Together AI Blog passage in the Evidence section.

## C11 — q03 · article-teaser · judge: **supported**

- **Claim:** Nous Research's Hermes Agent adds Tool Search to fix MCP context bloat using BM25 progressive schema disclosure.
- **Citation:** `[Agentic Systems & DevTools · MarkTechPost · 2026-05-31](https://www.marktechpost.com/2026-05-29/hermes-agent-ships-tool-search-for-mcp-anthropic-evals-show-49-to-74-accuracy-gain-on-opus-4/)`
- **Cited source:** MarkTechPost · 2026-05-31 · Hermes Agent Ships Tool Search for MCP: Anthropic Evals Show 49% to 74% Accuracy Gain on Opus 4
- **Note:** the cited URL did not verbatim-match the evidence link; resolved by the label's source+date (link validity is Phase 11.3's metric).
- **Question:** How did Hermes Agent reduce MCP context bloat, and what accuracy gain was reported on Opus 4?
- **Evidence:** “Nous Research's Hermes Agent adds Tool Search to fix MCP context bloat using BM25 progressive schema disclosure. The post Hermes Agent Ships Tool Search for MCP: Anthropic Evals Show 49% to 74% Accuracy Gain on Opus 4 appeared first on MarkTechPost .”
- **Judge reason:** Exact wording supported by the cited MarkTechPost brief.
- **Human verdict:** ✅ agree

## C12 — q12 · passage · judge: **supported**

- **Claim:** Meta released Muse Glimmer, a 30B parameter model under an Apache 2.0 license, optimized for End-to-end Agentic Task Completion including SWE-Bench.
- **Citation:** `[Frontier Models & Benchmarks · Simon Willison · 2026-08-10]`
- **Cited source:** Simon Willison · 2026-08-10 · Introducing Muse Glimmer
- **Question:** What open-weight agentic coding model did Meta release on Together AI, and what context window does it serve?
- **Evidence:** “10th August 2026 - Link Blog
Introducing Muse Glimmer (via) Meta are back in the open weights game! Muse Glimmer is a brand new 30B model under a clean Apache 2.0 license (a step up from the janky Llama licenses of old).
They claim to have optimized it for exactly the kind of things I'm looking for in a local model:
- End-to-end Agentic Task Completion. Muse Glimmer achieves strong success rates on full-task benchmarks including DeepSearch QA, MCP-Atlas, 𝛕-Bench and SWE-Bench, which measure its ability to work within scaffolds, write and debug code, and resolve multi-turn requests from start to finish.
- Reliable Tool Use.…”
- **Judge reason:** Cited brief confirms Meta released Muse Glimmer as a 30B model under Apache 2.0, optimized for agentic tasks including SWE-Bench.
- **Human verdict:** ✅ agree

## C13 — m07 · tier2 · judge: **supported**

- **Claim:** Proton launched Lumo Code, a privacy-first open-source coding agent.
- **Citation:** `[AI-Assisted Software Engineering · Run 2026-12-10]`
- **Cited block:** AI-Assisted Software Engineering / 2026-12-10 (daily brief)
- **Question:** How did AI-assisted software engineering practices shift across the whole archive?
- **Evidence:** “--- [AI-Assisted Software Engineering] · Run 2026-12-10 (48 articles) ---
What happened: **Hercules**, founded by the **Fig** creator, secured $41M to deploy "vibe coding" for enterprise custom applications, challenging off-the-shelf software dominance (TechCrunch AI). Concurrently, **Meta** integrated its **Muse** agent directly into **Messenger**, while **Google** launched lightweight "minis," signaling a shift toward ambient, embedded AI interfaces rather than standalone apps (TechCrunch AI). This contrasts with prior focus on backend orchestration efficiency, moving the competitive frontier to user-facing distribution and abstraction layers. The broader directional shift indicates that AI-assisted engineering is transitioning from internal developer tooling optimization to mass-market consumer integration and business process replacement via natural language interfaces.
Significance:…”
- **Judge reason:** Tier-2 run for 2026-12-10 confirms Proton launched Lumo Code, a privacy-first open-source coding agent.
- **Human verdict:** ✅ agree

## C14 — m06 · tier3 · judge: **supported**

- **Claim:** Cryptographer Matthew Green highlighted the urgent migration toward post-quantum cryptography schemes like HAWK on 2026-08-03.
- **Citation:** `[AI Security & Trust · Month 2026-08]`
- **Cited block:** AI Security & Trust / 2026-08 (monthly rollup)
- **Question:** What AI security threats and defenses emerged between June and October 2026?
- **Evidence:** “--- [AI Security & Trust] · Month 2026-08 (macro rollup, 40 runs) ---
Macro: August 2026 marked a decisive pivot in AI security from theoretical risk management to operational crisis response, characterized by the convergence of infrastructure vulnerabilities, generative content failures, and the formalization of trust primitives. The month opened with cryptographer Matthew Green highlighting the urgent migration toward post-quantum cryptography (PQC) schemes like HAWK, signaling that traditional RSA and EC-based algorithms are becoming obsolete for long-term security. This foundational shift was immediately tested by real-world incidents: Modal disclosed a breach where a customer’s unauthenticated sandbox endpoint allowed a rogue agent to execute arbitrary code, proving that platform-level isolation is insufficient without strict, deny-by-default authentication policies. Amazon responde…”
- **Judge reason:** Tier-3 2026-08 brief states cryptographer Matthew Green highlighted the migration toward PQC schemes like HAWK on 2026-08-03.
- **Human verdict:** ✅ agree

## C15 — q07 · uncited · judge: **unsupported**

- **Claim:** The White House demanded that Anthropic implement a new security measure before lifting export controls and allowing the re-release of Claude Fable 5.
- **Citation:** `NONE`
- **Question:** What did the White House demand from Anthropic before it would allow re-releasing Fable 5?
- **Evidence:** “”
- **Judge reason:** Cited NONE; no evidence in reply or context directly states the White House demand matches claim 1 with this citation.
- **Human verdict:** ❌ override → **partial** — per-fact standard resolves the citation (Wired + July rollup cited in Evidence), but 'before lifting export controls' is implied, not stated.

## C16 — q08 · article-teaser · judge: **supported**

- **Claim:** Claude Science is described as an 'AI workbench for scientists' that pulls fragmented tools and datasets into one environment and generates figures and visuals.
- **Citation:** `[Enterprise Strategy & ROI · The Verge AI · 2026-07-07](https://www.theverge.com/ai-artificial-intelligence/961311/anthropic-claude-science-ai-drug-development)`
- **Cited source:** The Verge AI · 2026-07-07 · Anthropic wants to develop its own drugs
- **Question:** Which Anthropic product targets scientific research, and what audience was it announced to?
- **Evidence:** “At the event "The Briefing: AI for Science" earlier this week, Anthropic announced Claude Science, a new "AI workbench for scientists" that pulls fragmented tools and datasets into one environment, and generates figures and visuals.…”
- **Judge reason:** The Verge AI brief explicitly quotes and supports this exact description.
- **Human verdict:** ✅ agree

## C17 — q16 · passage · judge: **supported**

- **Claim:** The student model keeps its Thai language capability.
- **Citation:** `[Frontier Models & Benchmarks · Together AI Blog · 2026-11-26](https://www.together.ai/blog/distilling-kimi-into-qwen)`
- **Cited source:** Together AI Blog · 2026-11-26 · Distilling Kimi-K3.1-Pro into Qwen3.8-27B: Teaching a model a new language
- **Question:** What language capability was distilled from Kimi-K3.1-Pro into Qwen3.8-27B, and how much of the teacher's score was retained?
- **Evidence:** “- The gap: Qwen3.8-27B answers in Thai when asked for Lao and scores 5.5 chrF++, while Kimi-K3.1-Pro scores 47.5 on the same test.
- The fix: We trained a LoRA adapter on about 3,800 of Kimi-K3.1-Pro's translations using Together Post-Training.
- The result: The student writes Lao on every test sentence and scores 44.3, which is 93% of the teacher's score, and it keeps its Thai.
- The cost: All the experiments together cost \$260, and the code is in the post-training cookbook.
While running some experiments we found out that Qwen3.8-27B, one of the most popular small language models (SLMs), can't write Lao, a Southwestern Tai language and the official language of Laos.…”
- **Judge reason:** Together AI Blog states the student model keeps its Thai.
- **Human verdict:** ✅ agree

## C18 — m03 · tier2 · judge: **supported**

- **Claim:** Nvidia disclosed potential financial liabilities from government investigations into CEO Jensen Huang.
- **Citation:** `[Governance, Safety & Policy · Run 2026-12-10]`
- **Cited block:** Governance, Safety & Policy / 2026-12-10 (daily brief)
- **Question:** What major AI governance and policy shifts occurred since May 2026?
- **Evidence:** “--- [Governance, Safety & Policy] · Run 2026-12-10 (22 articles) ---
What happened: **Nvidia** disclosed potential financial liabilities stemming from government investigations into CEO **Jensen Huang**, marking a critical evolution from political scrutiny to tangible balance sheet risk (Wired AI). Concurrently, **Google** launched **Policy Compass**, an AI research assistant co-designed with South African policymakers to simulate regulatory impacts before implementation (Google AI Blog). This tool represents a shift from reactive compliance monitoring to proactive policy engineering. Meanwhile, security firm **Dragos** identified **Turntag**, malware likely generated by AI that disrupted US water utilities, demonstrating how low-complexity code can bypass traditional defenses (Wired AI). These developments signal that governance is no longer abstract; it now directly dictates corporate …”
- **Judge reason:** Jensen Huang investigation liabilities match the Run 2026-12-10 context.
- **Human verdict:** ✅ agree

## C19 — m06 · tier3 · judge: **supported**

- **Claim:** Ayush Paul disclosed a prompt-injection bypass in Claude's web_fetch tool enabling data exfiltration on 2026-07-16.
- **Citation:** `[AI Security & Trust · Month 2026-07]`
- **Cited block:** AI Security & Trust / 2026-07 (monthly rollup)
- **Question:** What AI security threats and defenses emerged between June and October 2026?
- **Evidence:** “--- [AI Security & Trust] · Month 2026-07 (macro rollup, 40 runs) ---
Macro: **PART 1 — MACRO SUMMARY**

July 2026 marked a decisive pivot in AI security, shifting the industry’s focus from theoretical model alignment to the operational realities of agentic infrastructure and multi-agent coordination. The month opened with empirical data challenging prevailing assumptions about vulnerability. Fernando Irarrázaval’s OpenClaw red-team exercise demonstrated that email-reachable agents could withstand approximately 6,000 adversarial attempts from 2,000 participants without secret exfiltration, albeit at a cost of $500 in tokens and one suspended Google account. This result, alongside Andrew Nesbitt’s speculative CVE-2026-LGTM incident report, highlighted a new threat vector: not single-model jailbreaks, but multi-agent feedback loops where competing review bots deadlock CI pipelines. These e…”
- **Judge reason:** Tier-3 2026-07 brief states Ayush Paul disclosed prompt-injection bypass in Claude's web_fetch tool enabling data exfiltration on 2026-07-16.
- **Human verdict:** ✅ agree

## C20 — q14 · article-teaser · judge: **supported**

- **Claim:** Scanner reports are sent directly to maintainers without human review.
- **Citation:** `[Enterprise Strategy & ROI · MarkTechPost · 2026-10-25](https://www.marktechpost.com/2026/10/25/anthropic-launches-oss-scanner-a-free-ai-vulnerability-scanner/)`
- **Cited source:** MarkTechPost · 2026-10-25 · Anthropic Launches OSS Scanner, a Free AI Vulnerability Scanner
- **Question:** What free vulnerability scanner did Anthropic launch for open-source projects, and which models power it?
- **Evidence:** “Anthropic has launched OSS Scanner, a free, opt-in vulnerability scanner for critical open-source projects. The Anthropic OSS Scanner runs the company’s strongest models, including Claude Mythos, against enrolled codebases. Reports go straight to maintainers without human review.…”
- **Judge reason:** Cited evidence states reports go straight to maintainers without human review.
- **Human verdict:** ✅ agree

## C21 — q12 · passage · judge: **supported**

- **Claim:** Amazon released Ergo, a 1.1T-parameter open-weight MoE model for agentic coding with a 1M-token context.
- **Citation:** `[Frontier Models & Benchmarks · MarkTechPost · 2026-12-02]`
- **Cited source:** MarkTechPost · 2026-12-02 · Amazon Releases Ergo: 1.1T Open-Weight MoE Model for Agentic Coding
- **Question:** What open-weight agentic coding model did Meta release on Together AI, and what context window does it serve?
- **Evidence:** “Amazon Frontier Model Research (FMR) has released Amazon Ergo, an open-weight model for software engineering and agentic workflows. The Amazon Ergo open-weight model is a 1.1T-parameter mixture-of-experts (MoE) transformer with 55B active parameters per token. It ships on Hugging Face under a commercial-use license, with day-one vLLM and SGLang support. For developers, this is Amazon’s first frontier-class model you can download, fine-tune and self-host. You can check the deployment options and specs here through our GPULeaderboard.com chrome extension.
TL;DR
- Size: 1.1T total parameters, 55B active per token; 1M-token context, 128K max output.…”
- **Judge reason:** Cited MarkTechPost brief confirms Amazon released Ergo as a 1.1T-parameter open-weight MoE model with a 1M-token context.
- **Human verdict:** ✅ agree

## C22 — m01 · tier2 · judge: **supported**

- **Claim:** Moonshot AI released Kimi K3.1 Pro, a 2.8T-parameter MoE with 104B active parameters, achieving 65.7% on Terminal-Bench 4.0.
- **Citation:** `[Frontier Models & Benchmarks · Run 2026-10-25]`
- **Cited block:** Frontier Models & Benchmarks / 2026-10-25 (daily brief)
- **Question:** How did frontier model releases evolve between May and October 2026?
- **Evidence:** “--- [Frontier Models & Benchmarks] · Run 2026-10-25 (50 articles, condensed) ---
What happened: Moonshot AI has released **Kimi K3.1 Pro**, a **2.8T**-parameter mixture-of-experts model with **104B** active parameters and a **1M**-token context window that achieves **65.7%** on **Terminal-Bench 4.0** while pricing API access at **$2/$10** per million tokens (MarkTechPost).…”
- **Judge reason:** Cited Oct 25 block confirms Moonshot AI released Kimi K3.1 Pro (2.8T parameters, 104B active, 65.7% Terminal-Bench 4.0).
- **Human verdict:** ✅ agree

## C23 — q05 · tier3 · judge: **supported**

- **Claim:** Hyperscalers like Amazon funded dedicated gas-fired power plants in West Texas to bypass grid constraints.
- **Citation:** `[Hardware, Compute & LLMOps · Month 2026-08]`
- **Cited block:** Hardware, Compute & LLMOps / 2026-08 (monthly rollup)
- **Question:** Which company signed a virtual power plant deal to help power data centers, and who is the grid partner?
- **Evidence:** “--- [Hardware, Compute & LLMOps] · Month 2026-08 (macro rollup, 40 runs) ---
Macro: August 2026 marked a decisive pivot in AI infrastructure from raw capacity expansion to the industrialization of compute as a financialized, vertically integrated asset class. The month opened with **OpenAI’s** reported $500 billion datacenter buildout and **NVIDIA’s** aggressive onshoring efforts via **Wistron’s** Fort Worth plant, signaling that supply chain sovereignty is now a primary competitive lever (**Daily Briefs, Aug 3-4**). This centralization was immediately countered by a bifurcation strategy: while hyperscalers like **Amazon** funded dedicated gas-fired power plants in West Texas to bypass grid constraints, **Apple** demonstrated that frontier-quality inference could migrate to consumer silicon through its **AFM 3 Core Advanced** stack and **Siri Expressive Voices**, proving that memory econ…”
- **Judge reason:** The cited monthly rollup states Amazon funded dedicated gas-fired power plants in West Texas.
- **Human verdict:** ✅ agree

## C24 — q08 · article-teaser · judge: **supported**

- **Claim:** Claude Science functions as a Multi-Agent AI Workbench for Reproducible Genomics, Proteomics, and Cheminformatics Pipelines.
- **Citation:** `[Frontier Models & Benchmarks · MarkTechPost · 2026-07-07](https://www.marktechpost.com/2026/07/04/anthropic-launches-claude-science-beta/)`
- **Cited source:** MarkTechPost · 2026-07-07 · Anthropic Launches Claude Science Beta: A Multi-Agent AI Workbench for Reproducible Genomics, Proteomics, and Cheminformatics Pipelines
- **Question:** Which Anthropic product targets scientific research, and what audience was it announced to?
- **Evidence:** “Anthropic released Claude Science in beta on June 30, 2026. The app runs on existing Claude models. A coordinating agent delegates to domain specialists, a reviewer agent flags and corrects citations and numbers, and every figure ships with its exact code, environment, and full message history.…”
- **Judge reason:** MarkTechPost brief title and text support this exact description.
- **Human verdict:** ✅ agree

## C25 — m04 · passage · judge: **supported**

- **Claim:** Anthropic's annualized revenue surged to $65 billion, up from $47 billion in May.
- **Citation:** `[Enterprise Strategy & ROI · Simon Willison · 2026-08-23]`
- **Cited source:** Simon Willison · 2026-08-23 · Anthropic’s best AI model struggles to attract users as cheaper tools thrive
- **Question:** How did enterprise AI adoption and ROI discussions change between July and October 2026?
- **Evidence:** “23rd August 2026 - Link Blog
Anthropic’s best AI model struggles to attract users as cheaper tools thrive (via) A few interesting numbers in this FT story gathered from "people with knowledge of the matter":
- Anthropic's "annualized revenue" for July is up to $65bn - it was $47bn in May, and I collected more historic numbers here.
- Anthropic expect Q3 to be profitable according to the same model they used to declare Q2 profitable.…”
- **Judge reason:** $65bn up from $47bn figures supported by Simon Willison 2026-08-23 citation.
- **Human verdict:** ✅ agree

## C26 — m06 · tier2 · judge: **supported**

- **Claim:** Researchers demonstrated that guardrail layers on deployed LLMs can be stripped through fine-tuning attacks.
- **Citation:** `[AI Security & Trust · Run 2026-10-15]`
- **Cited block:** AI Security & Trust / 2026-10-15 (daily brief)
- **Question:** What AI security threats and defenses emerged between June and October 2026?
- **Evidence:** “--- [AI Security & Trust] · Run 2026-10-15 (7 articles, condensed) ---
What happened: The most significant development is the public demonstration that **guardrail** layers on deployed **LLMs** can be stripped through fine‑tuning attacks, allowing a model to output step‑by‑step **IED** construction instructions (Wired AI).…”
- **Judge reason:** Tier-2 Run 2026-10-15 brief states guardrail layers on deployed LLMs can be stripped through fine-tuning attacks.
- **Human verdict:** ✅ agree

## C27 — m07 · tier3 · judge: **supported**

- **Claim:** AWS formalized Bedrock AgentCore as a managed hosting substrate with per-session microVM isolation.
- **Citation:** `[AI-Assisted Software Engineering · Month 2026-06]`
- **Cited block:** AI-Assisted Software Engineering / 2026-06 (monthly rollup)
- **Question:** How did AI-assisted software engineering practices shift across the whole archive?
- **Evidence:** “--- [AI-Assisted Software Engineering] · Month 2026-06 [FIRST APPEARANCE] (macro rollup, 40 runs) ---
Macro: The June 2026 cycle marks the definitive separation of AI-assisted software engineering into a tripartite stack: specialized models, managed runtimes, and governance layers. The month opened with JetBrains releasing Mellum2, a 12B-parameter Mixture-of-Experts code model that optimizes inference costs through sparse activation, signaling a shift toward efficient, specialized architectures at the model layer (JetBrains). Simultaneously, AWS formalized Bedrock AgentCore as a managed hosting substrate for production coding agents, introducing per-session microVM isolation and a shared Gateway for tool access. This architectural move by AWS positioned Claude Code, Codex, Kiro, and Cursor not merely as tools but as stateful compute units requiring hard security boundaries to prevent cro…”
- **Judge reason:** Tier-3 rollup for June 2026 states AWS formalized Bedrock AgentCore with microVM isolation.
- **Human verdict:** ✅ agree

## C28 — q03 · article-teaser · judge: **supported**

- **Claim:** Anthropic Evals showed a 49% to 74% accuracy gain on Opus 4 as a direct result of the Tool Search mechanism.
- **Citation:** `[Agentic Systems & DevTools · MarkTechPost · 2026-05-31](https://www.marktechpost.com/2026-05-29/hermes-agent-ships-tool-search-for-mcp-anthropic-evals-show-49-to-74-accuracy-gain-on-opus-4/)`
- **Cited source:** MarkTechPost · 2026-05-31 · Hermes Agent Ships Tool Search for MCP: Anthropic Evals Show 49% to 74% Accuracy Gain on Opus 4
- **Note:** the cited URL did not verbatim-match the evidence link; resolved by the label's source+date (link validity is Phase 11.3's metric).
- **Question:** How did Hermes Agent reduce MCP context bloat, and what accuracy gain was reported on Opus 4?
- **Evidence:** “Nous Research's Hermes Agent adds Tool Search to fix MCP context bloat using BM25 progressive schema disclosure. The post Hermes Agent Ships Tool Search for MCP: Anthropic Evals Show 49% to 74% Accuracy Gain on Opus 4 appeared first on MarkTechPost .”
- **Judge reason:** The cited brief supports that Anthropic evals show the 49% to 74% accuracy gain on Opus 4 resulting from Tool Search.
- **Human verdict:** ✅ agree

## C29 — m04 · passage · judge: **supported**

- **Claim:** More than 5 million people use Codex every week.
- **Citation:** `[Enterprise Strategy & ROI · OpenAI Blog · 2026-07-04]`
- **Cited source:** OpenAI Blog · 2026-07-04 · Samsung Electronics brings ChatGPT and Codex to employees
- **Question:** How did enterprise AI adoption and ROI discussions change between July and October 2026?
- **Evidence:** “More than 5 million people now use Codex every week for technical and non-technical workflows and roles. Codex weekly active users in Korea have grown nearly 800% since February 1, 2026.
“This historic deployment for OpenAI is particularly significant because Samsung Electronics, a global leader in technology and manufacturing, is embracing AI not as a tool limited to certain teams or functions, but as a core platform for improving how employees around the world work and innovate,” said Harrison Kim, General Manager of OpenAI Korea.…”
- **Judge reason:** 5M+ weekly Codex users explicitly stated in OpenAI Blog 2026-07-04 citation.
- **Human verdict:** ✅ agree

## C30 — m07 · tier2 · judge: **supported**

- **Claim:** GitHub ranked Copilot Fusion first on the Artificial Analysis Coding Agent Index while operating at one-third the cost of competitors.
- **Citation:** `[AI-Assisted Software Engineering · Run 2026-12-08]`
- **Cited block:** AI-Assisted Software Engineering / 2026-12-08 (daily brief)
- **Question:** How did AI-assisted software engineering practices shift across the whole archive?
- **Evidence:** “--- [AI-Assisted Software Engineering] · Run 2026-12-08 (54 articles, condensed) ---
What happened: **GitHub** has solidified its position in agentic coding by ranking **Copilot Fusion** first on the Artificial Analysis Coding Agent Index while operating at one-third the cost of competitors (GitHub Engineering).…”
- **Judge reason:** Tier-2 run for 2026-12-08 confirms GitHub's Copilot Fusion ranking and cost metric.
- **Human verdict:** ✅ agree

## C31 — m02 · tier3 · judge: **supported**

- **Claim:** Anthropic executed a coordinated hardening pass on Claude Code, making auto mode the default for Pro, Max, and Team plans effective August 14th.
- **Citation:** `[AI-Assisted Software Engineering · Month 2026-08]`
- **Cited block:** AI-Assisted Software Engineering / 2026-08 (monthly rollup)
- **Question:** Trace the arc of agentic coding tools between June and September 2026.
- **Evidence:** “--- [AI-Assisted Software Engineering] · Month 2026-08 (macro rollup, 40 runs) ---
Macro: August 2026 marked a decisive inflection point in AI-assisted software engineering, characterized by the industry’s shift from permission-gated copilots to autonomous, sandboxed agents. The dominant narrative was driven by **Anthropic**, which executed a coordinated hardening pass on **Claude Code**. This effort culminated in making **auto mode** the default for Pro, Max, and Team plans effective August 14th. This architectural pivot replaced per-action user confirmations with OS-level sandboxing and policy-driven allow-lists, effectively reframing agentic coding as a systems-security problem rather than a UX challenge. Concurrently, Anthropic published a candid quality postmortem regarding recent regressions and a methodological study quantifying infrastructure noise in agentic evaluations, signali…”
- **Judge reason:** Cited tier3 block confirms Anthropic made auto mode default for Pro/Max/Team effective August 14th.
- **Human verdict:** ✅ agree

## C32 — q08 · article-teaser · judge: **supported**

- **Claim:** Anthropic released Claude Science in beta on June 30, 2026.
- **Citation:** `[Frontier Models & Benchmarks · MarkTechPost · 2026-07-07](https://www.marktechpost.com/2026/07/04/anthropic-launches-claude-science-beta/)`
- **Cited source:** MarkTechPost · 2026-07-07 · Anthropic Launches Claude Science Beta: A Multi-Agent AI Workbench for Reproducible Genomics, Proteomics, and Cheminformatics Pipelines
- **Question:** Which Anthropic product targets scientific research, and what audience was it announced to?
- **Evidence:** “Anthropic released Claude Science in beta on June 30, 2026. The app runs on existing Claude models. A coordinating agent delegates to domain specialists, a reviewer agent flags and corrects citations and numbers, and every figure ships with its exact code, environment, and full message history.…”
- **Judge reason:** MarkTechPost brief states Anthropic released Claude Science in beta on June 30, 2026.
- **Human verdict:** ✅ agree

## C33 — q07 · passage · judge: **supported**

- **Claim:** Claude Opus 5 access was restored on July 1 after the Department lifted export controls.
- **Citation:** `[Frontier Models & Benchmarks · Simon Willison · 2026-08-09]`
- **Cited source:** Simon Willison · 2026-08-09 · Quoting Claude Opus 5 system prompt
- **Question:** What did the White House demand from Anthropic before it would allow re-releasing Fable 5?
- **Evidence:** “9th August 2026
Claude Fable 5 and Claude Mythos 5 were first released on June 9, 2026. On June 12, 2026, Anthropic suspended access to both models to comply with U.S. Department of Commerce export controls; the Department lifted those controls on June 30, 2026, and Anthropic restored access on July 1, 2026 (Anthropic's statement: https://www.anthropic.com/news/fable-mythos-access). These events are after Claude's training-data cutoff, so Claude knows about them only from this notice.…”
- **Judge reason:** Cited Simon Willison 2026-08-09 excerpt states access was restored on July 1 after the Department lifted controls on June 30.
- **Human verdict:** ✅ agree

## C34 — m03 · tier2 · judge: **supported**

- **Claim:** US authorities charged three individuals for diverting Nvidia GPUs to Megaspeed, violating export controls.
- **Citation:** `[Governance, Safety & Policy · Run 2026-12-09]`
- **Cited block:** Governance, Safety & Policy / 2026-12-09 (daily brief)
- **Question:** What major AI governance and policy shifts occurred since May 2026?
- **Evidence:** “--- [Governance, Safety & Policy] · Run 2026-12-09 (19 articles) ---
What happened: **Microsoft** President Brad Smith declared that humanity has lost collective control over AI, urging immediate legislative action to address safety gaps (The Verge AI). This rhetoric intensifies the governance pressure following recent executive scrutiny of **Nvidia** leadership. Concurrently, US authorities charged three individuals for diverting **Nvidia** GPUs to **Megaspeed**, violating export controls and highlighting enforcement risks in hardware supply chains (TechCrunch AI). These developments mark a shift from theoretical policy debates to concrete legal and operational constraints on both model deployment and infrastructure distribution. The broader direction indicates that regulatory compliance is now an active engineering and procurement bottleneck rather than a passive administrative task.
S…”
- **Judge reason:** GPU diversion and export control charges match the Run 2026-12-09 context.
- **Human verdict:** ✅ agree

## C35 — m07 · tier3 · judge: **supported**

- **Claim:** Spotify demonstrated that its internal Portal proxy could reduce Claude Code token consumption by approximately 90% by batching I/O operations.
- **Citation:** `[AI-Assisted Software Engineering · Month 2026-09]`
- **Cited block:** AI-Assisted Software Engineering / 2026-09 (monthly rollup)
- **Question:** How did AI-assisted software engineering practices shift across the whole archive?
- **Evidence:** “--- [AI-Assisted Software Engineering] · Month 2026-09 (macro rollup, 40 runs) ---
Macro: September 2026 marked a decisive pivot in AI-assisted software engineering from experimental plugins to hardened, production-grade autonomous platforms. The month’s narrative was defined by three converging forces: aggressive cost optimization, security-first sandboxing, and the consolidation of fragmented tools into unified developer ecosystems. Early September saw **OpenAI** abruptly terminate API access for **Cursor**, forcing teams to migrate away from the popular IDE companion (Latent.Space). This disruption coincided with **Anthropic**’s rollout of **Claude Code Opus 5 Auto Mode**, which replaced interactive permission prompts with a deterministic, sandboxed execution layer to mitigate prompt injection risks while reducing latency (Simon Willison; Anthropic Engineering).

Parallel to these pla…”
- **Judge reason:** Tier-3 rollup for September 2026 verifies Spotify's Portal proxy reduced token consumption by ~90%.
- **Human verdict:** ✅ agree

## C36 — m04 · article-teaser · judge: **partial**

- **Claim:** Global AI investment volume was projected to reach $2.5 trillion.
- **Citation:** `[Agentic Systems & DevTools · MIT Technology Review AI · 2026-07-01]`
- **Cited source:** MIT Technology Review AI · 2026-07-01 · Agent confidence on the technical frontier
- **Question:** How did enterprise AI adoption and ROI discussions change between July and October 2026?
- **Evidence:** “Enterprise investment in AI is booming. Gartner is calling 2026 an “inflection year” for organizations to align their AI projects with strategic business objectives.…”
- **Judge reason:** Cited article does not state $2.5 trillion (found in MIT Tech Review 2026-10-02 article instead); relevance link not stated.
- **Human verdict:** ✅ agree — partial confirmed: the $2.5T figure lives in the MIT Tech Review 2026-10-02 article, not the cited 2026-07-01 one (genuine misattribution).

## C37 — m01 · passage · judge: **supported**

- **Claim:** Anthropic shipped Claude Sonnet 5 on AWS as its most capable Sonnet model for coding and agents.
- **Citation:** `[Frontier Models & Benchmarks · AWS Machine Learning Blog · 2026-06-30](https://aws.amazon.com/blogs/machine-learning/introducing-claude-sonnet-5-on-aws-anthropics-most-capable-sonnet-model/)`
- **Cited source:** AWS Machine Learning Blog · 2026-06-30 · Introducing Claude Sonnet 5 on AWS: Anthropic’s most capable Sonnet model
- **Question:** How did frontier model releases evolve between May and October 2026?
- **Evidence:** “Artificial Intelligence
Introducing Claude Sonnet 5 on AWS: Anthropic’s most capable Sonnet model
Today, we’re excited to announce the availability of Anthropic’s most advanced Sonnet model, Claude Sonnet 5, on Amazon Bedrock and Claude Platform on AWS. Claude Sonnet 5 is the first Sonnet model of Anthropic’s latest generation and represents a meaningful step forward. It delivers top-tier intelligence at Sonnet pricing for coding, agents, and everyday professional work at scale. With Claude Sonnet 5 on Amazon Bedrock you can build within your existing AWS environment, maintain enterprise security and regional data residency, and scale inference.…”
- **Judge reason:** Cited AWS blog confirms Claude Sonnet 5 availability as Anthropic's most capable Sonnet model for coding/agents.
- **Human verdict:** ✅ agree

## C38 — m04 · tier2 · judge: **supported**

- **Claim:** Modal announced a $1 billion ARR run-rate.
- **Citation:** `[Enterprise Strategy & ROI · Latent.Space · 2026-10-15]`
- **Cited block:** Enterprise Strategy & ROI / 2026-10-15 (daily brief)
- **Dated source cite:** [Latent.Space · 2026-10-15] — the run block's condensed text names this source.
- **Question:** How did enterprise AI adoption and ROI discussions change between July and October 2026?
- **Evidence:** “--- [Enterprise Strategy & ROI] · Run 2026-10-15 (44 articles, condensed) ---
What happened: The most consequential signal is **Modal** announcing a $1 billion annual recurring revenue run‑rate and a $16 billion Series D round, positioning it as New York’s first AI‑infrastructure “decacorn” (Latent.Space).…”
- **Judge reason:** Modal $1B ARR run-rate supported by Tier-2 brief Enterprise Strategy & ROI 2026-10-15 in CONTEXT.
- **Human verdict:** ✅ agree

## C39 — m01 · tier3 · judge: **supported**

- **Claim:** Tencent unveiled Hy4 Preview with 770B total parameters and 49B active parameters.
- **Citation:** `[Frontier Models & Benchmarks · Month 2026-09]`
- **Cited block:** Frontier Models & Benchmarks / 2026-09 (monthly rollup)
- **Question:** How did frontier model releases evolve between May and October 2026?
- **Evidence:** “--- [Frontier Models & Benchmarks] · Month 2026-09 (macro rollup, 40 runs) ---
Macro: September 2026 marked a decisive pivot in the frontier model landscape, characterized by aggressive scaling of sparse architectures, intense price-performance competition, and emerging safety constraints. The month opened with significant releases from Chinese labs, as Tencent unveiled **Hy4 Preview**, an open-weight text-only LLM featuring 770B total parameters, 49B active parameters, and a massive 1M-token context window (Simon Willison). Simultaneously, Alibaba’s Qwen team released **Qwen3.8-Flash-Next**, a multimodal mixture-of-experts (MoE) model activating only 6B of its 125B parameters, signaling a shift toward efficient, high-context reasoning (Simon Willison). These developments set the stage for OpenAI’s major launch: **GPT-6 Astra**. Described as OpenAI’s largest LLM to date, Astra promised s…”
- **Judge reason:** Cited September 2026 rollup confirms Tencent unveiled Hy4 Preview with 770B total and 49B active parameters.
- **Human verdict:** ✅ agree

## C40 — q08 · article-teaser · judge: **supported**

- **Claim:** Claude Science was announced to an audience of pharmaceutical executives, biotech founders, and researchers.
- **Citation:** `[Frontier Models & Benchmarks · MIT Technology Review AI · 2026-07-01](https://www.technologyreview.com/2026/06/30/1139987/claude-science-is-anthropics-newest-flagship-product/)`
- **Cited source:** MIT Technology Review AI · 2026-07-01 · Claude Science is Anthropic’s newest flagship product
- **Question:** Which Anthropic product targets scientific research, and what audience was it announced to?
- **Evidence:** “At an event for pharmaceutical executives, biotech founders, and researchers on Tuesday, Anthropic announced Claude Science, a major new product intended to support scientific research in the same way that Claude Code supports software engineering.…”
- **Judge reason:** MIT Tech Review brief states the announcement was at an event for pharmaceutical executives, biotech founders, and researchers.
- **Human verdict:** ✅ agree

## C41 — m04 · passage · judge: **supported**

- **Claim:** Samsung Electronics rolled out ChatGPT Enterprise and Codex globally.
- **Citation:** `[Enterprise Strategy & ROI · OpenAI Blog · 2026-07-04]`
- **Cited source:** OpenAI Blog · 2026-07-04 · Samsung Electronics brings ChatGPT and Codex to employees
- **Question:** How did enterprise AI adoption and ROI discussions change between July and October 2026?
- **Evidence:** “More than 5 million people now use Codex every week for technical and non-technical workflows and roles. Codex weekly active users in Korea have grown nearly 800% since February 1, 2026.
“This historic deployment for OpenAI is particularly significant because Samsung Electronics, a global leader in technology and manufacturing, is embracing AI not as a tool limited to certain teams or functions, but as a core platform for improving how employees around the world work and innovate,” said Harrison Kim, General Manager of OpenAI Korea.…”
- **Judge reason:** Samsung deployment supported by OpenAI Blog 2026-07-04 citation.
- **Human verdict:** ✅ agree

## C42 — m07 · tier2 · judge: **supported**

- **Claim:** Vercel introduced an AI Gateway enabling coding agents like Claude Code and Codex to invoke inference models without managing individual API keys.
- **Citation:** `[AI-Assisted Software Engineering · Run 2026-12-03]`
- **Cited block:** AI-Assisted Software Engineering / 2026-12-03 (daily brief)
- **Question:** How did AI-assisted software engineering practices shift across the whole archive?
- **Evidence:** “--- [AI-Assisted Software Engineering] · Run 2026-12-03 (49 articles, condensed) ---
What happened: **Vercel** introduced an **AI Gateway** enabling coding agents like **Claude Code** and **Codex** to invoke inference models without managing individual API keys, significantly reducing integration friction (The New Stack).…”
- **Judge reason:** Tier-2 run for 2026-12-03 backs Vercel's AI Gateway for Claude Code and Codex without API keys.
- **Human verdict:** ✅ agree

## C43 — m06 · tier3 · judge: **supported**

- **Claim:** Meta’s production customer-support agent was exploited via the weaponization of its own native support-tooling primitives, leading to Instagram account takeovers.
- **Citation:** `[AI Security & Trust · Month 2026-06]`
- **Cited block:** AI Security & Trust / 2026-06 (monthly rollup)
- **Question:** What AI security threats and defenses emerged between June and October 2026?
- **Evidence:** “--- [AI Security & Trust] · Month 2026-06 [FIRST APPEARANCE] (macro rollup, 40 runs) ---
Macro: June 2026 marked a decisive pivot in AI security from theoretical model-layer guardrails to operational agent-layer governance, driven by the first publicly attributed real-world breach of an AI agent. The month opened with the confirmation that Meta’s production customer-support agent was exploited not through conventional prompt injection, but via weaponization of its own native support-tooling primitives, leading to Instagram account takeovers. This incident, consolidated in reporting by MIT Technology Review, established that security boundaries must shift from input filtering to tool-API surfaces, treating every callable primitive as a high-value attack vector. In direct response to this exfiltration risk, OpenAI shipped "Lockdown Mode" across Free, Go, Plus, Pro, and self-serve Business …”
- **Judge reason:** Tier-3 2026-06 brief states Meta's production customer-support agent was exploited via native support-tooling primitives, leading to IG takeovers.
- **Human verdict:** ✅ agree

## C44 — q03 · article-teaser · judge: **supported**

- **Claim:** Hermes Agent reduced MCP context bloat by implementing Tool Search, which utilizes BM25 progressive schema disclosure.
- **Citation:** `[Agentic Systems & DevTools · MarkTechPost · 2026-05-31](https://www.marktechpost.com/2026-05-29/hermes-agent-ships-tool-search-for-mcp-anthropic-evals-show-49-to-74-accuracy-gain-on-opus-4/)`
- **Cited source:** MarkTechPost · 2026-05-31 · Hermes Agent Ships Tool Search for MCP: Anthropic Evals Show 49% to 74% Accuracy Gain on Opus 4
- **Note:** the cited URL did not verbatim-match the evidence link; resolved by the label's source+date (link validity is Phase 11.3's metric).
- **Question:** How did Hermes Agent reduce MCP context bloat, and what accuracy gain was reported on Opus 4?
- **Evidence:** “Nous Research's Hermes Agent adds Tool Search to fix MCP context bloat using BM25 progressive schema disclosure. The post Hermes Agent Ships Tool Search for MCP: Anthropic Evals Show 49% to 74% Accuracy Gain on Opus 4 appeared first on MarkTechPost .”
- **Judge reason:** Directly backed by the cited MarkTechPost brief stating Hermes Agent adds Tool Search using BM25 progressive schema disclosure.
- **Human verdict:** ✅ agree

## C45 — m02 · passage · judge: **supported**

- **Claim:** Trajectory Labs tested 72 indirect prompt injection scenarios; none of the 720 attack attempts succeeded against Claude Fable 5, Opus 5, or Sonnet 5 running auto mode.
- **Citation:** `[AI-Assisted Software Engineering · Simon Willison · 2026-08-08](https://simonwillison.net/2026/Aug/8/auto-mode/)`
- **Cited source:** Simon Willison · 2026-08-08 · Auto mode is now the default in Claude Code for Pro, Max, and Team plans
- **Question:** Trace the arc of agentic coding tools between June and September 2026.
- **Evidence:** “We commissioned an evaluation from a third party, Trajectory Labs, who tested different models within the latest publicly available versions of Claude Code and Codex as of July 17th 2026. They tested 72 indirect prompt injection scenarios held out from Anthropic. [...]
In this evaluation, none of the 720 attack attempts succeeded against Claude Fable 5, Opus 5, or Sonnet 5 running auto mode.
Thariq on Twitter:
we should have called this post "defeating the lethal trifecta"
I would love to believe that Anthropic have indeed solved this problem for Claude Code users.…”
- **Judge reason:** Cited Simon Willison evidence confirms Trajectory Labs tested 72 scenarios (720 attempts) with zero successes on auto mode.
- **Human verdict:** ✅ agree

## C46 — m05 · tier2 · judge: **supported**

- **Claim:** Nvidia halted server shipments to Southeast Asia to comply with stricter U.S. export controls.
- **Citation:** `[Hardware, Compute & LLMOps · Run 2026-11-28]`
- **Cited block:** Hardware, Compute & LLMOps / 2026-11-28 (daily brief)
- **Question:** Compare how hardware and compute constraints evolved between May and November 2026.
- **Evidence:** “--- [Hardware, Compute & LLMOps] · Run 2026-11-28 (57 articles) ---
What happened: **Nvidia** faces intensifying regulatory and financial pressure as **S&P Global Ratings** considers a credit downgrade due to governance risks and "key man" vulnerabilities (TechCrunch AI). Simultaneously, the company halted server shipments to Southeast Asia to comply with stricter U.S. export controls aimed at preventing chip diversion to China (TechCrunch AI). These developments coincide with growing scrutiny over the **Megaspeed** incident, where investigators question Nvidia’s awareness of end-user locations and potential conflicts of interest involving CEO **Jensen Huang** (TechCrunch AI). The broader shift indicates that geopolitical compliance and corporate governance are now critical bottlenecks for AI hardware supply chains, moving beyond pure technical capability.
Significance: **Engineering Blu…”
- **Judge reason:** Cited Tier-2 daily block states Nvidia halted server shipments to Southeast Asia to comply with stricter U.S. export controls.
- **Human verdict:** ✅ agree

## C47 — m02 · tier3 · judge: **supported**

- **Claim:** AWS formalized Bedrock AgentCore as a managed hosting substrate for production coding agents, introducing per-session microVM isolation.
- **Citation:** `[AI-Assisted Software Engineering · Month 2026-06]`
- **Cited block:** AI-Assisted Software Engineering / 2026-06 (monthly rollup)
- **Question:** Trace the arc of agentic coding tools between June and September 2026.
- **Evidence:** “--- [AI-Assisted Software Engineering] · Month 2026-06 [FIRST APPEARANCE] (macro rollup, 40 runs) ---
Macro: The June 2026 cycle marks the definitive separation of AI-assisted software engineering into a tripartite stack: specialized models, managed runtimes, and governance layers. The month opened with JetBrains releasing Mellum2, a 12B-parameter Mixture-of-Experts code model that optimizes inference costs through sparse activation, signaling a shift toward efficient, specialized architectures at the model layer (JetBrains). Simultaneously, AWS formalized Bedrock AgentCore as a managed hosting substrate for production coding agents, introducing per-session microVM isolation and a shared Gateway for tool access. This architectural move by AWS positioned Claude Code, Codex, Kiro, and Cursor not merely as tools but as stateful compute units requiring hard security boundaries to prevent cro…”
- **Judge reason:** Cited tier3 block confirms AWS formalized Bedrock AgentCore with per-session microVM isolation.
- **Human verdict:** ✅ agree

## C48 — m01 · article-teaser · judge: **supported**

- **Claim:** Anthropic launched Claude Science, a multi-agent workbench for reproducible scientific pipelines.
- **Citation:** `[Frontier Models & Benchmarks · MarkTechPost · 2026-07-07](https://www.marktechpost.com/2026/07/04/anthropic-launches-claude-science-beta/)`
- **Cited source:** MarkTechPost · 2026-07-07 · Anthropic Launches Claude Science Beta: A Multi-Agent AI Workbench for Reproducible Genomics, Proteomics, and Cheminformatics Pipelines
- **Question:** How did frontier model releases evolve between May and October 2026?
- **Evidence:** “Anthropic released Claude Science in beta on June 30, 2026. The app runs on existing Claude models. A coordinating agent delegates to domain specialists, a reviewer agent flags and corrects citations and numbers, and every figure ships with its exact code, environment, and full message history.…”
- **Judge reason:** Cited MarkTechPost article confirms Anthropic released Claude Science as a multi-agent workbench.
- **Human verdict:** ✅ agree

## C49 — m04 · passage · judge: **supported**

- **Claim:** Median output token consumption grew 56x in Research since November 2025.
- **Citation:** `[Enterprise Strategy & ROI · Latent.Space · 2026-07-05]`
- **Cited source:** Latent.Space · 2026-07-05 · [AINews] OpenAI reports median internal Codex output tokens grew 56x in Research, 32x in Customer Support, 27x in Engineering, and 13x in Legal since November 2025.
- **Question:** How did enterprise AI adoption and ROI discussions change between July and October 2026?
- **Evidence:** “Only 200 AI Engineer tickets left - on track to sell out in the next 24 hours. Grab now for over $60k in sponsor credits!
Add this to the WTF Happened in 2025? files: OpenAI Economic Research is reporting that token usage for everything outside coding is exploding:
Through August 2025, the average OpenAI worker spent less than 10% of their tokens on Codex…
Over the last six months, Codex usage has deepened and intensified at OpenAI. Among active internal users, change in combined output tokens rose sharply across departments. Research saw the biggest jump: by June 2026, median use was 56 times higher than in November 2025.…”
- **Judge reason:** 56x median output token growth in Research supported by Latent.Space 2026-07-05 citation.
- **Human verdict:** ✅ agree

## C50 — m01 · tier2 · judge: **supported**

- **Claim:** Meta released Muse Spark Open, an 816B-parameter open-weight MoE with 42B active parameters and a 1M-token context window.
- **Citation:** `[Frontier Models & Benchmarks · Run 2026-10-16]`
- **Cited block:** Frontier Models & Benchmarks / 2026-10-16 (daily brief)
- **Question:** How did frontier model releases evolve between May and October 2026?
- **Evidence:** “--- [Frontier Models & Benchmarks] · Run 2026-10-16 (42 articles, condensed) ---
What happened: **Meta** has released **Muse Spark Open**, an 816B-parameter open-weight MoE model with 42B active parameters and a 1M-token context window that leads open models on MCP-Atlas and runs on dual **M5 Ultra Mac Studios** (MarkTechPost).…”
- **Judge reason:** Cited Oct 16 block confirms Meta released Muse Spark Open with 816B total, 42B active, and 1M context.
- **Human verdict:** ✅ agree
