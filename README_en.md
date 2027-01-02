# llm-rosetta-ext-contrib

English | [中文](README_zh.md)

Community extensions for [llm-rosetta](https://github.com/Oaklight/llm-rosetta): vendor shims, sign-in exchanges and transports that do not ship with core. Each extension is one self-contained folder under `packages/`.

## Layout

```
README.md  AGENTS.md  CONTRIBUTING.md
skills/                  guidance for coding agents (new-extension, review-extension)
scripts/                 repo-level checks and the index builder
.github/workflows/       CI, selected per changed package
packages/
  <id>/                  one extension; owned by its author
    pyproject.toml       own name and version; pip installs it
    plugin.yaml          kind, version, maturity, requires, provides, external
    README.md
    __init__.py          the folder is the package (imported as llm_rosetta_ext.<id>, a PEP 420 namespace package)
    provider.yaml        vendor manifest; a model type's lone lane sits at <type>/provider.yaml (e.g. llm/provider.yaml), and moves to <type>/<format>/provider.yaml when that model type has more than one lane
    auth.py quota.py     sidecars (optional)
    transport/           a lane's code (optional)
    tests/
```

An extension is a `packages/<id>/` folder that holds `plugin.yaml`. Extensions never import each other.

## Install

```bash
llm-rosetta ext install claude        # newest compatible version, by id
llm-rosetta ext install claude --version 0.1.0
llm-rosetta ext update                # every installed extension
llm-rosetta ext install https://…/llm_rosetta_ext_claude-0.1.0-py3-none-any.whl --sha256 <digest>
```

An id is looked up in this repository's latest release (`index.json`, written by the *Release* workflow: each wheel with its sha256, `Requires-Python` and what it needs from core, plus what a listing shows: name, maturity, tags, shims, logo and the commit it was built from. Every field is generated from `plugin.yaml`, the vendor `provider.yaml`, the wheel and git; nothing in the index is written by hand). Point `--index` or `$LLM_ROSETTA_EXTENSION_INDEX` at another index (a URL or a file) to install from a fork or a local mirror. The standard-library installer needs no pip, so it works in the Nuitka binary too; `pip install` of a wheel works as well.

## Extensions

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

`antigravity` is temporarily withheld from the published index: it stays in the repository, but the current index does not list it.

This table is generated from the `plugin.yaml` files and each vendor `provider.yaml` logo by `scripts/gen_readme_table.py`; CI fails when it is stale.

## Status

Every extension loads through `llm-rosetta ext`. CI builds each wheel from a clean copy, loads it with core (`scripts/check_wheels.py`), runs `llm-rosetta ext check` and the tests of the changed packages. The *Release* workflow (`.github/workflows/release.yml`, run by hand with a tag such as `r2026.12.11`) publishes the wheels and `index.json`.

Still open: a smoke test against the Nuitka gateway binary.
