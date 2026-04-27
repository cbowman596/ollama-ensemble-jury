# jury-dispatch — Ollama Ensemble Jury v4.2

Dispatch a reasoning task to 3 cloud LLM jurors in parallel, collect independent reasonings, synthesize a consensus answer via a **dedicated non-juror model**, persist artifacts.

## Quick start

```bash
export JURY_SYNTH_MODEL="your-synth-model:tag"   # required — must NOT be kimi-k2.6:cloud, deepseek-v4-flash:cloud, or glm-5.1:cloud

# Jurors only (returns all 3 raw reasonings as JSON)
python3 ~/bin/jury-dispatch.py '<system prompt>' '<user prompt>'

# Jurors + synthesis (recommended)
python3 ~/bin/jury-dispatch.py '<system prompt>' '<user prompt>' --synthesize
```

## Output shape

```json
{
  "request_id": "abc123def456",
  "jury": {
    "kimi-k2.6:cloud":          { "status": "ok", "content": "...", "eval_count": 0 },
    "deepseek-v4-flash:cloud":  { "status": "ok", "content": "..." },
    "glm-5.1:cloud":            { "status": "ok", "content": "..." }
  },
  "synthesis": "...consolidated best answer...",
  "metadata": {
    "ok_count": 3,
    "artifact_path": "/home/user/.hermes/artifacts/jury/jury-abc123def456.json",
    "timestamp": "2026-04-26T00:00:00+00:00"
  }
}
```

## Call from Python / another agent

```python
import subprocess, json, os

def jury(system: str, user: str, synthesize: bool = True) -> dict:
    args = ["python3", os.path.expanduser("~/bin/jury-dispatch.py"), system, user]
    if synthesize:
        args.append("--synthesize")
    res = subprocess.run(args, capture_output=True, text=True, timeout=300)
    res.check_returncode()
    return json.loads(res.stdout)

data = jury("You are a security auditor.", "Find vulnerabilities in this code: ...")
print(data["synthesis"])          # consolidated answer
print(data["jury"])               # individual reasonings for cross-checking
```

## Juror models and roles

| Model | Reasoning style | Temp |
|---|---|---|
| `kimi-k2.6:cloud` | Formal logic, step-by-step chain-of-thought | 0.5 |
| `deepseek-v4-flash:cloud` | Adversarial edge-case detection, assumption checking | 0.6 |
| `glm-5.1:cloud` | Creative analogies, cross-domain transfer | 0.7 |

Synthesis is performed by `JURY_SYNTH_MODEL` — enforced separate from the juror pool at startup.

## Required env vars

| Var | Notes |
|---|---|
| `JURY_SYNTH_MODEL` | **Required.** Must not be one of the 3 juror models. Script exits with code 1 if missing or pool member. |

## Optional env vars

| Var | Default | Min |
|---|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` | scheme+host+port only |
| `JURY_ALLOWED_HOSTNAMES` | `localhost` | comma-separated |
| `JURY_ARTIFACT_DIR` | `~/.hermes/artifacts/jury` | must be under `~/.hermes/artifacts` |
| `JURY_TIMEOUT` | `180` | 1 |
| `JURY_SYNTH_TIMEOUT` | `240` | 1 |
| `JURY_MAX_RETRIES` | `3` | 0 |
| `JURY_NUM_CTX` | `32768` | 1024 |
| `JURY_MAX_RESPONSE_BYTES` | `10485760` | 1024 |

## When to use this tool

- Complex reasoning where one model might hallucinate or miss edge cases
- Security audits, architecture decisions, root cause analysis
- Any task where shallow output is unacceptable
- Adversarial red-teaming of code or system designs

## Pitfalls

- Adds 30–120s latency (3 parallel calls + 1 synthesis call). Use only on non-trivial tasks.
- Synthesis is a 4th LLM call — it can introduce its own bias. Always cross-check synthesis against raw `jury` outputs.
- `html.escape()` blocks structural angle-bracket injection but models trained on HTML may decode entities semantically. The synthesis system prompt is a speed bump, not a wall.
- If all 3 jurors fail or return empty, synthesis is skipped with an error message in `synthesis`.

## Security properties (v4.2)

- SSRF: scheme pinned to http/https, port pinned to 11434, path/query/fragment rejected, private/link-local/loopback IPs blocked (127.0.0.1 and ::1 excepted), non-IP hostnames allowlisted
- Redirect blocking: HTTP 301/302/303/307/308 intercepted before any redirect is followed
- Prompt injection: juror output NFKC-normalized → invisible chars stripped → `html.escape()` applied before embedding in synthesis prompt
- Path traversal: artifact dir resolved + prefix-safe containment check with `os.sep` boundary
- File permissions: `chmod 600` applied to `.tmp` before atomic rename
- Response size: capped at `JURY_MAX_RESPONSE_BYTES` (default 10MB)

## Full documentation

See [`SKILL.md`](SKILL.md) for complete hardening history, red-team usage patterns, and version changelog.
