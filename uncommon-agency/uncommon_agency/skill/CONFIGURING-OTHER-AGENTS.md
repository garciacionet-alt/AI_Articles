# Configuring Other Agents with Uncommon Agency

This document describes how to manually configure external agent frameworks—including **Cursor**, **Aider**, **OpenCode**, **OpenClaw**, **Goose**, and **Cline**—to route chat completions through Uncommon Agency.

> **Hermes Users**: If you are using Hermes Agent, do not configure it manually. Run the automated provider setup command instead:
> ```bash
> uncommon-agency hermes setup
> ```
> See `INSTALL.md` for full Hermes automation details.

---

## 1. Overview & Integration Modes

Uncommon Agency provides an OpenAI-compatible gateway (by default listening on loopback at `http://127.0.0.1:8767/v1`). Any tool or agent framework that supports custom OpenAI endpoints can use Uncommon Agency as an inference provider.

There are two primary modes of operation:

| Mode | What It Does | What It Does Not Do |
|---|---|---|
| **Mode A: Full Skill Mode** | The agent loads the Uncommon Agency skill rules, inspects `/mesh/catalogue`, checks `/mesh/policy`, and requests hardware reservations. | Requires agent support for custom skills or system prompt injection. |
| **Mode B: Plain Custom Provider** | The agent treats Uncommon Agency as a standard OpenAI-compatible API at `http://127.0.0.1:8767/v1`. | Does not dynamically check reservation capacity, manage residency, or verify hardware states. |

Most third-party agent harnesses operate in **Mode B**.

---

## 2. Gateway Worksheet & Prerequisites

Before configuring your agent, ensure the Uncommon Agency gateway is running and note the required parameters:

1. **Gateway Base URL**: `http://127.0.0.1:8767/v1`
   - Completion endpoint: `http://127.0.0.1:8767/v1/chat/completions`
   - Note: Some frameworks request the host (`http://127.0.0.1:8767`) and path (`/v1`) separately. Never double the path prefix.
2. **Issue a Scoped Agent Key**:
   Issue a dedicated scoped key for each agent framework using the Uncommon Agency CLI:
   ```bash
   uncommon-agency agent issue <agent-id> --scope route --scope read
   ```
   *Example*:
   ```bash
   uncommon-agency agent issue cursor-dev --scope route --scope read
   ```
   Copy the printed key immediately. Uncommon Agency hashes keys at rest and never stores plaintext credentials.
3. **Get Curated Model IDs**:
   Do not guess model names or scrape raw `/v1/models`. Use the curated models command:
   ```bash
   uncommon-agency agent models --curated
   ```
   This displays running, routable chat models in exact target-prefixed notation (e.g., `tiiny-1/qwen2.5-coder-7b`). Copy the exact `mesh_id`.

---

## 3. Safety, Privacy & Fallback Disclosures

- **Silent Cloud Fallback Warning**: If your gateway policy has a secondary model configured under `policy.chat.secondary` (e.g. OpenRouter or MiniMax), an upstream `429 (Too Many Requests)` from a local device will cause Uncommon Agency to re-send the prompt to the cloud secondary model. If your workload requires absolute local privacy, ensure no secondary provider is configured in `/mesh/policy`.
- **Token Security**: Store your issued key in your local agent's secure configuration or environment variables. Never commit keys to version control.
- **Model Discovery**: Disable automatic model discovery in external agents where possible. Model discovery queries raw endpoints and may present offline or non-chat models.

---

## 4. Framework-Specific Configuration

### Cursor

Cursor supports custom OpenAI-compatible providers:

1. Open **Cursor Settings** (`Cmd+,` or `Ctrl+,`), navigate to **Features** > **Models**.
2. Under **OpenAI API Key**, toggle **Override OpenAI Base URL**.
3. Enter the Base URL:
   ```text
   http://127.0.0.1:8767/v1
   ```
4. Enter your issued agent key into the **OpenAI API Key** field.
5. In the model list, click **Add Model**, enter your exact curated `mesh_id` (for example, `tiiny-1/qwen2.5-coder-7b`), and enable it.
6. Disable or uncheck external models you do not intend to route through Uncommon Agency.

---

### Aider

Aider supports standard OpenAI environment variables and flags:

1. Set the environment variables in your shell:
   ```bash
   export OPENAI_API_BASE="http://127.0.0.1:8767/v1"
   export OPENAI_API_KEY=$AGENT_KEY
   ```
2. Launch Aider specifying the model prefixed with `openai/`:
   ```bash
   aider --model openai/tiiny-1/qwen2.5-coder-7b
   ```
3. Alternatively, save these settings into `.aider.conf.yml`:
   ```yaml
   openai-api-base: http://127.0.0.1:8767/v1
   openai-api-key: $AGENT_KEY
   model: openai/tiiny-1/qwen2.5-coder-7b
   ```

---

### OpenCode

OpenCode reads OpenAI-compatible endpoints via configuration or environment:

1. In the OpenCode configuration file (e.g. `$HOME/.config/opencode/opencode.json` or project-level configuration), define the custom provider:
   ```json
   {
     "providers": {
       "uncommon-agency": {
         "base_url": "http://127.0.0.1:8767/v1",
         "api_key": $AGENT_KEY,
         "models": [
           "tiiny-1/qwen2.5-coder-7b"
         ]
       }
     },
     "default_model": "uncommon-agency/tiiny-1/qwen2.5-coder-7b"
   }
   ```
2. Alternatively, invoke with environment variables:
   ```bash
   OPENAI_BASE_URL="http://127.0.0.1:8767/v1" OPENAI_API_KEY=$AGENT_KEY opencode
   ```

---

### OpenClaw

For OpenClaw agents:

1. Open OpenClaw configuration (`$HOME/.openclaw/config.yaml` or UI Settings):
2. Add a custom OpenAI provider:
   ```yaml
   providers:
     - name: "Uncommon Agency"
       type: "openai"
       base_url: "http://127.0.0.1:8767/v1"
       api_key: $AGENT_KEY
       models:
         - id: "tiiny-1/qwen2.5-coder-7b"
           name: "Qwen 2.5 Coder 7B (Tiiny)"
           context_length: 32768
   ```
3. Set your active agent profile to use the defined model.

---

### Goose

Goose CLI uses standard OpenAI provider plugins:

1. Run the interactive configuration:
   ```bash
   goose configure
   ```
   Select provider `openai`.
2. Or configure `$HOME/.config/goose/config.yaml`:
   ```yaml
   GOOSE_PROVIDER: openai
   OPENAI_HOST: http://127.0.0.1:8767
   OPENAI_BASE_PATH: /v1
   OPENAI_API_KEY: $AGENT_KEY
   GOOSE_MODEL: tiiny-1/qwen2.5-coder-7b
   ```
3. Verify with `goose session`.

---

### Cline

Cline (VS Code Extension):

1. Open the Cline sidebar in VS Code and click the **Settings (gear)** icon.
2. Under **API Provider**, select **OpenAI Compatible**.
3. Set **Base URL**:
   ```text
   http://127.0.0.1:8767/v1
   ```
4. Set **API Key**: enter your issued agent key.
5. Set **Model ID**: enter your exact curated `mesh_id` (e.g. `tiiny-1/qwen2.5-coder-7b`).
6. Save and open a new task window to begin.

---

## 5. Verifying Connection (Smoke Test)

You can validate your issued key and model routing before launching your agent using `curl`:

```bash
curl -s -X POST http://127.0.0.1:8767/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $UA_TOKEN" \
  -d '{
    "model": "tiiny-1/qwen2.5-coder-7b",
    "messages": [{"role": "user", "content": "Hello"}],
    "max_tokens": 16,
    "stream": false
  }'
```

Expected response:
```json
{
  "choices": [
    {
      "finish_reason": "stop",
      "message": {
        "content": "...",
        "role": "assistant"
      }
    }
  ],
  "model": "tiiny-1/qwen2.5-coder-7b"
}
```

---

## 6. Rotating and Revoking Keys

To revoke an agent key that is no longer needed:

```bash
uncommon-agency agent revoke <agent-id>
```

The key stops working immediately on the next request.
