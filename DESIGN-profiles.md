# Jury Config Design — YAML Model Profiles

## Problem

Models are hardcoded in `jury-dispatch.py` as a Python list. Changing jurors requires
editing source. No way to select firepower per task (quick audit vs deep analysis).

## Design

### Config Location

```
~/.hermes/jury-profiles.yaml
```

Same directory convention as Hermes (`~/.hermes/`). Env override:

```
JURY_PROFILES_PATH=/custom/path/profiles.yaml
```

### YAML Schema

```yaml
# Default profile used when JURY_PROFILE is unset or "default"
default: heavy

profiles:
  heavy:
    description: "Maximum reasoning depth. Slow, expensive, thorough."
    jurors:
      - model: kimi-k2.6:cloud
        temperature: 0.5
        hint: "Focus on formal logic, step-by-step deduction, and explicit chain-of-thought."
      - model: deepseek-v4-pro:cloud
        temperature: 0.6
        hint: "Focus on concise reasoning, identifying assumptions, and edge-case detection."
      - model: glm-5.1:cloud
        temperature: 0.7
        hint: "Focus on creative analogies, cross-domain transfer, and alternative framings."
    synthesizer:
      model: qwen3-coder-next:cloud
      temperature: 0.2
    num_ctx: 32768
    timeout: 180
    synth_timeout: 240

  medium:
    description: "Balanced speed vs depth. Good for most audits."
    jurors:
      - model: deepseek-v4-flash:cloud
        temperature: 0.5
        hint: "Identify the most critical security and correctness issues."
      - model: glm-5.1:cloud
        temperature: 0.6
        hint: "Focus on edge cases and logical inconsistencies."
      - model: kimi-k2.5:cloud
        temperature: 0.7
        hint: "Cross-reference patterns and highlight assumptions."
    synthesizer:
      model: qwen3-coder-next:cloud
      temperature: 0.2
    num_ctx: 16384
    timeout: 120
    synth_timeout: 180

  lite:
    description: "Fast responses. Use for quick checks or CI gates."
    jurors:
      - model: deepseek-v4-flash:cloud
        temperature: 0.5
        hint: "Top 3 issues only."
      - model: glm-5:cloud
        temperature: 0.6
        hint: "Top 3 issues only."
    synthesizer:
      model: qcwind/qwen2.5-7B-instruct-Q4_K_M:latest
      temperature: 0.3
    num_ctx: 8192
    timeout: 60
    synth_timeout: 90

# Synthesizer isolation rule: synthesizer model must NOT appear in any
# profile's jurors list. Enforced at load time.
synthesizer_isolation: true
```

### Key Design Decisions

1. **Profile = complete config.** Each profile specifies jurors, synthesizer,
   temperatures, hints, timeouts, and ctx size. No inheritance between profiles
   (explicit > implicit).

2. **Temperature and hints per-juror.** Different jurors need different reasoning
   styles. Hints are appended to the system prompt per-juror (current behavior).

3. **Synthesizer isolation.** The synthesizer model in any profile must not match
   any juror model in that profile. Validated on load, hard-fail if violated.

4. **num_ctx / timeout per-profile.** Heavy tasks need 32K context and 3min timeout.
   Lite tasks need 8K and 60s. Per-profile overrides env defaults.

5. **Env var override cascade:**
   ```
   JURY_PROFILE=medium              # selects profile
   JURY_SYNTH_MODEL=override:cloud   # overrides profile synthesizer
   JURY_TIMEOUT=300                  # overrides profile timeout
   JURY_NUM_CTX=65536                # overrides profile num_ctx
   ```
   Profile sets defaults. Env vars always win. Hardcoded defaults are last resort.

6. **No YAML in the dispatch hot path.** Config is loaded once at startup, validated,
   then frozen. No runtime reloads.

### Loading Pseudocode

```python
import yaml  # stdlib in 3.11+, otherwise PyYAML

def load_profile(path: str, profile_name: str) -> dict:
    with open(path) as f:
        config = yaml.safe_load(f)

    if profile_name not in config["profiles"]:
        raise ValueError(f"Unknown profile: {profile_name!r}")

    profile = config["profiles"][profile_name]

    # Validate synthesizer isolation
    if config.get("synthesizer_isolation", True):
        synth = profile["synthesizer"]["model"]
        juror_models = [j["model"] for j in profile["jurors"]]
        if synth in juror_models:
            raise ValueError(
                f"Synthesizer {synth!r} is also a juror in profile {profile_name!r}"
            )

    # Env overrides
    if os.environ.get("JURY_SYNTH_MODEL"):
        profile["synthesizer"]["model"] = os.environ["JURY_SYNTH_MODEL"].strip()

    return profile
```

### Profile Selection Precedence

```
1. --profile <name>           (CLI arg, highest)
2. JURY_PROFILE env var       (env)
3. default key in YAML        (config)
4. "heavy"                    (hardcoded fallback)
```

### jury-audit-files.py Integration

`jury-audit-files.py` passes `--profile` through to `jury-dispatch.py` via env var
`JURY_PROFILE`. No changes to the extractor/batcher logic needed.

### Backwards Compatibility

- If `~/.hermes/jury-profiles.yaml` does not exist, `jury-dispatch.py` falls back to
  the current hardcoded `MODELS` list and `SYNTH_MODEL` env var behavior. Zero breakage.
- The hardcoded list stays as the ultimate fallback, matching today's behavior exactly.

### File Layout in Repo

```
ollama-ensemble-jury/
  jury-dispatch.py          # dispatcher (loads config)
  jury-audit-files.py       # sharded auditor
  jury-profiles.yaml        # example/default config
  SKILL.md                  # skill docs
  README.md                 # usage docs
  .gitignore
```

The `jury-profiles.yaml` in the repo is an example/default. Users copy or symlink
to `~/.hermes/jury-profiles.yaml` and customize.

### Future Extensions (not in v1)

- **Profile inheritance:** `extends: medium` to inherit and override.
- **Model availability check:** ping Ollama before dispatch, skip unavailable jurors.
- **Retry with fallback profile:** heavy fails → auto-retry medium.
- **Cost tracking:** token count per model per dispatch.