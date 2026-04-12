# Password Reset Agent

An LLM-powered agent that automates password resets across various portal accounts using browser automation and Anthropic Claude for DOM reasoning.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.example .env
# Edit .env with your Anthropic API key
```

### Bitwarden CLI

Credentials are pulled from Bitwarden via the `bw` CLI, which must be installed separately and available on your `PATH`.

```bash
# macOS
brew install bitwarden-cli

# npm (cross-platform)
npm install -g @bitwarden/cli
```

Other install options: https://bitwarden.com/help/cli/

The following environment variables are required so the agent can authenticate and unlock the vault on startup:

- `BW_CLIENTID` — API key client ID
- `BW_CLIENTSECRET` — API key client secret
- `BW_PASSWORD` — master password (used to unlock the vault)

Alternatively, if you already have an unlocked session, set `BW_SESSION` directly and the login/unlock step will be skipped.

## Usage

```bash
# Run with a platform config and bw_item_id (required)
python main.py --platform config/platforms/example_platform.yaml --bw-item-id a44fe1ab-1658-42ea-96b6-b20b016e7506

# Headed mode (visible browser)
python main.py --platform config/platforms/example_platform.yaml --bw-item-id a44fe1ab-1658-42ea-96b6-b20b016e7506 --headed

# Verbose logging
python main.py --platform config/platforms/example_platform.yaml --bw-item-id a44fe1ab-1658-42ea-96b6-b20b016e7506 --verbose
```

## Platform Configuration

Each platform is defined by a YAML file in `config/platforms/`. See `example_platform.yaml` for the schema.

## Architecture

- **agent.py** — Main agent loop: extract DOM, reason with Claude, execute actions, repeat
- **browser.py** — Playwright browser wrapper
- **dom_extractor.py** — Strips HTML DOM to an LLM-friendly representation
- **llm_client.py** — Anthropic Claude client
- **prompt_builder.py** — Constructs system prompts with platform-specific context
- **password_gen.py** — Generates passwords meeting platform-specific requirements
- **credentials.py** — Credential store (Bitwarden integration placeholder)
- **actions.py** — Action schema and executor
