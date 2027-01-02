# llm-rosetta-ext-contrib

[English](README_en.md) | 中文

[llm-rosetta](https://github.com/Oaklight/llm-rosetta) 的社区扩展:核心不自带的厂商 shim、登录交换和 transport。每个扩展是 `packages/` 下一个自包含的文件夹。

## 目录结构

```
README.md  AGENTS.md  CONTRIBUTING.md
skills/                  给编码代理的指引(new-extension、review-extension)
scripts/                 仓库级检查和索引构建脚本
.github/workflows/       CI,按改动的包选择
packages/
  <id>/                  一个扩展;归其作者所有
    pyproject.toml       自己的名称和版本;可用 pip 安装
    plugin.yaml          kind、version、maturity、requires、provides、external
    README.md            指向 README_en.md 的软链接
    README_en.md  README_zh.md   英文和中文说明,互相链接
    __init__.py          文件夹即包(导入为 llm_rosetta_ext.<id>,PEP 420 命名空间包)
    provider.yaml        厂商清单;某个模型类型的唯一 lane 放在 <type>/provider.yaml(如 llm/provider.yaml),该模型类型有多个 lane 时移到 <type>/<format>/provider.yaml
    auth.py quota.py     辅助文件(可选)
    transport/           lane 的代码(可选)
    tests/
```

一个扩展就是 `packages/<id>/` 下含有 `plugin.yaml` 的文件夹。扩展之间不互相导入。

## 安装

```bash
llm-rosetta ext install claude        # 按 id 安装最新的兼容版本
llm-rosetta ext install claude --version 0.1.0
llm-rosetta ext update                # 更新所有已安装的扩展
llm-rosetta ext install https://…/llm_rosetta_ext_claude-0.1.0-py3-none-any.whl --sha256 <digest>
```

id 在本仓库最新 release 的 `index.json` 里查找(由 *Release* 工作流写出:每个 wheel 带 sha256、`Requires-Python` 和它对核心的要求,以及列表要显示的名称、成熟度、标签、shim、logo 和构建所用的提交)。索引的每个字段都由 `plugin.yaml`、厂商 `provider.yaml`、wheel 和 git 生成,没有手写内容。把 `--index` 或 `$LLM_ROSETTA_EXTENSION_INDEX` 指向另一个索引(URL 或文件),即可从 fork 或本地镜像安装。标准库安装器不需要 pip,所以在 Nuitka 二进制里也能用;直接 `pip install` wheel 也可以。

## 扩展列表

<!-- extensions:start -->
| Logo | Id | Name | Provides | Maturity | Tags |
|---|---|---|---|---|---|
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/antigravity-color.svg" alt="" width="20" height="20"> | [`antigravity`](packages/antigravity) | Google (Antigravity) | shims `antigravity--acp`; transport `antigravity_acp` | beta | `tier:subscription`, `auth:cli` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/openai.svg" alt="" width="20" height="20"> | [`chatgpt`](packages/chatgpt) | ChatGPT | shims `chatgpt--open_responses` | beta | `tier:subscription`, `auth:oauth` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/openai.svg" alt="" width="20" height="20"> | [`chatgpt_web`](packages/chatgpt_web) | ChatGPT Web (instant) | shims `chatgpt_web--open_responses`; transport `chatgpt_web` | experimental | `tier:subscription`, `auth:session-cookie` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/claude-color.svg" alt="" width="20" height="20"> | [`claude`](packages/claude) | Anthropic Claude (official CLI) | shims `claude--messages`; transport `claude_cli` | experimental | `tier:subscription`, `auth:cli` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/workersai-color.svg" alt="" width="20" height="20"> | [`cloudflare_workers_ai`](packages/cloudflare_workers_ai) | Cloudflare Workers AI | shims `cloudflare_workers_ai--chat_completions`, `cloudflare_workers_ai--embeddings`, `cloudflare_workers_ai--open_responses`, `cloudflare_workers_ai--clef` | beta | `tier:paid`, `cap:decision` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/codex.svg" alt="" width="20" height="20"> | [`codex`](packages/codex) | Codex (ChatGPT plan) | shims `codex--open_responses`; transport `codex` | experimental | `tier:subscription`, `auth:device` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/digitalocean.svg" alt="" width="20" height="20"> | [`digitalocean`](packages/digitalocean) | DigitalOcean Serverless Inference | shims `digitalocean--chat_completions`, `digitalocean--open_responses`, `digitalocean--messages`, `digitalocean--embedding`, `digitalocean--rerank` | beta | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/drex/assets/drex.svg" alt="" width="20" height="20"> | [`drex`](packages/drex) | Drex | shims `drex--systemone` | beta | `tier:paid`, `cap:decision` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/githubcopilot.svg" alt="" width="20" height="20"> | [`github_copilot`](packages/github_copilot) | GitHub Copilot | shims `github_copilot--chat_completions`, `github_copilot--fim_chat_completions`, `github_copilot--embedding`, `github_copilot--systemone`, `github_copilot--openai_decisions`; transport `fim_bridge`, `copilot_http` | experimental | `tier:subscription`, `auth:device` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/groq.svg" alt="" width="20" height="20"> | [`groq`](packages/groq) | Groq | shims `groq--chat_completions` | beta | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/kilocode.svg" alt="" width="20" height="20"> | [`kilo`](packages/kilo) | Kilo | shims `kilo--chat_completions` | beta | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/kilocode.svg" alt="" width="20" height="20"> | [`kilo_free`](packages/kilo_free) | Kilo (Free) | shims `kilo_free--chat_completions` | beta | `tier:free` |
| <img src="https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/llm7/assets/llm7.png" alt="" width="20" height="20"> | [`llm7`](packages/llm7) | LLM7.io | shims `llm7--chat_completions` | beta | `tier:free` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/azureai-color.svg" alt="" width="20" height="20"> | [`microsoft_foundry`](packages/microsoft_foundry) | Microsoft Foundry | shims `microsoft_foundry--chat_completions` | experimental | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/modelscope-color.svg" alt="" width="20" height="20"> | [`modelscope`](packages/modelscope) | ModelScope | shims `modelscope--chat_completions`, `modelscope--messages`, `modelscope--open_responses` | beta | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/moonshot.svg" alt="" width="20" height="20"> | [`moonshot`](packages/moonshot) | Moonshot | shims `moonshot--chat_completions` | stable | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/nvidia-color.svg" alt="" width="20" height="20"> | [`nvidia`](packages/nvidia) | NVIDIA | shims `nvidia--chat_completions` | beta | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/opencode.svg" alt="" width="20" height="20"> | [`opencode`](packages/opencode) | OpenCode | shims `opencode--chat_completions`, `opencode--messages`, `opencode--open_responses` | stable | `tier:subscription`, `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/opencode.svg" alt="" width="20" height="20"> | [`opencode_zen_free`](packages/opencode_zen_free) | OpenCode Zen | shims `opencode_zen_free--chat_completions` | beta | `tier:free` |
| <img src="https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/opendesign/assets/opendesign.svg" alt="" width="20" height="20"> | [`opendesign`](packages/opendesign) | OpenDesign | shims `opendesign--chat_completions`, `opendesign--messages`, `opendesign--open_responses` | stable | `tier:subscription`, `auth:device` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/openrouter-color.svg" alt="" width="20" height="20"> | [`openrouter`](packages/openrouter) | OpenRouter | shims `openrouter--chat_completions`, `openrouter--messages`, `openrouter--open_responses`, `openrouter--rerank` | stable | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/simple-icons@latest/icons/ovh.svg" alt="" width="20" height="20"> | [`ovhcloud`](packages/ovhcloud) | OVHcloud | shims `ovhcloud--chat_completions` | beta | `tier:free` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/qwen-color.svg" alt="" width="20" height="20"> | [`qwen`](packages/qwen) | Qwen | shims `qwen--chat_completions` | stable | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/siliconcloud-color.svg" alt="" width="20" height="20"> | [`siliconflow`](packages/siliconflow) | SiliconFlow | shims `siliconflow--chat_completions`, `siliconflow--embedding`, `siliconflow--rerank` | beta | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/volcengine-color.svg" alt="" width="20" height="20"> | [`volcengine`](packages/volcengine) | Volcengine | shims `volcengine--chat_completions`, `volcengine--embedding`, `volcengine--open_responses` | stable | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/xai.svg" alt="" width="20" height="20"> | [`xai`](packages/xai) | xAI | shims `xai--chat_completions` | stable | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/zai.svg" alt="" width="20" height="20"> | [`zai`](packages/zai) | Z.ai | shims `zai--chat_completions`, `zai--embedding`, `zai--messages`, `zai--rerank` | stable | `tier:paid` |
| <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/zhipu-color.svg" alt="" width="20" height="20"> | [`zhipu`](packages/zhipu) | Zhipu | shims `zhipu--chat_completions`, `zhipu--embedding`, `zhipu--rerank` | stable | `tier:paid` |
<!-- extensions:end -->

`antigravity` 暂时不进已发布的索引:它仍在仓库里,但当前索引不列出它。

此表由 `scripts/gen_readme_table.py` 根据各 `plugin.yaml` 和厂商 `provider.yaml` 的 logo 生成;表过期时 CI 会失败。

## 状态

所有扩展都能通过 `llm-rosetta ext` 加载。CI 从干净副本构建每个 wheel,用核心加载它(`scripts/check_wheels.py`),运行 `llm-rosetta ext check` 和改动包的测试。*Release* 工作流(`.github/workflows/release.yml`,用形如 `r2026.12.11` 的 tag 手动运行)发布 wheel 和 `index.json`。

仍待解决:针对 Nuitka 网关二进制的冒烟测试。
