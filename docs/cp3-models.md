# Checkpoint 3 model eligibility

Checked on 2026-12-04. The primary model is
`deepseek-ai/DeepSeek-V4.1-Flash-1017`. The second model selected for the
comparison is `deepseek-ai/DeepSeek-V4-Flash-0731`. Both versions fall within
the DeepSeek Flash families explicitly permitted by course rule 0-1.
[Course rule 0-1](https://github.com/deeppavlov/agentic-course-itmo/blob/main/projects/README.md#0-1-модели)

| Model | Artificial Analysis reference | LiteLLM structured probe |
|---|---|---|
| DeepSeek V4.1 Flash 1017 | 32 for Max, Index v5.0.2 | 5/5 live smoke (B1.1, B5.1, B9.3, C1, C4) |
| DeepSeek V4 Flash 0731 | 35 for Max, model page displays Index v4.3 | HTTP 200, valid final decision |
| Qwen3.8 27B | Published scores vary by reasoning setting. The exact setting behind the LiteLLM alias was unverified | HTTP 200, valid final decision |
| Qwen3 Next 80B A3B Instruct FP8 | Index unavailable for the Instruct variant | Read timed out after 35 seconds |

The public reference scores come from different index editions and named
reasoning settings. The LiteLLM probe used the configured model ID without a
reasoning setting override. The scores establish the published references,
while the probe establishes that the endpoint can return a protocol-valid
decision in JSON-object mode.

[V4.1 Flash](https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017) ·
[V4 Flash](https://artificialanalysis.ai/models/deepseek-v4-flash) ·
[Qwen3.8](https://artificialanalysis.ai/models/releases/qwen3-8-27b) ·
[Qwen3 Next Instruct](https://artificialanalysis.ai/models/qwen3-next-80b-a3b-instruct)
